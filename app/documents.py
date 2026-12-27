"""Uploaded bytes -> a list of page images, or a clear refusal.

Everything becomes PNG pages, so PDFs, scans and phone photos all take the same path to the model.
The risky part, opening the file, happens in a separate process: see render_worker.py.
"""
import struct
import subprocess
import sys
from pathlib import Path
from threading import Lock

from app import render_worker
from app.config import MAX_FILE_BYTES, MAX_IMAGE_PIXELS, MAX_PAGES

RENDER_TIMEOUT_S = 30

_one_at_a_time = Lock()  # so memory use stays at one open document, however many people upload


class BadUpload(Exception):
    """The file can't be accepted. `status` is the HTTP code to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def detect_type(data: bytes) -> str:
    """Look at the first bytes, not the file name: a name can say anything."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise BadUpload(415, "Only PDF, PNG and JPG files are accepted")


def to_pages(data: bytes) -> list[bytes]:
    if len(data) > MAX_FILE_BYTES:
        raise BadUpload(413, f"File is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    # -I: ignore the current folder and PYTHON* variables. env={}: the worker sees no secrets.
    command = [sys.executable, "-I", str(Path(render_worker.__file__)),
               detect_type(data), str(MAX_PAGES), str(MAX_IMAGE_PIXELS)]
    with _one_at_a_time:
        try:
            done = subprocess.run(command, input=data, capture_output=True, env={},  # noqa: S603 - no user text in it
                                  timeout=RENDER_TIMEOUT_S)
        except subprocess.TimeoutExpired:  # run() has already killed the worker
            raise BadUpload(422, "This file takes too long to open") from None
    if done.returncode == render_worker.TOO_MANY_PAGES:
        raise BadUpload(413, f"This PDF has too many pages; the limit is {MAX_PAGES}")
    if done.returncode == render_worker.TOO_MANY_PIXELS:
        raise BadUpload(413, "This file contains an image with too many pixels")
    if done.returncode != 0:  # UNREADABLE, or the worker crashed
        raise BadUpload(422, "This file is damaged or password-protected")
    return _split(done.stdout)


def _split(output: bytes) -> list[bytes]:
    pages, position = [], 0
    while position < len(output):
        (length,) = struct.unpack_from(">I", output, position)
        pages.append(output[position + 4:position + 4 + length])
        position += 4 + length
    return pages
