"""Text as printed -> typed values, and back again for the review form.

The model only reads. Turning "1,23,456.50" into 12345650 paise is done here, in code we can test.
"""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from app.schemas import Check, Invoice, RawExtraction, Statement

BLANK = {"", "-", "--", "nil", "n/a", "na"}
MAX_PAISE = 10**15  # ten trillion rupees; also small enough for JavaScript to hold exactly
MAX_QUANTITY = 10**9  # without a limit, a "quantity" of 1E+999999 makes the arithmetic overflow

# Day comes first: these are Indian documents, so 03/04/2026 is 3 April.
DATE_FORMATS = [
    "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y",
    "%d %b %Y", "%d-%b-%Y", "%d-%b-%y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%Y-%m-%d",
]


def parse_text(text: str) -> str:
    return " ".join(text.split())


def parse_code(text: str) -> str:
    """GSTINs and account numbers: spaces and letter case carry no meaning."""
    return re.sub(r"\s", "", text).upper()


def parse_money(text: str) -> int:
    """'Rs. 1,23,456.50' -> 12345650. Uses no floats: 1234.35 * 100 as a float is 123434.99999999999."""
    cleaned = re.sub(r"₹|INR|Rs\.?|/-|\s", "", text, flags=re.IGNORECASE)
    if not re.fullmatch(r"-?\d[\d,]*(\.\d{1,2})?", cleaned):
        raise ValueError("not an amount of money")
    paise = int(Decimal(cleaned.replace(",", "")) * 100)
    if abs(paise) > MAX_PAISE:
        raise ValueError("amount is too large to be real")
    return paise


def parse_quantity(text: str) -> Decimal:
    try:
        value = Decimal(text.replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("not a number") from None
    if not value.is_finite() or not 0 <= value <= MAX_QUANTITY:
        raise ValueError("not a valid quantity")
    whole = value.to_integral_value()
    return whole if value == whole else value.normalize()  # "2.00" and "2" are the same quantity


def parse_date(text: str) -> date:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("not a real calendar date")


# Any field not listed here is plain text.
PARSERS = {
    "seller_gstin": parse_code, "buyer_gstin": parse_code, "account_number": parse_code,
    "doc_date": parse_date, "period_start": parse_date, "period_end": parse_date, "date": parse_date,
    "quantity": parse_quantity,
    **{name: parse_money for name in (
        "unit_price", "amount", "subtotal", "cgst", "sgst", "igst", "total",
        "debit", "credit", "balance", "opening_balance", "closing_balance",
    )},
}


def _parse(name: str, text: str | None) -> Any:
    if text is None or text.strip().lower() in BLANK:
        return None
    return PARSERS.get(name, parse_text)(text)


def interpret(raw: RawExtraction) -> tuple[Invoice | Statement, list[Check]]:
    """Returns the typed document plus one failed check for every value that couldn't be parsed.
    An unreadable value becomes None; it is never guessed."""
    model = Statement if raw.doc_type == "bank_statement" else Invoice
    values: dict[str, Any] = {"doc_type": raw.doc_type}
    problems: list[Check] = []

    def convert(field: str, label: str, name: str, text: str | None) -> Any:
        try:
            return _parse(name, text)
        except ValueError as error:
            problems.append(Check(name="readable_value", passed=False, fields=[field], message=f"{label}: {error}"))
            return None

    for field in model.model_fields:
        if field == "doc_type":
            continue
        value = getattr(raw, field)
        if isinstance(value, list):  # line_items or transactions
            rows = []
            for number, row in enumerate(value, start=1):
                rows.append({k: convert(field, f"row {number} {k}", k, v) for k, v in row.model_dump().items()})
            values[field] = rows
        else:
            values[field] = convert(field, field, field, value)

    return model.model_validate(values), problems


# ---------- typed -> text ----------


def format_value(name: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if PARSERS.get(name) is parse_money:
        sign = "-" if value < 0 else ""
        return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"
    return str(value)


def to_raw(document: Invoice | Statement, unsure_fields: list[str] | None = None) -> RawExtraction:
    """The reverse of interpret(). The review form shows these strings and posts them back."""
    raw: dict[str, Any] = {name: None for name in RawExtraction.model_fields}
    raw.update(line_items=[], transactions=[], unsure_fields=unsure_fields or [], doc_type=document.doc_type)
    for field in type(document).model_fields:
        value = getattr(document, field)
        if field == "doc_type":
            continue
        if isinstance(value, list):
            raw[field] = [_row_to_raw(row) for row in value]
        else:
            raw[field] = format_value(field, value) or None
    return RawExtraction.model_validate(raw)


def _row_to_raw(row: BaseModel) -> dict[str, str | None]:
    return {name: format_value(name, getattr(row, name)) or None for name in type(row).model_fields}
