"""One score per field, from the validators plus the model's own doubts.

The scores are hand-picked ranks, NOT probabilities: 0.95 does not mean "right 95% of the time".
They only decide who looks at the field, a human or nobody.
"""
from app.config import REVIEW_THRESHOLD
from app.schemas import Check, FieldConfidence, Invoice, LineItem, Statement, Transaction

CHECKED_AND_PASSED = 0.95  # a rule covered this field and agreed
NOT_COVERED = 0.85  # no rule can test it (names, for example), and the model had no doubts
MODEL_UNSURE = 0.5
CHECK_FAILED = 0.2
REQUIRED_BUT_MISSING = 0.0

REQUIRED = {
    "invoice": ["seller_name", "doc_number", "doc_date", "line_items", "total"],
    "receipt": ["seller_name", "doc_date", "line_items", "total"],
    "bank_statement": ["bank_name", "account_holder", "account_number", "period_start", "period_end",
                       "opening_balance", "closing_balance", "transactions"],
}


def field_names(unsure: list[str], document: Invoice | Statement) -> set[str]:
    """The model may write "line_items[2].amount" or just "amount"; we score a table as one field."""
    table, row = ("transactions", Transaction) if isinstance(document, Statement) else ("line_items", LineItem)
    names = {name.split("[")[0].split(".")[0].strip() for name in unsure}
    return {table if name in row.model_fields else name for name in names}


def score_fields(document: Invoice | Statement, checks: list[Check], unsure: list[str]) -> dict[str, FieldConfidence]:
    unsure_fields = field_names(unsure, document)
    scores = {}
    for field in type(document).model_fields:
        value = getattr(document, field)
        failed = [c.message for c in checks if field in c.fields and not c.passed]
        passed = [c for c in checks if field in c.fields and c.passed]

        # Worst news first.
        if failed:
            scores[field] = FieldConfidence(score=CHECK_FAILED, reasons=failed)
        elif field in REQUIRED[document.doc_type] and value in (None, []):
            scores[field] = FieldConfidence(score=REQUIRED_BUT_MISSING, reasons=["required field is missing"])
        elif field in unsure_fields:
            scores[field] = FieldConfidence(score=MODEL_UNSURE, reasons=["the model said this was hard to read"])
        else:
            scores[field] = FieldConfidence(score=CHECKED_AND_PASSED if passed else NOT_COVERED)
    return scores


def label(score: float) -> str:
    """What the page shows. Words, because a number like 0.95 would be read as a probability."""
    names = {CHECKED_AND_PASSED: "Checks passed", NOT_COVERED: "Read, no rule to check it",
             MODEL_UNSURE: "Model was unsure", CHECK_FAILED: "Failed a check", REQUIRED_BUT_MISSING: "Missing"}
    return names[score]


def needs_review(confidence: dict[str, FieldConfidence]) -> bool:
    return any(c.score < REVIEW_THRESHOLD for c in confidence.values())
