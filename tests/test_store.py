"""Retention and the upgrade of an older database."""
import os
import sqlite3
import time
from datetime import date

import pytest

from app.pipeline import evaluate
from app.store import Store
from tests.fake_llm import answer_for
from tests.samples import invoice


@pytest.fixture
def result():
    return evaluate(answer_for(invoice()), "fake", date(2026, 12, 1))


def add(store, result, monkeypatch, created="2020-01-01T00:00:00+00:00"):
    with monkeypatch.context() as patch:
        patch.setattr("app.store.now", lambda: created)
        return store.add("visitor", "a.png", "image/png", [b"page"], result)


def test_expired_documents_are_hidden_and_then_deleted(tmp_path, result, monkeypatch):
    store = Store(tmp_path, retention_hours=24)
    old = add(store, result, monkeypatch)
    new = store.add("visitor", "b.png", "image/png", [b"page"], result)
    # Hidden at once, even before the clean-up has run.
    assert store.get(old, "visitor") is None
    assert [d["id"] for d in store.list_documents("visitor")] == [new]

    assert store.delete_expired() == 1
    assert store.pages(old) == [] and len(store.pages(new)) == 1
    assert store.get(new, "visitor")


def test_deleting_removes_the_audit_trail_and_leaves_no_bytes_behind(tmp_path, result):
    store = Store(tmp_path)
    document_id = store.add("visitor", "a.png", "image/png", [b"page"], result)
    changes = [("seller_name", "Findable Seller", "x")]
    result.needs_review = True
    with sqlite3.connect(store.db_path) as db:
        db.execute("UPDATE documents SET status = 'needs_review'")
    assert store.finish_review(document_id, "approved", "Preet", result, changes)
    assert b"Findable Seller" in store.db_path.read_bytes()
    store.delete(document_id)
    assert store.audit(document_id) == []
    assert not (store.uploads / document_id).exists()
    assert b"Findable Seller" not in store.db_path.read_bytes()


def test_a_folder_without_a_row_is_cleaned_up(tmp_path):
    store = Store(tmp_path, retention_hours=1)
    for name, age_hours in (("old", 2), ("fresh", 0)):
        folder = store.uploads / name
        folder.mkdir()
        os.utime(folder, (time.time() - age_hours * 3600,) * 2)
    store.delete_expired()
    assert [f.name for f in store.uploads.iterdir()] == ["fresh"]


def test_an_older_database_is_upgraded_and_its_rows_are_kept(tmp_path):
    with sqlite3.connect(tmp_path / "findoc.db") as db:
        db.execute("CREATE TABLE documents (id TEXT PRIMARY KEY, filename TEXT NOT NULL, media_type TEXT NOT NULL, "
                   "doc_type TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO documents VALUES ('old', 'a', 'b', 'invoice', 'approved', '{}', '2020-01-01')")
    store = Store(tmp_path)
    assert Store(tmp_path).delete_expired() == 0  # opening it a second time works too
    assert store.list_documents("visitor") == []
    with sqlite3.connect(store.db_path) as db:
        assert db.execute("SELECT id, visitor_id FROM documents").fetchall() == [("old", None)]
