"""Makes 50 synthetic documents with known answers. Same seed, same documents, every time.

    .venv/bin/python -m evals.generate        ->  evals/dataset/

How: build a correct document in memory -> maybe break it on purpose -> print it as a PDF -> maybe
turn the PDF into a noisy "scan". The label always records what is PRINTED, mistakes included,
because copying the page faithfully is the model's job and spotting mistakes is the validators' job.

Nothing here is real. Every PAN inside a GSTIN has the number 0000, which is never issued.
"""
import io
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pypdfium2
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

from app.schemas import Invoice, LineItem, Statement, Transaction
from app.validators import gstin_check_digit

DATASET = Path(__file__).parent / "dataset"
SEED = 2026

SELLERS = ["Nimbus Paper Works", "Blue Teapot Supplies", "Quickfern Hardware", "Moonlit Stationers", "Tin Kettle Foods"]
BUYERS = ["Demo Retail LLP", "Example Traders", "Placeholder Foods Pvt Ltd", "Sample Studio"]
SHOPS = ["Corner Kirana Demo Store", "Paper Boat Cafe Sample", "Test Lane Medicals", "Imaginary Book House"]
BANKS = ["Bank of Nowhere", "Sample Sahakari Bank"]
PEOPLE = ["Asha Testperson", "Ravi Placeholder", "Meena Sampleton", "Kabir Examplewala"]
GOODS = ["A4 paper ream", "Steel bracket 4in", "Printer toner", "Masala chai", "Notebook ruled", "LED bulb 9W",
         "Extension cord", "Packing tape", "Filter coffee 200g", "Desk lamp"]
STATES = ["07", "24", "27", "29", "33"]


@dataclass
class Layout:
    """How a document looks. The data is the same; only the printing differs."""

    name: str
    title: str
    number_label: str
    date_format: str
    total_label: str
    indian_commas: bool  # 1,23,456.00 or 123456.00
    grid: bool
    font: str = "Helvetica"
    width: float = A4[0]  # receipts are narrow


LAYOUTS = {
    "invoice": [
        Layout("classic", "TAX INVOICE", "Invoice No", "%d/%m/%Y", "Grand Total", True, True),
        Layout("modern", "Invoice", "Invoice #", "%d-%b-%Y", "Amount Due", True, False),
        Layout("typewriter", "GST BILL", "Bill No.", "%d %B %Y", "Net Payable", False, False, "Courier"),
    ],
    "receipt": [
        Layout("till", "CASH RECEIPT", "Rcpt", "%d-%m-%Y", "TOTAL", False, False, "Courier", 300),
        Layout("card", "Payment Receipt", "Receipt no", "%d %b %Y", "Total paid", True, True, "Helvetica", 380),
    ],
    "bank_statement": [
        Layout("branch", "STATEMENT OF ACCOUNT", "Account No", "%d/%m/%Y", "Closing Balance", True, True),
        Layout("online", "Account statement", "A/c number", "%d %b %Y", "Balance at end", False, False),
    ],
}


# ---------- correct data ----------


def make_gstin(rng: random.Random, state: str) -> str:
    letters = "".join(rng.choices("ABCDEFGHJKLMNPQRSTUVWXYZ", k=5))
    first_14 = f"{state}{letters}0000{rng.choice('ABCDEFGH')}1Z"
    return first_14 + gstin_check_digit(first_14)


def make_items(rng: random.Random, count: int) -> list[LineItem]:
    items = []
    for name in rng.sample(GOODS, count):
        quantity, price = rng.randint(1, 12), rng.randint(20, 4000) * 100 + rng.choice([0, 0, 50, 75])
        items.append(LineItem(description=name, quantity=Decimal(quantity), unit_price=price, amount=quantity * price))
    return items


def make_invoice(rng: random.Random, kind: str, with_tax: bool) -> Invoice:
    """An invoice has a buyer; a receipt doesn't."""
    items = make_items(rng, rng.randint(2, 6) if kind == "invoice" else rng.randint(1, 4))
    seller_state = rng.choice(STATES)
    doc = Invoice(
        doc_type=kind,
        seller_name=rng.choice(SELLERS if kind == "invoice" else SHOPS),
        doc_number=f"{rng.choice(['INV', 'B', 'TX'])}-{rng.randint(100, 9999)}",
        doc_date=date(2025, 10, 1) + timedelta(days=rng.randint(0, 360)),
        line_items=items,
        subtotal=sum(i.amount for i in items),
    )
    if kind == "invoice":
        buyer_state = rng.choice([seller_state, rng.choice(STATES)])
        doc.buyer_name = rng.choice(BUYERS)
        doc.buyer_gstin = make_gstin(rng, buyer_state)
    if with_tax:
        doc.seller_gstin = make_gstin(rng, seller_state)
        half = round(doc.subtotal * rng.choice([Decimal("0.025"), Decimal("0.09")]))
        if kind == "receipt" or buyer_state == seller_state:
            doc.cgst = doc.sgst = half
        else:
            doc.igst = 2 * half
    add_total(doc)
    return doc


def add_total(doc: Invoice) -> None:
    doc.total = doc.subtotal + (doc.cgst or 0) + (doc.sgst or 0) + (doc.igst or 0)


def make_statement(rng: random.Random, rows: int) -> Statement:
    start = date(2026, rng.randint(1, 8), 1)
    balance = opening = rng.randint(5_000, 90_000) * 100
    transactions = []
    for day in sorted(rng.choices(range(28), k=rows)):
        amount = rng.randint(50, 4000) * 100 + rng.choice([0, 25, 50])
        money_in = rng.random() < 0.4 or balance < amount
        balance += amount if money_in else -amount
        text = rng.choice(["NEFT IN", "UPI IN", "INTEREST"] if money_in else ["UPI", "CARD", "ATM CASH", "NEFT OUT"])
        transactions.append(Transaction(
            date=start + timedelta(days=day), description=f"{text} {rng.choice(BUYERS + SHOPS)}",
            debit=None if money_in else amount, credit=amount if money_in else None, balance=balance,
        ))
    return Statement(
        doc_type="bank_statement", bank_name=rng.choice(BANKS), account_holder=rng.choice(PEOPLE),
        account_number=f"00000000{rng.randint(1000, 9999)}", period_start=start, period_end=start + timedelta(days=27),
        opening_balance=opening, closing_balance=balance, transactions=transactions,
    )


# ---------- mistakes made on purpose: name -> the check that should catch it ----------

DEFECTS = {
    "wrong_total": "total_adds_up",
    "bad_gstin": "gstin_valid",
    "unequal_gst": "gst_split",
    "wrong_line_amount": "line_math",
    "impossible_date": "readable_value",
    "broken_balance": "running_balance",
    "wrong_closing": "closing_balance_matches",
}
IMPOSSIBLE_DATE = date(2026, 2, 28)  # printed as the 31st, see print_date()


def break_document(doc: Invoice | Statement, defect: str) -> None:
    if defect == "wrong_total":
        doc.total += 90_000
    elif defect == "bad_gstin":
        wrong = "A" if doc.seller_gstin[14] != "A" else "B"
        doc.seller_gstin = doc.seller_gstin[:14] + wrong
    elif defect == "unequal_gst":
        doc.cgst, doc.sgst, doc.igst = 45_000, 40_000, None
        doc.buyer_gstin = None  # so that only one rule fails
        add_total(doc)
    elif defect == "wrong_line_amount":
        doc.line_items[0].amount += 10_000
        doc.subtotal += 10_000
        add_total(doc)
    elif defect == "impossible_date":
        doc.doc_date = IMPOSSIBLE_DATE
    elif defect == "broken_balance":
        # Shift every balance from row 3 down, so exactly one step is wrong.
        for t in doc.transactions[2:]:
            t.balance += 7_700
        doc.closing_balance += 7_700
    elif defect == "wrong_closing":
        doc.closing_balance += 5_000


# ---------- printing ----------


def print_money(paise: int | None, layout: Layout) -> str:
    if paise is None:
        return ""
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    if layout.indian_commas and len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ",".join(groups + [tail])
    return f"{digits}.{rest:02d}"


def print_date(value: date, layout: Layout, impossible: bool = False) -> str:
    text = value.strftime(layout.date_format)
    return text.replace("28", "31", 1) if impossible else text


def make_pdf(doc: Invoice | Statement, layout: Layout, defect: str | None) -> bytes:
    text = ParagraphStyle("text", fontName=layout.font, fontSize=9, leading=13)
    title = ParagraphStyle("title", parent=text, fontSize=15, leading=22)

    def table(rows: list[list[str]]) -> Table:
        style = [("FONT", (0, 0), (-1, -1), layout.font, 8), ("ALIGN", (2, 0), (-1, -1), "RIGHT")]
        style.append(("GRID", (0, 0), (-1, -1), 0.5, colors.grey) if layout.grid
                     else ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black))
        return Table(rows, style=style, repeatRows=1, hAlign="LEFT")

    def lines(*parts: str) -> list[Paragraph]:
        return [Paragraph(part, text) for part in parts if part]

    if isinstance(doc, Statement):
        body = statement_body(doc, layout, table, lines)
    else:
        body = invoice_body(doc, layout, table, lines, impossible=defect == "impossible_date")
    story = [Paragraph(layout.title, title), *body, Spacer(1, 14), *lines("Synthetic sample. Not a real document.")]

    out = io.BytesIO()
    height = A4[1] if layout.width == A4[0] else 460
    # invariant=1 leaves out the creation time, so the same seed gives the same bytes
    SimpleDocTemplate(out, pagesize=(layout.width, height), leftMargin=30, rightMargin=30,
                      topMargin=30, bottomMargin=30, invariant=1).build(story)
    return out.getvalue()


def invoice_body(doc: Invoice, layout: Layout, table, lines, impossible: bool) -> list:
    money = lambda paise: print_money(paise, layout)
    seller = lines(f"<b>{doc.seller_name}</b>", doc.seller_gstin and f"GSTIN: {doc.seller_gstin}")
    buyer = lines(doc.buyer_name and f"Bill to: {doc.buyer_name}", doc.buyer_gstin and f"GSTIN: {doc.buyer_gstin}")
    header = lines(f"{layout.number_label}: {doc.doc_number}", f"Date: {print_date(doc.doc_date, layout, impossible)}")
    rows = [["Item", "Qty", "Rate", "Amount"]]
    rows += [[i.description, str(i.quantity), money(i.unit_price), money(i.amount)] for i in doc.line_items]
    totals = [["Subtotal", "", "", money(doc.subtotal)]]
    totals += [[name, "", "", money(value)] for name, value in
               (("CGST", doc.cgst), ("SGST", doc.sgst), ("IGST", doc.igst)) if value is not None]
    totals.append([layout.total_label, "", "", f"Rs. {money(doc.total)}"])
    top = [*header, *seller, *buyer] if layout.name == "modern" else [*seller, *header, *buyer]
    return [*top, Spacer(1, 10), table(rows + totals)]


def statement_body(doc: Statement, layout: Layout, table, lines) -> list:
    money = lambda paise: print_money(paise, layout)
    day = lambda value: print_date(value, layout)
    header = lines(f"<b>{doc.bank_name}</b>", f"Name: {doc.account_holder}", f"{layout.number_label}: {doc.account_number}",
                   f"Period: {day(doc.period_start)} to {day(doc.period_end)}",
                   f"Opening balance: Rs. {money(doc.opening_balance)}")
    names = ["Debit", "Credit"] if layout.grid else ["Withdrawal", "Deposit"]
    rows = [["Date", "Details", *names, "Balance"]]
    rows += [[day(t.date), t.description, money(t.debit), money(t.credit), money(t.balance)] for t in doc.transactions]
    return [*header, Spacer(1, 10), table(rows), Spacer(1, 8),
            *lines(f"{layout.total_label}: Rs. {money(doc.closing_balance)}")]


def to_image(pdf: bytes) -> Image.Image:
    document = pypdfium2.PdfDocument(pdf)
    try:
        return document[0].render(scale=2).to_pil().convert("RGB")
    finally:
        document.close()


def add_noise(image: Image.Image, rng: random.Random) -> Image.Image:
    """Roughly what a bad scan does: a slight tilt, blur and grain."""
    image = image.rotate(rng.uniform(-2.5, 2.5), expand=True, fillcolor="white", resample=Image.Resampling.BICUBIC)
    image = image.filter(ImageFilter.GaussianBlur(rng.uniform(0.6, 1.2)))
    grain = Image.frombytes("L", image.size, rng.randbytes(image.width * image.height)).convert("RGB")
    return Image.blend(image, grain, 0.15)


# ---------- the 50 documents ----------

# (kind, how many, defects given to the first documents of that kind)
PLAN = [
    ("invoice", 20, ["wrong_total", "bad_gstin", "unequal_gst", "wrong_line_amount"]),
    ("receipt", 15, ["wrong_total", "impossible_date", "wrong_line_amount"]),
    ("bank_statement", 15, ["broken_balance", "wrong_closing", "broken_balance"]),
]


def generate(folder: Path = DATASET) -> list[dict]:
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)
    labels = []
    for kind, count, defects in PLAN:
        for index in range(count):
            defect = defects[index] if index < len(defects) else None
            layout = LAYOUTS[kind][index % len(LAYOUTS[kind])]
            if kind == "bank_statement":
                long = index in (6, 7)  # two statements run over several pages; they stay PDF
                doc = make_statement(rng, rows=70 if long else rng.randint(5, 14))
            else:
                long = False
                doc = make_invoice(rng, kind, with_tax=kind == "invoice" or index % 2 == 0)
            if defect:
                break_document(doc, defect)

            pdf = make_pdf(doc, layout, defect)
            form = "pdf" if long else ["pdf", "png", "noisy"][(index // len(LAYOUTS[kind])) % 3]  # every layout in every form
            name = f"{kind}_{index + 1:02d}"
            if form == "pdf":
                file = f"{name}.pdf"
                (folder / file).write_bytes(pdf)
            elif form == "png":
                file = f"{name}.png"
                to_image(pdf).save(folder / file)
            else:
                file = f"{name}.jpg"
                add_noise(to_image(pdf), rng).save(folder / file, quality=40)

            label = doc.model_dump(mode="json")
            if defect == "impossible_date":
                label["doc_date"] = None  # 31 February can't be stored; the right outcome is "missing, ask a human"
            labels.append({
                "file": file,
                # Tune the prompt while looking at "dev" only. "heldout" shows whether it generalises.
                "split": "heldout" if index % 5 in (1, 3) else "dev",
                "layout": layout.name, "noisy": form == "noisy", "defect": defect, "document": label,
            })
    (folder / "labels.json").write_text(json.dumps(labels, indent=1) + "\n")
    return labels


if __name__ == "__main__":
    made = generate()
    print(f"{len(made)} documents in {DATASET}: {sum(d['noisy'] for d in made)} noisy, "
          f"{sum(d['defect'] is not None for d in made)} deliberately inconsistent, "
          f"{sum(d['split'] == 'heldout' for d in made)} held out")
