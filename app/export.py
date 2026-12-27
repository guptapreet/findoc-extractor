"""One document as CSV: a row per line item or transaction, with the document's own fields repeated on each.
Repeating looks wasteful, but one plain table is what Excel, pandas and accounting imports can read."""
import csv
import io

from app.interpret import PARSERS, format_value, parse_code
from app.schemas import Result


def safe_cell(name: str, value: object) -> str:
    """Excel runs a cell that starts with one of these characters as a formula, and the text came from a
    stranger's document. A leading ' turns it into text. Money, dates and quantities were parsed, so they are
    safe, and must stay untouched: -5.00 is a real amount."""
    text = format_value(name, value)
    if PARSERS.get(name) in (None, parse_code) and text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def to_csv(result: Result, status: str) -> str:
    document = result.document
    table = "transactions" if document.doc_type == "bank_statement" else "line_items"
    rows = getattr(document, table)
    fields = {name: safe_cell(name, getattr(document, name)) for name in type(document).model_fields if name != table}

    row_type = type(document).model_fields[table].annotation.__args__[0]  # list[LineItem] -> LineItem
    columns = [f"row_{name}" for name in row_type.model_fields]
    out = io.StringIO()
    writer = csv.DictWriter(out, ["status", *fields, *columns])
    writer.writeheader()
    for row in rows or [row_type()]:  # a document without rows still gets one line
        cells = {f"row_{name}": safe_cell(name, getattr(row, name)) for name in row_type.model_fields}
        writer.writerow({"status": status, **fields, **cells})
    return out.getvalue()
