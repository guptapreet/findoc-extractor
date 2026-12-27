"""Two shapes of the same data.

RawExtraction: what the model (or a human reviewer) types - text exactly as printed.
Invoice / Statement: what we store and return - typed values, money in integer paise.

app/interpret.py turns the first into the second. Field names are the same in both.
"""
import datetime
from decimal import Decimal
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field

# ---------- as printed (text) ----------


class RawLineItem(BaseModel):
    description: str | None
    quantity: str | None
    unit_price: str | None
    amount: str | None


class RawTransaction(BaseModel):
    date: str | None
    description: str | None
    debit: str | None
    credit: str | None
    balance: str | None


class RawExtraction(BaseModel):
    """`str | None` with no default means: the key is required, but its value may be null.
    So the model has to say "not on the page" explicitly; it can't just skip a field."""

    doc_type: Literal["invoice", "receipt", "bank_statement", "other"]
    # invoice and receipt
    seller_name: str | None
    seller_gstin: str | None
    buyer_name: str | None
    buyer_gstin: str | None
    doc_number: str | None
    doc_date: str | None
    line_items: list[RawLineItem]
    subtotal: str | None
    cgst: str | None
    sgst: str | None
    igst: str | None
    total: str | None
    # bank statement
    bank_name: str | None
    account_holder: str | None
    account_number: str | None
    period_start: str | None
    period_end: str | None
    opening_balance: str | None
    closing_balance: str | None
    transactions: list[RawTransaction]
    # the model's own doubts: names of fields it found hard to read
    unsure_fields: list[str]


# ---------- typed ----------

Paise = Annotated[int, Field(description="integer paise; Rs. 1.00 = 100")]


class LineItem(BaseModel):
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Paise | None = None
    amount: Paise | None = None


class Transaction(BaseModel):
    # written as datetime.date because a field called `date` would hide a type called `date`
    date: datetime.date | None = None
    description: str | None = None
    debit: Paise | None = None
    credit: Paise | None = None
    balance: Paise | None = None


class Invoice(BaseModel):
    doc_type: Literal["invoice", "receipt"]
    seller_name: str | None = None
    seller_gstin: str | None = None
    buyer_name: str | None = None
    buyer_gstin: str | None = None
    doc_number: str | None = None
    doc_date: datetime.date | None = None
    line_items: list[LineItem] = []
    subtotal: Paise | None = None
    cgst: Paise | None = None
    sgst: Paise | None = None
    igst: Paise | None = None
    total: Paise | None = None


class Statement(BaseModel):
    doc_type: Literal["bank_statement"]
    bank_name: str | None = None
    account_holder: str | None = None
    account_number: str | None = None
    period_start: datetime.date | None = None
    period_end: datetime.date | None = None
    opening_balance: Paise | None = None
    closing_balance: Paise | None = None
    transactions: list[Transaction] = []


# Pydantic looks at doc_type to decide which class to build (a "discriminated union", as in TypeScript).
Document = Annotated[Union[Invoice, Statement], Field(discriminator="doc_type")]


class Check(BaseModel):
    """Result of one validation rule."""

    name: str
    passed: bool
    fields: list[str]  # the fields this rule says something about
    message: str = ""


class FieldConfidence(BaseModel):
    score: float
    reasons: list[str] = []


class Result(BaseModel):
    """Everything the pipeline knows about one document. Stored as JSON and returned by the API."""

    document: Document
    checks: list[Check]
    confidence: dict[str, FieldConfidence]
    needs_review: bool
    money_unit: Literal["paise"] = "paise"
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
