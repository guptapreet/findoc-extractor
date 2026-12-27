"""The adapter's own logic (retry, timeout, schema errors), with a stand-in for Google's client.
Nothing here calls Gemini, so nothing here says how good the model is."""
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors

from app import llm
from app.llm import ExtractorError, GeminiExtractor
from tests.fake_llm import answer_for
from tests.samples import invoice

GOOD = SimpleNamespace(text=answer_for(invoice()).model_dump_json(), usage_metadata=None)


class StandInClient:
    """Plays back a list of outcomes: exceptions are raised, anything else is returned."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.models = self  # so that client.models.generate_content works

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def api_error(code: int) -> errors.APIError:
    return errors.APIError(code, {"error": {"message": "no"}})


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[float]:
    """Replaces time.sleep, so tests are instant and we can look at the delays."""
    delays: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", delays.append)
    return delays


def failure(*outcomes) -> int:
    with pytest.raises(ExtractorError) as caught:
        GeminiExtractor(client=StandInClient(*outcomes)).extract([b"png"])
    return caught.value.status


def test_retries_when_busy_with_growing_delays(waits):
    client = StandInClient(api_error(429), api_error(503), GOOD)
    reply = GeminiExtractor(client=client).extract([b"png"])
    assert reply.raw.doc_number == "INV-7"
    assert len(client.calls) == 3
    assert 2 <= waits[0] <= 3 and 4 <= waits[1] <= 5


def test_gives_up_after_the_last_attempt(waits):
    assert failure(*[api_error(503)] * 4) == 503
    assert len(waits) == 3


def test_other_errors_are_not_retried(waits):
    assert failure(api_error(400)) == 502
    assert failure(httpx.ReadTimeout("slow")) == 504
    assert failure(httpx.ConnectError("down")) == 502
    assert waits == []


def test_the_eval_can_retry_timeouts():
    slow = httpx.ReadTimeout("slow")
    client = StandInClient(slow, GOOD)
    assert GeminiExtractor(client=client, retry_timeouts=True).extract([b"png"]).raw.doc_number == "INV-7"
    with pytest.raises(ExtractorError) as caught:
        GeminiExtractor(client=StandInClient(slow, slow), attempts=2, retry_timeouts=True).extract([b"png"])
    assert caught.value.status == 504


def test_the_web_app_stops_retrying_after_a_while(waits):
    client = StandInClient(api_error(503), api_error(503), GOOD)
    with pytest.raises(ExtractorError) as caught:
        GeminiExtractor(client=client, stop_retrying_after_s=3.5).extract([b"png"])
    assert caught.value.status == 503 and len(client.calls) == 2  # the second wait, 4 s or more, would be too long


def test_a_used_up_daily_quota_is_not_retried(waits):
    details = {"error": {"message": "quota", "details": [{"violations": [
        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}
    with pytest.raises(ExtractorError, match="tomorrow"):
        GeminiExtractor(client=StandInClient(errors.APIError(429, details))).extract([b"png"])
    assert waits == []


def test_answer_that_breaks_the_schema():
    for text in ("not json", '{"doc_type": "invoice"}', None):
        assert failure(SimpleNamespace(text=text, usage_metadata=None)) == 502


def test_request_asks_for_our_schema():
    client = StandInClient(GOOD)
    GeminiExtractor(client=client).extract([b"one", b"two"])
    call = client.calls[0]
    assert len(call["contents"]) == 2
    assert "total" in call["config"].response_json_schema["required"]


def test_missing_key_is_explained(monkeypatch):
    monkeypatch.setattr(llm.config, "GEMINI_API_KEY", None)
    with pytest.raises(ExtractorError, match="GEMINI_API_KEY is missing"):
        GeminiExtractor()


def test_the_real_client_accepts_our_request(monkeypatch):
    """Uses the real SDK with a made-up key and a local stand-in for the network: checks that the SDK
    can turn our images, schema and timeout into a request, without sending anything."""
    sent = {}

    def answer(request: httpx.Request) -> httpx.Response:
        sent["body"], sent["timeout"] = request.read().decode(), request.extensions["timeout"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": GOOD.text}]}}],
                                         "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7}})

    from google import genai
    options = genai.types.HttpOptions(timeout=60_000, client_args={"transport": httpx.MockTransport(answer)})
    client = genai.Client(api_key="made-up", http_options=options)
    reply = GeminiExtractor(client=client).extract([b"png"])
    assert (reply.input_tokens, reply.output_tokens) == (11, 7)
    assert "unsure_fields" in sent["body"] and "application/json" in sent["body"]
    assert sent["timeout"]["read"] == 60


def test_every_request_on_the_network_is_counted(waits):
    """The SDK must not retry behind our back, or the daily cap would count too little."""
    from google import genai
    sent, counted = [], []

    def busy(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(503, json={"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})

    options = genai.types.HttpOptions(client_args={"transport": httpx.MockTransport(busy)})
    client = genai.Client(api_key="made-up", http_options=options)
    with pytest.raises(ExtractorError):
        GeminiExtractor(attempts=3, client=client, before_call=lambda: counted.append(1)).extract([b"png"])
    assert len(sent) == len(counted) == 3
