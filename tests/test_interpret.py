from datetime import date

import pytest

from app.interpret import interpret, parse_date, parse_money, parse_quantity, to_raw
from tests.fake_llm import answer_for
from tests.samples import invoice, statement


@pytest.mark.parametrize("text, paise", [
    ("1,23,456.50", 12345650), ("₹ 1,234.35", 123435), ("Rs. 99", 9900), ("500/-", 50000),
    ("0.5", 50), ("-12.00", -1200), ("INR 7.05", 705),
])
def test_money_becomes_integer_paise(text, paise):
    assert parse_money(text) == paise


@pytest.mark.parametrize("text", ["12.345", "abc", "1.2.3", "12O.00", "18%"])
def test_bad_money_is_refused_not_guessed(text):
    with pytest.raises(ValueError):
        parse_money(text)


@pytest.mark.parametrize("text", ["05/03/2026", "5-3-2026", "05-Mar-2026", "5 March 2026", "2026-03-05", "Mar 5, 2026"])
def test_dates_are_day_first(text):
    assert parse_date(text) == date(2026, 3, 5)


@pytest.mark.parametrize("text", ["31/02/2026", "31 Feb 2026", "2026", "yesterday"])
def test_impossible_dates_are_refused(text):
    with pytest.raises(ValueError):
        parse_date(text)


def test_quantity():
    assert [str(parse_quantity(text)) for text in ("2.5", "2.50", "2.00", "1,000")] == ["2.5", "2.5", "2", "1000"]
    for bad in ("NaN", "Infinity", "-1", "two"):
        with pytest.raises(ValueError):
            parse_quantity(bad)


@pytest.mark.parametrize("document", [invoice(), statement(), invoice(cgst=None, sgst=None, igst=19_890)])
def test_round_trip_text_and_back(document):
    again, problems = interpret(to_raw(document))
    assert again == document
    assert problems == []


def test_unreadable_values_become_none_with_a_reason():
    raw = answer_for(invoice(), total="13O3.90")
    raw.line_items[1].amount = "??"
    document, problems = interpret(raw)
    assert document.total is None and document.line_items[1].amount is None
    assert {p.fields[0] for p in problems} == {"total", "line_items"}
    assert "row 2 amount" in next(p.message for p in problems if p.fields == ["line_items"])


def test_gstin_spaces_and_case_are_cleaned():
    good = invoice().seller_gstin
    document, _ = interpret(answer_for(invoice(), seller_gstin=f"{good[:5].lower()} {good[5:]}"))
    assert document.seller_gstin == good
