"""Upload -> review -> audit trail, over HTTP, with the fake extractor."""
import logging

import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.logs import JsonFormatter
from app.main import create_app
from tests.fake_llm import FakeExtractor, answer_for
from tests.samples import image_bytes, invoice, pdf_bytes, statement


@pytest.fixture
def start(tmp_path):
    """Call start(answer) to get a client for an app whose "model" always gives that answer."""
    return lambda answer: TestClient(create_app(FakeExtractor(answer), tmp_path))


def upload(client, data=None, name="bill.png"):
    return client.post("/documents", files={"file": (name, data or image_bytes())})


def form_for(document, **changes) -> dict:
    """What the browser would post back if the reviewer changed only `changes`."""
    raw = answer_for(document)
    form = {k: v or "" for k, v in raw.model_dump().items() if not isinstance(v, list)}
    for table in ("line_items", "transactions"):
        for number, row in enumerate(getattr(raw, table)):
            form.update({f"{table}.{number}.{k}": v or "" for k, v in row.model_dump().items()})
    return {**form, "reviewer": "Preet", "action": "approve", **changes}


def test_clean_document_is_approved_automatically(start):
    client = start(answer_for(invoice()))
    response = upload(client, pdf_bytes(2), "bill.pdf")
    body = response.json()
    assert response.status_code == 201
    assert body["document"]["total"] == 130_390 and body["money_unit"] == "paise"
    assert body["needs_review"] is False
    stored = client.get(f"/documents/{body['id']}").json()
    assert stored["status"] == "auto_approved" and stored["audit"] == []


def test_correction_is_saved_with_an_audit_trail(start):
    client = start(answer_for(invoice(), total="1,808.90"))  # misread: 1303.90
    document_id = upload(client).json()["id"]
    assert "total says 1808.90" in client.get(f"/review/{document_id}").text

    response = client.post(f"/review/{document_id}", data=form_for(invoice(), total="1,303.90"), follow_redirects=False)
    assert response.status_code == 303

    stored = client.get(f"/documents/{document_id}").json()
    assert stored["status"] == "approved" and stored["document"]["total"] == 130_390
    assert stored["needs_review"] is False
    trail = [(a["action"], a["field"], a["old_value"], a["new_value"], a["reviewer"]) for a in stored["audit"]]
    assert trail == [("corrected", "total", "1808.90", "1303.90", "Preet"), ("approved", None, None, None, "Preet")]


def test_a_document_that_really_is_wrong_can_be_approved_as_printed(start):
    client = start(answer_for(invoice(total=1)))
    document_id = upload(client).json()["id"]
    client.post(f"/review/{document_id}", data=form_for(invoice(total=1)))
    stored = client.get(f"/documents/{document_id}").json()
    assert stored["status"] == "approved"
    assert any(c["name"] == "total_adds_up" and not c["passed"] for c in stored["checks"])
    assert [a["action"] for a in stored["audit"]] == ["approved"]


def test_rows_can_be_added_and_removed(start):
    one_row = invoice(line_items=invoice().line_items[:1])
    client = start(answer_for(one_row))
    document_id = upload(client).json()["id"]
    form = form_for(one_row, **{"line_items.1.description": "Pens", "line_items.1.quantity": "10",
                                "line_items.1.unit_price": "10.50", "line_items.1.amount": "105.00",
                                "line_items.2.description": "", "line_items.2.amount": ""})
    client.post(f"/review/{document_id}", data=form)
    stored = client.get(f"/documents/{document_id}").json()
    assert len(stored["document"]["line_items"]) == 2 and stored["needs_review"] is False


@pytest.mark.parametrize("changes, message", [({"total": "abc"}, "not an amount"), ({"reviewer": " "}, "enter your name")])
def test_bad_review_input_changes_nothing(start, changes, message):
    client = start(answer_for(invoice(total=1)))
    document_id = upload(client).json()["id"]
    response = client.post(f"/review/{document_id}", data=form_for(invoice(), **changes))
    assert response.status_code == 422 and message in response.text
    stored = client.get(f"/documents/{document_id}").json()
    assert stored["status"] == "needs_review" and stored["audit"] == []


def test_second_review_is_refused(start):
    client = start(answer_for(invoice(total=1)))
    document_id = upload(client).json()["id"]
    assert client.post(f"/review/{document_id}", data=form_for(invoice())).status_code == 200
    assert client.post(f"/review/{document_id}", data=form_for(invoice(total=5))).status_code == 409
    assert client.get(f"/documents/{document_id}").json()["document"]["total"] == 130_390


def test_reject(start):
    client = start(answer_for(statement(closing_balance=1)))
    document_id = upload(client).json()["id"]
    client.post(f"/review/{document_id}", data={"reviewer": "Preet", "action": "reject"})
    stored = client.get(f"/documents/{document_id}").json()
    assert stored["status"] == "rejected" and [a["action"] for a in stored["audit"]] == ["rejected"]


def test_document_text_is_escaped_in_the_page(start):
    client = start(answer_for(invoice(), seller_name='"><script>alert(1)</script>'))
    document_id = upload(client, name="<b>x</b>.png").json()["id"]
    for page in ("/", f"/review/{document_id}"):
        text = client.get(page).text
        assert "<script>alert" not in text and "<b>x</b>" not in text


def test_pages_are_our_own_images_not_the_uploaded_file(start):
    client = start(answer_for(invoice()))
    original = image_bytes() + b"<script>alert(1)</script>"  # extra bytes after the picture
    document_id = upload(client, original, name="page.html").json()["id"]
    response = client.get(f"/documents/{document_id}/pages/1")
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.content.startswith(b"\x89PNG") and b"<script>" not in response.content
    for missing in ("pages/0", "pages/2", "pages/x", "file"):
        assert client.get(f"/documents/{document_id}/{missing}").status_code in (404, 422)


def test_refusals(start, monkeypatch):
    client = start(answer_for(invoice()).model_copy(update={"doc_type": "other"}))
    assert upload(client).status_code == 422
    assert upload(client, b"hello").status_code == 415
    monkeypatch.setattr(config, "MAX_FILE_BYTES", 10)
    monkeypatch.setattr("app.documents.MAX_FILE_BYTES", 10)
    assert upload(client).status_code == 413
    assert client.get("/documents/nope").status_code == 404
    assert "Nothing uploaded yet" in client.get("/").text


def test_server_without_a_key_starts_and_explains(tmp_path, monkeypatch):
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", None)
    client = TestClient(create_app(data_dir=tmp_path))
    assert client.get("/").status_code == 200
    response = upload(client)
    assert response.status_code == 503 and "not connected to a model" in response.json()["detail"]
    assert client.get("/healthz").json() == {"status": "ok", "model_key": "missing"}


def test_logs_contain_no_document_data(start, caplog):
    caplog.set_level(logging.DEBUG)
    client = start(answer_for(statement(closing_balance=1)))
    document_id = upload(client, name="asha-testperson.png").json()["id"]
    client.post(f"/review/{document_id}", data=form_for(statement()))
    ours = " ".join(JsonFormatter().format(r) for r in caplog.records if r.name.startswith("app"))
    assert document_id in ours
    for secret in ("Asha", "asha", "000000001234", "Nowhere"):
        assert secret not in ours
