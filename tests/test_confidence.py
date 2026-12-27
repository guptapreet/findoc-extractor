from app.llm import ModelReply
from app.pipeline import evaluate
from tests.fake_llm import answer_for
from tests.samples import TODAY, invoice, statement


def result_for(document, unsure=None, **changes):
    return evaluate(answer_for(document, unsure, **changes), "FAKE", TODAY)


def test_clean_document_skips_review():
    result = result_for(invoice())
    assert not result.needs_review
    # A field backed by a passing check ranks above one that no rule can test.
    assert result.confidence["total"].score > result.confidence["seller_name"].score


def test_failed_check_lowers_the_fields_it_names():
    result = result_for(invoice(), total="9.00")
    assert result.needs_review
    assert result.confidence["total"].score < 0.5
    assert "total says 9.00" in result.confidence["total"].reasons[0]
    assert result.confidence["doc_number"].score > 0.8


def test_missing_required_field_needs_review_but_missing_optional_does_not():
    assert result_for(invoice(), doc_number=None).confidence["doc_number"].score == 0
    assert not result_for(invoice(), buyer_name=None).needs_review
    assert result_for(statement(transactions=[])).needs_review


def test_model_doubt_is_enough_for_review():
    result = result_for(invoice(), unsure=["seller_name"])
    assert result.needs_review and result.confidence["seller_name"].score == 0.5


def test_doubt_about_a_cell_counts_for_the_whole_table():
    for name in ("line_items[1].amount", "line_items.0.quantity", "unit_price"):
        assert result_for(invoice(), unsure=[name]).confidence["line_items"].score == 0.5


def test_model_reply_defaults():
    assert ModelReply(raw=answer_for(invoice()), model="FAKE").input_tokens == 0
