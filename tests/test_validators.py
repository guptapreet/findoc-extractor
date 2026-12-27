from datetime import date

import pytest

from app.schemas import LineItem
from app.validators import gstin_problem, validate
from tests.samples import TODAY, gstin, invoice, statement


def failed(document) -> set[str]:
    return {c.name for c in validate(document, TODAY) if not c.passed}


def test_correct_documents_pass_every_check():
    for document in (invoice(), statement()):
        checks = validate(document, TODAY)
        assert len(checks) >= 6
        assert failed(document) == set()


# ---------- GSTIN ----------


def test_gstin_checksum_against_a_published_example():
    # A sample number widely used in GSTIN documentation: it checks our formula against something
    # we did not compute ourselves.
    assert gstin_problem("27AAPFU0939F1ZV") is None


def test_every_single_character_misread_in_a_gstin_is_caught():
    good = gstin("29")
    for position in range(15):
        for char in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if char != good[position]:
                assert gstin_problem(good[:position] + char + good[position + 1:]), (position, char)


@pytest.mark.parametrize("bad", ["", "29ABCDE", "2XABCDE0000A1Z5", gstin("29") + "0"])
def test_gstin_format(bad):
    assert gstin_problem(bad) == "GSTIN format is wrong"


# ---------- invoice arithmetic ----------


def test_line_math():
    items = invoice().line_items
    items[0].quantity = 3
    assert failed(invoice(line_items=items)) == {"line_math"}


def test_missing_line_makes_the_subtotal_check_fail():
    assert failed(invoice(line_items=invoice().line_items[:1])) == {"subtotal_adds_up"}


def test_row_without_an_amount_is_reported():
    assert "rows_complete" in failed(invoice(line_items=[LineItem(description="Paper")]))


@pytest.mark.parametrize("difference, ok", [(0, True), (50, True), (-50, True), (51, False), (100_00, False)])
def test_total_allows_rounding_to_the_nearest_rupee_only(difference, ok):
    assert ("total_adds_up" not in failed(invoice(total=130_390 + difference))) == ok


def test_total_without_a_printed_subtotal_uses_the_line_items():
    receipt = invoice(doc_type="receipt", subtotal=None, cgst=None, sgst=None, total=110_500)
    assert failed(receipt) == set()


def test_future_date():
    assert failed(invoice(doc_date=date(2027, 1, 1))) == {"date_not_in_future"}


# ---------- GST ----------


def test_cgst_and_sgst_must_be_equal():
    assert failed(invoice(cgst=10_000, sgst=9_890)) == {"gst_split"}


def test_only_one_half_of_the_split_present():
    assert failed(invoice(cgst=19_890, sgst=None)) == {"gst_split"}


def test_igst_together_with_cgst_and_sgst():
    assert "gst_split" in failed(invoice(igst=100, total=130_490))


def test_same_state_should_not_use_igst():
    assert failed(invoice(cgst=None, sgst=None, igst=19_890)) == {"gst_matches_states"}


def test_different_states_should_use_igst():
    other_state = gstin("27", "FGHIJ")
    assert failed(invoice(buyer_gstin=other_state)) == {"gst_matches_states"}
    assert failed(invoice(buyer_gstin=other_state, cgst=None, sgst=None, igst=19_890)) == set()


def test_gst_without_a_seller_gstin():
    assert failed(invoice(seller_gstin=None)) == {"gst_needs_seller_gstin"}


# ---------- bank statement ----------


def test_running_balance_names_only_the_wrong_row():
    document = statement(closing_balance=139_000)
    document.transactions[1].balance = 139_000
    check = next(c for c in validate(document, TODAY) if c.name == "running_balance")
    assert not check.passed and "[2]" in check.message


def test_first_row_is_checked_against_the_opening_balance():
    assert failed(statement(opening_balance=1)) == {"running_balance"}


def test_closing_balance():
    assert failed(statement(closing_balance=1)) == {"closing_balance_matches"}


def test_row_with_both_debit_and_credit():
    document = statement()
    document.transactions[0].credit = 5
    assert "debit_or_credit" in failed(document)


def test_statement_dates():
    assert failed(statement(period_start=date(2026, 3, 5))) == {"dates_in_period"}
    assert "period_valid" in failed(statement(period_end=date(2026, 2, 1)))
