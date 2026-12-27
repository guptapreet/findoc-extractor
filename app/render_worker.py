"""Turns one untrusted file into PNG pages. Runs as its own short-lived process, started by documents.py.

Why a process: opening a hostile PDF can take forever, eat all the memory or crash the C library
that reads it. Here that only ends this process, not the server. It gets no environment variables,
so it never sees the API key.

In:  the file on stdin; its type and the limits as arguments.
Out: exit code 0 and, for each page, 4 bytes of length followed by the PNG. Or one of the exit codes below.
"""
import io
import struct
import sys
from collections.abc import Iterator

import pypdfium2
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE

MAX_SIDE = 2000  # pixels: small print stays readable without sending huge images
MAX_MEMORY = 400 * 1024 * 1024

TOO_MANY_PAGES, TOO_MANY_PIXELS, UNREADABLE = 10, 11, 12  # exit codes


def pdf_pages(data: bytes, max_pages: int, max_pixels: int) -> Iterator[Image.Image]:
    pdf = pypdfium2.PdfDocument(data)
    if len(pdf) > max_pages:
        sys.exit(TOO_MANY_PAGES)
    for page in pdf:
        # A tiny PDF can hold a gigantic picture. This reads its declared size without unpacking it.
        for picture in page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE]):
            width, height = picture.get_px_size()
            if width * height > max_pixels:
                sys.exit(TOO_MANY_PIXELS)
        # Scale so the longest side is MAX_SIDE, whatever page size the PDF claims.
        yield page.render(scale=MAX_SIDE / max(page.get_size())).to_pil()


def picture_page(data: bytes, max_pixels: int) -> Image.Image:
    image = Image.open(io.BytesIO(data), formats=["PNG", "JPEG"])  # reads only the header
    if image.width * image.height > max_pixels:
        sys.exit(TOO_MANY_PIXELS)
    ImageOps.exif_transpose(image, in_place=True)  # phone photos store "rotate me" as a note in the file
    return image


def to_png(image: Image.Image) -> bytes:
    """A fresh PNG holds only pixels: scripts in a PDF or GPS data in a photo don't survive this."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE))  # only ever shrinks
    clean = Image.new("RGB", image.size)
    clean.paste(image)
    out = io.BytesIO()
    clean.save(out, format="PNG")
    return out.getvalue()


def main(media_type: str, max_pages: int, max_pixels: int) -> None:
    if sys.platform == "linux":  # macOS doesn't enforce this limit
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    data = sys.stdin.buffer.read()
    try:
        if media_type == "application/pdf":
            images = pdf_pages(data, max_pages, max_pixels)
        else:
            images = iter([picture_page(data, max_pixels)])
        for image in images:  # one page in memory at a time
            png = to_png(image)
            sys.stdout.buffer.write(struct.pack(">I", len(png)) + png)
    except Image.DecompressionBombError:  # Pillow's own limit, for sizes far beyond ours
        sys.exit(TOO_MANY_PIXELS)
    except (pypdfium2.PdfiumError, UnidentifiedImageError, OSError, SyntaxError, ValueError, ZeroDivisionError, MemoryError):
        sys.exit(UNREADABLE)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
