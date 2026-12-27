"""TESTS ONLY. FakeExtractor is not a model: it returns whatever answer it was given and never looks
at the page. Any number produced with it says nothing about accuracy."""
from app.interpret import to_raw
from app.llm import ModelReply
from app.schemas import Invoice, RawExtraction, Statement


class FakeExtractor:
    def __init__(self, answer: RawExtraction):
        self.answer = answer
        self.pages_seen: list[bytes] = []

    def extract(self, pages: list[bytes]) -> ModelReply:
        self.pages_seen = pages
        return ModelReply(raw=self.answer, model="FAKE (tests only)")


def answer_for(document: Invoice | Statement, unsure: list[str] | None = None, **changes: str | None) -> RawExtraction:
    """A canned answer: the document as text, with some values replaced to imitate a misreading."""
    return to_raw(document, unsure).model_copy(update=changes)
