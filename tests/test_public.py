"""What makes the app safe on a public address, tested over HTTP: privacy between visitors, limits, errors."""
import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.main import create_app, display_name
from tests.fake_llm import FakeExtractor, answer_for
from tests.samples import image_bytes, invoice
from tests.test_api import form_for, upload
from tests.test_llm import GOOD, StandInClient, api_error


@pytest.fixture
def app(tmp_path):
    return create_app(FakeExtractor(answer_for(invoice(total=1))), tmp_path)  # total=1: needs review


def use_stand_in_gemini(monkeypatch, *outcomes) -> StandInClient:
    """The real adapter and the real daily cap, with only Google's client replaced."""
    client = StandInClient(*outcomes)
    monkeypatch.setattr(llm.genai, "Client", lambda **options: client)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "made-up")
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    return client


# ---------- one visitor can't reach another's documents ----------


def test_a_stranger_can_not_see_change_or_delete_a_document(app):
    owner, stranger = TestClient(app), TestClient(app)
    document_id = upload(owner, name="mine.png").json()["id"]
    for path in ("", "/pages/1", "/export.csv"):
        assert owner.get(f"/documents/{document_id}{path}").status_code == 200
        assert stranger.get(f"/documents/{document_id}{path}").status_code == 404
    assert stranger.get(f"/review/{document_id}").status_code == 404
    assert stranger.post(f"/review/{document_id}", data=form_for(invoice())).status_code == 404
    assert stranger.delete(f"/documents/{document_id}").status_code == 404
    assert "mine.png" in owner.get("/").text and "mine.png" not in stranger.get("/").text
    assert owner.get(f"/documents/{document_id}").json()["status"] == "needs_review"


def test_the_visitor_cookie(app, monkeypatch):
    client = TestClient(app)
    cookie = client.get("/").headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" not in cookie
    assert client.get("/").headers["set-cookie"].split(";")[0] == cookie.split(";")[0]  # the same visitor
    assert "set-cookie" not in client.get("/healthz").headers
    short = TestClient(app, cookies={"visitor": "guess"}).get("/")
    assert "visitor=guess" not in short.headers["set-cookie"]
    monkeypatch.setattr(config, "HTTPS", True)
    secure = client.get("/").headers
    assert "Secure" in secure["set-cookie"] and "strict-transport-security" in secure


def test_delete(app):
    client = TestClient(app)
    document_id = upload(client).json()["id"]
    client.post(f"/review/{document_id}", data=form_for(invoice()))
    assert client.delete(f"/documents/{document_id}").status_code == 204
    assert client.get(f"/documents/{document_id}").status_code == 404


def test_expired_documents_are_deleted_while_the_server_runs(app, tmp_path, monkeypatch):
    long_ago = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    monkeypatch.setattr("app.store.now", lambda: long_ago)
    upload(TestClient(app))
    assert len(list((tmp_path / "uploads").iterdir())) == 1
    with TestClient(app) as client:  # `with` runs the startup code, which starts the clean-up
        for _ in range(100):
            if not list((tmp_path / "uploads").iterdir()):
                break
            client.get("/healthz")
    assert not list((tmp_path / "uploads").iterdir())


# ---------- limits ----------


def test_too_many_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UPLOADS_PER_HOUR", 2)
    app = create_app(FakeExtractor(answer_for(invoice())), tmp_path)
    # Refused files count as well, and a new cookie doesn't help.
    assert [upload(TestClient(app), data).status_code for data in (None, b"hello", None)] == [201, 415, 429]
    refused = upload(TestClient(app))
    assert "try again in" in refused.json()["detail"] and int(refused.headers["retry-after"]) > 0


def test_a_body_over_the_limit_is_cut_off_before_it_is_stored(app, monkeypatch):
    monkeypatch.setattr(config, "MAX_FILE_BYTES", 1000)
    response = upload(TestClient(app), b"x" * 200_000)
    assert response.status_code == 413 and "larger than" in response.json()["detail"]


def test_the_daily_cap_counts_retries_too(tmp_path, monkeypatch):
    gemini = use_stand_in_gemini(monkeypatch, GOOD, api_error(503), GOOD, GOOD)
    monkeypatch.setattr(config, "MODEL_CALLS_PER_DAY", 3)
    client = TestClient(create_app(data_dir=tmp_path))
    assert [upload(client).status_code for _ in range(3)] == [201, 201, 503]
    assert "for today" in upload(client).json()["detail"]
    assert len(gemini.calls) == 3


def test_a_model_that_is_down_gives_a_friendly_message(tmp_path, monkeypatch):
    use_stand_in_gemini(monkeypatch, *[api_error(503)] * 3)
    client = TestClient(create_app(data_dir=tmp_path))
    response = upload(client)
    assert response.status_code == 503 and "try again in a minute" in response.json()["detail"]
    assert "Nothing uploaded yet" in client.get("/").text


def test_a_busy_server_says_so_and_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UPLOADS_AT_ONCE", 1)
    inner = []

    class UploadsAgainWhileReading(FakeExtractor):
        def extract(self, pages):
            inner.append(upload(client).status_code)  # a second upload while the first is still running
            return super().extract(pages)

    client = TestClient(create_app(UploadsAgainWhileReading(answer_for(invoice())), tmp_path))
    assert upload(client).status_code == 201 and inner == [503]
    assert upload(client, b"hello").status_code == 415  # a failed upload gives its slot back...
    assert upload(client).status_code == 201  # ...so the next one works


# ---------- requests and errors ----------


def test_security_headers_are_on_every_response(app):
    client = TestClient(app)
    for path in ("/", "/static/app.js", "/nowhere", "/healthz"):
        headers = client.get(path).headers
        assert "script-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff" and headers["x-request-id"]
    assert client.get("/").headers["cache-control"] == "no-store"
    assert "<script>" not in client.get("/").text and "style=" not in client.get("/").text  # the policy blocks inline code


def test_a_form_on_another_site_is_refused(app):
    client = TestClient(app)
    for site, status in (("cross-site", 403), ("same-site", 403), ("same-origin", 201)):
        response = client.post("/documents", files={"file": ("a.png", image_bytes())}, headers={"Sec-Fetch-Site": site})
        assert response.status_code == status


def test_errors_are_a_page_for_people_and_json_for_scripts(app):
    client = TestClient(app)
    page = client.get("/review/nope", headers={"Accept": "text/html"})
    assert page.status_code == 404 and "<h1>No such document" in page.text
    as_json = client.get("/review/nope")
    assert as_json.json()["request_id"] == as_json.headers["x-request-id"]
    assert client.post("/documents").json()["detail"] == "Missing or invalid: file"


def test_a_bug_shows_no_details_and_logs_no_content(tmp_path, caplog):
    class Broken:
        def extract(self, pages):
            raise RuntimeError("could not read Asha Testperson")

    response = upload(TestClient(create_app(Broken(), tmp_path)))
    assert response.status_code == 500
    assert "Asha" not in response.text and response.headers["x-request-id"]
    assert "content-security-policy" in response.headers
    from app.logs import JsonFormatter
    lines = " ".join(JsonFormatter().format(r) for r in caplog.records if r.name.startswith("app"))
    assert "RuntimeError" in lines and "Asha" not in lines


def test_request_log_has_the_route_but_not_the_path(app, caplog):
    caplog.set_level(logging.INFO)
    client = TestClient(app)
    client.get("/review/asha-testperson")
    client.get("/asha-testperson")
    routes = [r.data["route"] for r in caplog.records if r.getMessage() == "request"]
    assert routes == ["/review/{document_id}", "no route"]


@pytest.mark.parametrize("changes, status", [
    ({"line_items.0.quantity": "1E+999999"}, 422), ({"total": "9" * 400}, 422), ({"total": "9" * 501}, 422),
    ({f"line_items.{'9' * 5000}.amount": "1"}, 303),  # an impossible row number is ignored
])
def test_absurd_review_values_do_not_crash(app, changes, status):
    client = TestClient(app)
    document_id = upload(client).json()["id"]
    response = client.post(f"/review/{document_id}", data=form_for(invoice(), **changes), follow_redirects=False)
    assert response.status_code == status


def test_a_statement_with_many_rows_can_be_reviewed(app):
    client = TestClient(app)
    document_id = upload(client).json()["id"]
    many = {f"line_items.{n}.amount": "1" for n in range(1500)}
    response = client.post(f"/review/{document_id}", data=form_for(invoice(), **many), follow_redirects=False)
    assert response.status_code == 303


def test_export(app):
    client = TestClient(app)
    document_id = upload(client).json()["id"]
    response = client.get(f"/documents/{document_id}/export.csv")
    assert response.headers["content-type"].startswith("text/csv")
    assert f"findoc-{document_id[:8]}.csv" in response.headers["content-disposition"]
    assert "needs_review" in response.text and "Paper" in response.text


def test_samples_exist(app):
    client = TestClient(app)
    from app.main import SAMPLES
    for sample in SAMPLES:
        assert client.get(f"/static/samples/{sample['file']}").status_code == 200


def test_display_name():
    assert display_name("../../etc/passwd") == "passwd"
    assert display_name("C:\\bills\\may.pdf") == "may.pdf"
    assert display_name("a\r\nb\u202egpj.exe") == "abgpj.exe"
    assert display_name("x" * 500) == "x" * 100
    assert display_name(None) == display_name("/") == "unnamed"
