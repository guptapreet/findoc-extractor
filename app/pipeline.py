"""File bytes in, Result out. The API and the eval script both call process(), so the eval measures
the same code that users hit."""
import time
from datetime import date

from app.confidence import needs_review, score_fields
from app.documents import BadUpload, to_pages
from app.interpret import interpret
from app.llm import Extractor
from app.schemas import RawExtraction, Result
from app.validators import validate


def process(data: bytes, extractor: Extractor, today: date | None = None) -> tuple[Result, list[bytes]]:
    """Also returns the page images, so the reviewer sees exactly what the model saw."""
    started = time.perf_counter()
    pages = to_pages(data)
    reply = extractor.extract(pages)
    if reply.raw.doc_type == "other":
        raise BadUpload(422, "This doesn't look like an invoice, receipt or bank statement")
    result = evaluate(reply.raw, reply.model, today)
    result.input_tokens = reply.input_tokens
    result.output_tokens = reply.output_tokens
    result.latency_ms = round((time.perf_counter() - started) * 1000)
    return result, pages


def evaluate(raw: RawExtraction, model: str, today: date | None = None) -> Result:
    """Everything after the model. Human corrections go through here as well."""
    document, problems = interpret(raw)
    checks = problems + validate(document, today or date.today())
    confidence = score_fields(document, checks, raw.unsure_fields)
    return Result(document=document, checks=checks, confidence=confidence,
                  needs_review=needs_review(confidence), model=model)
