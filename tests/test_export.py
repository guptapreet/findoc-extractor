import csv
import io
from datetime import date

from app.export import to_csv
from app.pipeline import evaluate
from tests.fake_llm import answer_for
from tests.samples import invoice, statement


def rows_of(document, **changes) -> list[dict]:
    result = evaluate(answer_for(document, **changes), "fake", date(2026, 12, 1))
    return list(csv.DictReader(io.StringIO(to_csv(result, "approved"))))


def test_one_row_per_line_item():
    rows = rows_of(invoice())
    assert [r["row_description"] for r in rows] == ["Paper", "Pens"]
    assert [r["row_amount"] for r in rows] == ["1000.00", "105.00"]
    assert {r["total"] for r in rows} == {"1303.90"} and rows[0]["status"] == "approved"


def test_statement_and_empty_table():
    rows = rows_of(statement(opening_balance=-500))
    assert rows[0]["row_date"] == "02/03/2026" and rows[1]["row_credit"] == "500.00"
    assert rows[0]["opening_balance"] == "-5.00"  # a real negative amount is not touched
    assert len(rows_of(invoice(line_items=[]))) == 1


def test_a_cell_can_not_be_a_formula():
    row = rows_of(invoice(), seller_name='=HYPERLINK("http://x")', seller_gstin="=1+1", doc_number="@x")[0]
    assert row["seller_name"].startswith("'=") and row["seller_gstin"] == "'=1+1" and row["doc_number"] == "'@x"
