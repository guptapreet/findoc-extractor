"""TESTS ONLY. The real app with the fake extractor, for clicking through the pages without a key.
Whatever you upload, it answers with invoice_05's label and a misread total. Data goes to a temp folder.

    .venv/bin/uvicorn tests.fake_server:create_fake_app --factory --port 3010
"""
import json
import tempfile
from pathlib import Path

from fastapi import FastAPI

from app.main import create_app
from app.schemas import Invoice
from evals.generate import DATASET
from tests.fake_llm import FakeExtractor, answer_for


def create_fake_app() -> FastAPI:
    labels = json.loads((DATASET / "labels.json").read_text())
    document = Invoice.model_validate(next(d["document"] for d in labels if d["file"].startswith("invoice_05")))
    return create_app(FakeExtractor(answer_for(document, total="99.00")), Path(tempfile.mkdtemp(prefix="findoc-fake-")))
