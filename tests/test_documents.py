import io
import subprocess
import sys
import zlib

import pytest
from PIL import Image

from app import documents, render_worker
from app.documents import BadUpload, detect_type, to_pages
from tests.samples import image_bytes, pdf_bytes


def refused(data: bytes) -> int:
    with pytest.raises(BadUpload) as caught:
        to_pages(data)
    return caught.value.status


def test_all_formats_become_png_pages():
    for data in (image_bytes("PNG"), image_bytes("JPEG"), pdf_bytes(1)):
        pages = to_pages(data)
        assert len(pages) == 1 and detect_type(pages[0]) == "image/png"
    assert len(to_pages(pdf_bytes(3))) == 3


def test_type_comes_from_the_content():
    assert refused(b"<html>hello</html>") == 415
    assert refused(b"") == 415


def test_limits(monkeypatch):
    assert refused(pdf_bytes(documents.MAX_PAGES + 1)) == 413
    monkeypatch.setattr(documents, "MAX_IMAGE_PIXELS", 100)
    assert refused(image_bytes()) == 413
    monkeypatch.setattr(documents, "MAX_FILE_BYTES", 10)
    assert refused(image_bytes()) == 413


def test_damaged_files():
    assert refused(b"%PDF-1.7 nonsense") == 422
    assert refused(image_bytes("PNG")[:40]) == 422
    assert refused(image_bytes("JPEG", (400, 400))[:200]) == 422


def test_large_images_are_shrunk():
    page = Image.open(io.BytesIO(to_pages(image_bytes(size=(4000, 1000)))[0]))
    assert page.size == (2000, 500)


def pdf_with_a_huge_image(side: int) -> bytes:
    """A few KB of PDF that claims a picture of side x side pixels. Written by hand: no tool would make it."""
    pixels = zlib.compress(b"\0" * 1000)
    page = b"q 500 0 0 500 0 0 cm /I Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 500] /Contents 4 0 R /Resources << /XObject << /I 5 0 R >> >> >>",
        b"<< /Length %d >> stream\n%s\nendstream" % (len(page), page),
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 8 "
        b"/Filter /FlateDecode /Length %d >> stream\n%s\nendstream" % (side, side, len(pixels), pixels),
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj %s endobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + (
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % len(out))


def test_a_small_pdf_with_a_huge_image_is_refused():
    assert len(to_pages(pdf_with_a_huge_image(100))) == 1
    with pytest.raises(BadUpload, match="too many pixels"):
        to_pages(pdf_with_a_huge_image(30_000))


def test_a_png_that_claims_a_huge_size_is_refused():
    real = image_bytes()
    header = b"IHDR" + (30_000).to_bytes(4, "big") * 2 + real[24:29]
    fake = real[:12] + header + zlib.crc32(header).to_bytes(4, "big") + real[33:]
    with pytest.raises(BadUpload, match="too many pixels"):
        to_pages(fake)


def test_a_worker_that_hangs_or_crashes_does_not_take_the_server_down(monkeypatch, tmp_path):
    worker = tmp_path / "worker.py"
    monkeypatch.setattr(documents.render_worker, "__file__", str(worker))
    worker.write_text("import os; os.abort()")
    assert refused(image_bytes()) == 422
    worker.write_text("import time; time.sleep(60)")
    monkeypatch.setattr(documents, "RENDER_TIMEOUT_S", 0.5)
    with pytest.raises(BadUpload, match="too long"):
        to_pages(image_bytes())


def test_the_worker_gets_no_environment(monkeypatch):
    seen = {}

    def fake_run(command, **options):
        seen.update(options)
        return subprocess.CompletedProcess(command, 0, stdout=b"")

    monkeypatch.setattr(documents.subprocess, "run", fake_run)
    to_pages(image_bytes())
    assert seen["env"] == {} and seen["timeout"] == documents.RENDER_TIMEOUT_S


@pytest.mark.skipif(sys.platform != "linux", reason="macOS does not enforce the memory limit")
def test_the_worker_can_not_use_unlimited_memory(monkeypatch):
    monkeypatch.setattr(documents, "MAX_IMAGE_PIXELS", 10**9)  # let the image past the size check
    big = io.BytesIO()
    # 144 megapixels: under Pillow's own decompression-bomb guard (~179 MP), which would refuse it
    # with 413 before the memory limit is reached, but 432 MB once converted to RGB, over the
    # worker's 400 MB cap. So only the memory limit can stop it.
    side = 12_000
    assert side * side < 2 * Image.MAX_IMAGE_PIXELS
    assert side * side * 3 > render_worker.MAX_MEMORY
    Image.new("L", (side, side)).save(big, format="PNG")
    assert refused(big.getvalue()) == 422


def test_photo_metadata_is_dropped_and_rotation_is_kept():
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate me by 90 degrees"
    exif[0x010E] = "taken at home"
    photo = io.BytesIO()
    Image.new("RGB", (60, 40)).save(photo, format="JPEG", exif=exif)
    page = to_pages(photo.getvalue())[0]
    assert Image.open(io.BytesIO(page)).size == (40, 60)
    assert not Image.open(io.BytesIO(page)).getexif() and b"taken at home" not in page
