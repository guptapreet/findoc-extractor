"""The generator and the scoring. The perfect answers used here are the labels themselves, so these
tests prove that the ruler is straight, not that the model is good."""
import json
from datetime import date

import pytest
from pydantic import TypeAdapter

from app.documents import to_pages
from app.pipeline import evaluate
from app.schemas import Document
from app.validators import validate
from evals import run
from evals.generate import DEFECTS, generate
from evals.scoring import compare, summarize
from tests.fake_llm import answer_for
from tests.samples import TODAY, invoice


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    folder = tmp_path_factory.mktemp("dataset")
    return folder, generate(folder)


def test_dataset_shape(dataset):
    folder, labels = dataset
    assert len(labels) == 50 and len({d["file"] for d in labels}) == 50
    assert {d["defect"] for d in labels} == {None, *DEFECTS}
    assert sum(d["noisy"] for d in labels) >= 10
    for label in labels:
        assert to_pages((folder / label["file"]).read_bytes())


def test_each_defect_breaks_exactly_the_rule_it_should(dataset):
    for label in dataset[1]:
        document = TypeAdapter(Document).validate_python(label["document"])
        failed = {c.name for c in validate(document, date(2026, 12, 1)) if not c.passed}
        # The impossible date is null in the label, so no rule sees it; it counts as a missing field.
        expected = set() if label["defect"] in (None, "impossible_date") else {DEFECTS[label["defect"]]}
        assert failed == expected, label["file"]


def test_same_seed_gives_the_same_files(dataset, tmp_path):
    folder, labels = dataset
    assert generate(tmp_path) == labels
    for label in labels:
        assert (tmp_path / label["file"]).read_bytes() == (folder / label["file"]).read_bytes()


def expected_json(document) -> dict:
    return json.loads(document.model_dump_json())


def test_compare_counts_only_fields_that_exist():
    result = evaluate(answer_for(invoice()), "FAKE", TODAY)
    score = compare(expected_json(invoice()), result)
    assert score["fields"] == score["fields_ok"] == 11  # igst is empty on both sides, so it isn't counted
    assert score["cells"] == score["cells_ok"] == 8


def test_compare_separates_flagged_from_missed_errors():
    result = evaluate(answer_for(invoice(), total="9.00", seller_name="Nimbus Paper Work"), "FAKE", TODAY)
    score = compare(expected_json(invoice()), result)
    assert set(score["wrong"]) == {"total", "seller_name"}
    assert score["missed"] == ["seller_name"]  # no rule can test a name


def test_missing_row_costs_all_its_cells():
    raw = answer_for(invoice())
    raw.line_items.pop()
    score = compare(expected_json(invoice()), evaluate(raw, "FAKE", TODAY))
    assert score["cells"] - score["cells_ok"] == 4


def test_summary():
    base = dict(split="dev", noisy=False, defect=None, doc_type="invoice", cells=0, cells_ok=0, missed=[],
                input_tokens=10, output_tokens=5, fields=10)
    rows = [{**base, "fields_ok": 10, "needs_review": False, "latency_ms": 100},
            {**base, "fields_ok": 5, "needs_review": True, "latency_ms": 300, "defect": "wrong_total", "missed": ["a"]},
            {**base, "error": "timeout"}]
    summary = summarize(rows)
    assert summary["documents_completed"] == "2/3"
    assert summary["field_accuracy"] == "75.0% (15/20)"
    assert summary["inconsistent_docs_caught"] == "100.0% (1/1)"
    assert summary["clean_docs_sent_to_review"] == "0.0% (0/1)"
    assert summary["wrong_values_not_flagged"] == 1 and summary["median_latency_ms"] == 200


def test_eval_refuses_to_run_without_a_key(monkeypatch):
    monkeypatch.setattr("app.config.GEMINI_API_KEY", None)
    monkeypatch.setattr("sys.argv", ["run"])
    with pytest.raises(SystemExit, match="Nothing was run"):
        run.main()
