import json
import logging
import sys

from app.logs import JsonFormatter, mask, request_id
from tests.samples import gstin


def log_line(message: str, exc_info=None, **data) -> dict:
    record = logging.LogRecord("x", logging.ERROR, "", 0, message, None, exc_info)
    record.data = data
    return json.loads(JsonFormatter().format(record))


def test_identifiers_are_masked():
    text = f"{gstin('29')} ABCDE0000A 000000001234 98765 43210 +919876543210 a.b@example.com asha@upi"
    for masked in (mask(text), log_line(text)["message"]):
        for secret in ("ABCDE", "1234", "43210", "asha", "example"):
            assert secret not in masked


def test_ordinary_log_text_is_left_alone():
    text = '2026-12-22 10:15:00 "POST /documents" 201, 1234 ms, id 3f2a9c1be04d4d1c8a77'
    assert mask(text) == text


def test_a_line_is_json_with_the_request_id_and_extra_fields():
    token = request_id.set("abc123")
    entry = log_line("request", status=200)
    request_id.reset(token)
    assert entry["request_id"] == "abc123" and entry["status"] == 200 and entry["level"] == "ERROR"


def test_an_exception_is_logged_without_its_message():
    try:
        raise ValueError("bad name: Asha Testperson")
    except ValueError:
        entry = log_line("failed", exc_info=sys.exc_info())
    assert entry["error"] == "ValueError"
    assert "test_logs.py" in entry["at"][0]
    assert "Asha" not in json.dumps(entry)
