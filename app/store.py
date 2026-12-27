"""SQLite storage: documents, their audit trail, and a daily count of model calls. Plain SQL, standard
library only. Page images are files, in one folder per document."""
import shutil
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.schemas import Result

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id          TEXT PRIMARY KEY,
  filename    TEXT NOT NULL,
  media_type  TEXT NOT NULL,
  doc_type    TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('needs_review', 'auto_approved', 'approved', 'rejected')),
  result_json TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  visitor_id  TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id TEXT NOT NULL REFERENCES documents(id),
  action      TEXT NOT NULL CHECK (action IN ('corrected', 'approved', 'rejected')),
  field       TEXT,
  old_value   TEXT,
  new_value   TEXT,
  reviewer    TEXT NOT NULL,
  at          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_calls (
  day  TEXT PRIMARY KEY,
  used INTEGER NOT NULL
);
"""

Change = tuple[str, str, str]  # field, old value, new value


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, data_dir: Path, retention_hours: int = 24):
        self.retention = timedelta(hours=retention_hours)
        self.uploads = data_dir / "uploads"
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.db_path = data_dir / "findoc.db"
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)
            # Databases made before visitors existed lack this column. Their old rows get NULL: nobody
            # can open them through the website, and the automatic deletion leaves them alone.
            if "visitor_id" not in [column["name"] for column in db.execute("PRAGMA table_info(documents)")]:
                db.execute("ALTER TABLE documents ADD COLUMN visitor_id TEXT")

    def _connect(self) -> sqlite3.Connection:
        """A new connection per call: cheap in SQLite, and safe with FastAPI's threads."""
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row  # rows behave like dicts
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")  # overwrite deleted rows; by default the bytes stay in the file
        return db

    def oldest_allowed(self) -> str:
        """Anything created before this is expired. Our timestamps are all UTC, so they compare as text."""
        return (datetime.now(timezone.utc) - self.retention).isoformat(timespec="seconds")

    def pages(self, document_id: str) -> list[Path]:
        return sorted((self.uploads / document_id).glob("*.png"))  # at most 5, so 1.png ... 5.png sort correctly

    def add(self, visitor_id: str, filename: str, media_type: str, pages: list[bytes], result: Result) -> str:
        document_id = uuid.uuid4().hex
        status = "needs_review" if result.needs_review else "auto_approved"
        folder = self.uploads / document_id  # our id as the name, never the user's file name
        folder.mkdir()
        for number, page in enumerate(pages, start=1):
            (folder / f"{number}.png").write_bytes(page)
        with closing(self._connect()) as db, db:  # `with db` commits, or rolls back on an exception
            db.execute(
                "INSERT INTO documents (id, filename, media_type, doc_type, status, result_json, created_at, visitor_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (document_id, filename, media_type, result.document.doc_type, status, result.model_dump_json(), now(),
                 visitor_id),
            )
        return document_id

    def get(self, document_id: str, visitor_id: str) -> dict | None:
        """None if it doesn't exist, has expired, or belongs to someone else: a caller can't tell which."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM documents WHERE id = ? AND visitor_id = ? AND created_at >= ?",
                             (document_id, visitor_id, self.oldest_allowed())).fetchone()
        return dict(row) if row else None

    def list_documents(self, visitor_id: str) -> list[dict]:
        """Newest first, with documents that need a human on top."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, filename, doc_type, status, created_at FROM documents "
                "WHERE visitor_id = ? AND created_at >= ? "
                "ORDER BY status = 'needs_review' DESC, created_at DESC LIMIT 200",
                (visitor_id, self.oldest_allowed()),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete(self, document_id: str) -> None:
        """The document, its audit trail and its page images."""
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM audit WHERE document_id = ?", (document_id,))
            db.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        shutil.rmtree(self.uploads / document_id, ignore_errors=True)

    def delete_expired(self) -> int:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT id FROM documents WHERE visitor_id IS NOT NULL AND created_at < ?",
                              (self.oldest_allowed(),)).fetchall()
        for row in rows:
            self.delete(row["id"])
        # A crash between writing the images and the row leaves a folder no row points to.
        for folder in self.uploads.iterdir():
            if folder.is_dir() and folder.stat().st_mtime < time.time() - self.retention.total_seconds():
                shutil.rmtree(folder, ignore_errors=True)
        return len(rows)

    def spend_model_call(self, daily_limit: int) -> bool:
        """Counts one call to the model, or returns False if today's calls (UTC) are used up. One SQL
        statement does the check and the count, so two requests can't both take the last call."""
        if daily_limit <= 0:
            return False
        with closing(self._connect()) as db, db:
            counted = db.execute(
                "INSERT INTO model_calls VALUES (?, 1) "
                "ON CONFLICT (day) DO UPDATE SET used = used + 1 WHERE used < ?",
                (now()[:10], daily_limit),
            )
        return counted.rowcount == 1

    def check(self) -> None:
        """Raises if the database can't be read."""
        with closing(self._connect()) as db:
            db.execute("SELECT 1 FROM documents LIMIT 1").fetchone()

    def audit(self, document_id: str) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM audit WHERE document_id = ? ORDER BY id", (document_id,)).fetchall()
        return [dict(row) for row in rows]

    def finish_review(self, document_id: str, status: str, reviewer: str, result: Result, changes: list[Change]) -> bool:
        """Saves the decision and its audit rows in one transaction: both happen, or neither.
        Returns False if someone else already reviewed it."""
        with closing(self._connect()) as db, db:
            updated = db.execute(
                "UPDATE documents SET status = ?, result_json = ? WHERE id = ? AND status = 'needs_review'",
                (status, result.model_dump_json(), document_id),
            )
            if updated.rowcount == 0:
                return False
            rows = [(document_id, "corrected", *change, reviewer, now()) for change in changes]
            rows.append((document_id, status, None, None, None, reviewer, now()))
            db.executemany(
                "INSERT INTO audit (document_id, action, field, old_value, new_value, reviewer, at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return True
