"""Business rules. Every rule is plain code: no LLM decides whether the numbers add up.

A rule only runs when the values it needs are present. Missing required fields are handled in
confidence.py.
"""
import re
from datetime import date

from app.schemas import Check, Invoice, Statement

# Bills are often rounded to the nearest rupee, which moves the total by at most 50 paise.
ROUND_OFF_PAISE = 50

GSTIN_PATTERN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def rupees(paise: int) -> str:
    return f"{paise / 100:.2f}"  # for messages only, never for arithmetic


def gstin_check_digit(first_14: str) -> str:
    """The 15th character is computed from the first 14, so most single-character misreads are caught."""
    total = 0
    for position, char in enumerate(first_14):
        product = GSTIN_CHARS.index(char) * (1 if position % 2 == 0 else 2)
        total += product // 36 + product % 36
    return GSTIN_CHARS[(36 - total % 36) % 36]


def gstin_problem(gstin: str) -> str | None:
    if not GSTIN_PATTERN.fullmatch(gstin):
        return "GSTIN format is wrong"
    if gstin_check_digit(gstin[:14]) != gstin[14]:
        return "GSTIN checksum does not match (likely a misread character)"
    return None


def validate(document: Invoice | Statement, today: date) -> list[Check]:
    if isinstance(document, Statement):
        return validate_statement(document, today)
    return validate_invoice(document, today)


# ---------- invoices and receipts ----------


def validate_invoice(doc: Invoice, today: date) -> list[Check]:
    checks: list[Check] = []

    def add(name: str, passed: bool, fields: list[str], message: str) -> None:
        checks.append(Check(name=name, passed=passed, fields=fields, message="" if passed else message))

    if doc.doc_date:
        add("date_not_in_future", doc.doc_date <= today, ["doc_date"], "date is in the future")

    for field in ("seller_gstin", "buyer_gstin"):
        gstin = getattr(doc, field)
        if gstin:
            problem = gstin_problem(gstin)
            add("gstin_valid", problem is None, [field], problem or "")

    if doc.line_items:
        bad = [n for n, item in enumerate(doc.line_items, start=1) if item.amount is None]
        add("rows_complete", not bad, ["line_items"], f"no amount on row(s) {bad}")

    # quantity x unit price = amount, on every row that has all three
    full_rows = [
        (number, item) for number, item in enumerate(doc.line_items, start=1)
        if None not in (item.quantity, item.unit_price, item.amount)
    ]
    if full_rows:
        bad = [n for n, i in full_rows if abs(i.quantity * i.unit_price - i.amount) > 1]
        add("line_math", not bad, ["line_items"], f"quantity x price is not the amount on row(s) {bad}")

    amounts = [item.amount for item in doc.line_items]
    items_sum = sum(amounts) if amounts and None not in amounts else None
    if items_sum is not None and doc.subtotal is not None:
        add("subtotal_adds_up", items_sum == doc.subtotal, ["line_items", "subtotal"],
            f"line items sum to {rupees(items_sum)}, subtotal says {rupees(doc.subtotal)}")

    taxes = (doc.cgst or 0) + (doc.sgst or 0) + (doc.igst or 0)
    before_tax = doc.subtotal if doc.subtotal is not None else items_sum
    if before_tax is not None and doc.total is not None:
        expected = before_tax + taxes
        used = ["total"] + [f for f in ("subtotal", "cgst", "sgst", "igst") if getattr(doc, f) is not None]
        add("total_adds_up", abs(expected - doc.total) <= ROUND_OFF_PAISE, used,
            f"subtotal plus tax is {rupees(expected)}, total says {rupees(doc.total)}")

    checks.extend(gst_checks(doc))
    return checks


def gst_checks(doc: Invoice) -> list[Check]:
    """Same state: tax splits into two equal halves, CGST + SGST. Different states: one IGST amount."""
    has_cgst_or_sgst = bool(doc.cgst or doc.sgst)
    has_igst = bool(doc.igst)
    if not has_cgst_or_sgst and not has_igst:
        return []

    checks = []
    tax_fields = [f for f in ("cgst", "sgst", "igst") if getattr(doc, f) is not None]

    if has_cgst_or_sgst and has_igst:
        problem = "both CGST/SGST and IGST are charged"
    elif has_cgst_or_sgst and doc.cgst != doc.sgst:
        problem = "CGST and SGST should be equal"
    else:
        problem = ""
    checks.append(Check(name="gst_split", passed=not problem, fields=tax_fields, message=problem))

    if not doc.seller_gstin:
        checks.append(Check(name="gst_needs_seller_gstin", passed=False, fields=["seller_gstin"],
                            message="GST is charged but there is no seller GSTIN"))
    elif doc.buyer_gstin and not gstin_problem(doc.seller_gstin) and not gstin_problem(doc.buyer_gstin):
        # The first two digits of a GSTIN are the state code.
        same_state = doc.seller_gstin[:2] == doc.buyer_gstin[:2]
        ok = has_cgst_or_sgst if same_state else has_igst
        expected = "CGST + SGST" if same_state else "IGST"
        checks.append(Check(name="gst_matches_states", passed=ok, fields=tax_fields,
                            message="" if ok else f"the two GSTIN state codes suggest {expected}"))
    return checks


# ---------- bank statements ----------


def validate_statement(doc: Statement, today: date) -> list[Check]:
    checks: list[Check] = []

    def add(name: str, passed: bool, fields: list[str], message: str) -> None:
        checks.append(Check(name=name, passed=passed, fields=fields, message="" if passed else message))

    if doc.period_start and doc.period_end:
        add("period_valid", doc.period_start <= doc.period_end <= today, ["period_start", "period_end"],
            "period ends before it starts, or in the future")
        dates = [t.date for t in doc.transactions if t.date]
        if dates:
            inside = all(doc.period_start <= d <= doc.period_end for d in dates)
            add("dates_in_period", inside, ["transactions"], "a transaction date is outside the period")

    if doc.transactions:
        bad = [n for n, t in enumerate(doc.transactions, start=1) if t.date is None or t.balance is None]
        add("rows_complete", not bad, ["transactions"], f"no date or balance on row(s) {bad}")
        bad = [n for n, t in enumerate(doc.transactions, start=1) if bool(t.debit) == bool(t.credit)]
        add("debit_or_credit", not bad, ["transactions"], f"row(s) {bad} need exactly one of debit or credit")

    # Walk down the page: previous balance + credit - debit must equal the printed balance.
    if doc.transactions and all(t.balance is not None for t in doc.transactions):
        previous = doc.opening_balance
        bad = []
        for number, t in enumerate(doc.transactions, start=1):
            if previous is not None and previous + (t.credit or 0) - (t.debit or 0) != t.balance:
                bad.append(number)
            previous = t.balance  # restart from the printed balance, so one error is reported once
        fields = ["transactions"] + (["opening_balance"] if doc.opening_balance is not None else [])
        add("running_balance", not bad, fields, f"balance does not follow from the row above on row(s) {bad}")

        if doc.closing_balance is not None:
            add("closing_balance_matches", previous == doc.closing_balance, ["transactions", "closing_balance"],
                "closing balance is not the last row's balance")
    return checks
