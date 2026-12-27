"""Small correct documents for the tests. Each call returns a new copy, so tests can break them freely."""
import io
from datetime import date

from PIL import Image

from app.schemas import Invoice, LineItem, Statement, Transaction
from app.validators import gstin_check_digit

TODAY = date(2026, 12, 1)


def gstin(state: str, letters: str = "ABCDE") -> str:
    first_14 = f"{state}{letters}0000A1Z"
    return first_14 + gstin_check_digit(first_14)


def invoice(**changes) -> Invoice:
    values = dict(
        doc_type="invoice", seller_name="Nimbus Paper Works", seller_gstin=gstin("29"),
        buyer_name="Demo Retail LLP", buyer_gstin=gstin("29", "FGHIJ"), doc_number="INV-7", doc_date=date(2026, 3, 5),
        line_items=[LineItem(description="Paper", quantity=2, unit_price=50_000, amount=100_000),
                    LineItem(description="Pens", quantity=10, unit_price=1_050, amount=10_500)],
        subtotal=110_500, cgst=9_945, sgst=9_945, total=130_390,
    )
    return Invoice(**{**values, **changes})


def statement(**changes) -> Statement:
    values = dict(
        doc_type="bank_statement", bank_name="Bank of Nowhere", account_holder="Asha Testperson",
        account_number="000000001234", period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        opening_balance=100_000, closing_balance=130_000,
        transactions=[Transaction(date=date(2026, 3, 2), description="UPI", debit=20_000, balance=80_000),
                      Transaction(date=date(2026, 3, 9), description="NEFT IN", credit=50_000, balance=130_000)],
    )
    return Statement(**{**values, **changes})


def image_bytes(kind: str = "PNG", size: tuple[int, int] = (60, 40)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, format=kind)
    return out.getvalue()


def pdf_bytes(pages: int = 1) -> bytes:
    out = io.BytesIO()
    first, *rest = [Image.new("RGB", (60, 40), "white") for _ in range(pages)]
    first.save(out, format="PDF", save_all=True, append_images=rest)
    return out.getvalue()
