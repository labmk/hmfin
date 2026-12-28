"""What a model is shown of a document (docs/architecture.md, "Reading and acceptance").

A PDF with a text layer goes to `text.extract` as its text: cheaper, exact digits, every page.
A PDF without one (a scan) and a picture go to `vision.extract` as page images. "A text layer"
means at least `MIN_CHARS` characters a page on average: a scanned PDF often carries a few stray
characters (a page number stamped by the scanner), and that is not text to read a table from.
"""
from __future__ import annotations

import io
import re
import threading

# What a document may be: HMC's ingest and the upload button. The last three are statement files
# (statements.py, hmfin#6), stored under the type their bytes are, whatever the sender declared.
ACCEPTS = ("application/pdf", "image/jpeg", "image/png", "application/xml", "text/plain", "text/csv")
MAX_BYTES = 50 * 1024 * 1024
MIN_CHARS = 80
MAX_TEXT = 60_000      # characters sent to text.extract, over as many calls as `parts` makes
# Characters of page text in one text.extract call. A bank statement's text is digits and German,
# about 1.3 characters a token, so 4,000 are some 3,100 tokens; with the instructions (~1,200) and
# the answer for two pages of bookings (~3,000) that fits the 8,192-token window HMC asks Ollama for. A ten-page statement sent
# whole was 15,000 tokens, Ollama kept its last 2,050, and the reading came back empty (2026-12-15).
PART_CHARS = 4_000
MAX_PAGES = 8          # pages rendered for vision.extract
SCALE = 150 / 72       # 150 dpi: digits stay readable, a page stays under a megabyte
# A phone's scan declares one point per camera pixel: a 632 KB receipt was a 2720 x 3627 pt page,
# so 150 dpi meant a 5667 x 7556 px bitmap, 358 MB at peak, and the 384 Mi pod was killed
# (2026-11-28). The render is fitted to this long side instead; an A4 page is the same as before.
MAX_SIDE = 1754        # px, an A4 page at 150 dpi
_PDFIUM = threading.Lock()   # pdfium is not thread-safe: the reading queue and a page's preview take turns


def mime_of(content_type: str | None, data: bytes) -> str:
    """The declared type, or what the bytes say when the client sent none. A statement file is
    always what its bytes say: browsers declare a CSV as text/plain or application/vnd.ms-excel."""
    from . import statements
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime in ("", "application/octet-stream"):
        mime = sniff(data) or mime
    if mime in statements.DECLARED:
        found = statements.detect(data)
        if found is None and mime in ("", "application/octet-stream", "text/plain") and plain_text(data):
            found = "text/plain"   # ordinary text (a payment schedule, invoice terms), read by text.extract
        mime = found or ("application/octet-stream" if mime in ACCEPTS else mime)
    return mime


def plain_text(data: bytes, limit: int | None = MAX_TEXT) -> str | None:
    """The bytes as human-readable UTF-8 text, or None: strict UTF-8, no control characters but
    line breaks and tabs, and something to read."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if not text.strip() or any(ord(c) < 32 and c not in "\t\n\r\f" or c == "\x7f" for c in text):
        return None
    return text[:limit]


class Unreadable(Exception):
    """The file is not the PDF or picture it claims to be."""


def _digits(text: str) -> int:
    return sum(c.isdigit() for c in text)


def _pdfium_pages(data: bytes) -> list[str]:
    """Each page's text as pdfium reads it; none when it cannot."""
    import pypdfium2 as pdfium
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError:
            return []
        try:
            return [pdf[i].get_textpage().get_text_bounded().replace("\r\n", "\n") for i in range(len(pdf))]
        except pdfium.PdfiumError:
            return []
        finally:
            pdf.close()


def _shattered(text: str) -> bool:
    """Most lines hold one or two characters: the reader broke the line after every glyph it placed.
    An Equatex statement came out so, six times the tokens and hardly readable for a model."""
    lines = [s for s in text.split("\n") if s.strip()]
    return len(lines) > 40 and sum(len(s.strip()) <= 2 for s in lines) > len(lines) / 2


def _drop_glyph_maps(page) -> None:
    """Forget a font's ToUnicode map when it is keyed by glyph number instead of character code.

    Deutsche Bank's statements (XEP) are made so: the page prints right, every reader extracts a
    cipher ("PNK August OMOM" for "31. August 2020"), and a model spends its whole answer solving
    it. Such a map names codes the font does not have and moves plain letters and digits; the
    font's own WinAnsiEncoding then says the text exactly."""
    resources = page["/Resources"] if "/Resources" in page else {}
    for ref in (resources["/Font"] if "/Font" in resources else {}).values():
        font = ref.get_object()
        if font.get("/Encoding") != "/WinAnsiEncoding" or "/ToUnicode" not in font:
            continue
        stream = font["/ToUnicode"]
        if not hasattr(stream, "get_data"):   # a predefined map's name
            continue
        cmap = stream.get_data().decode("latin-1")
        moved = {int(a, 16): int(b, 16)
                 for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S)
                 for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]{4})>", block)}
        absent = any(not font.get("/FirstChar", 0) <= c <= font.get("/LastChar", 255) for c in moved)
        if absent and any(c < 127 and chr(c).isalnum() and u != c for c, u in moved.items()):
            del font["/ToUnicode"]


def pdf_text(data: bytes, limit: int | None = MAX_TEXT) -> str | None:
    """The text layer, or None when the PDF has none worth reading. `limit` None is all of it."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(io.BytesIO(data))
        for p in reader.pages:
            _drop_glyph_maps(p)
        pages = [p.extract_text() or "" for p in reader.pages]
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise Unreadable(f"not a readable PDF: {e}") from e
    if not pages:
        raise Unreadable("the PDF has no pages")
    text = "\n\f\n".join(pages)
    other = "\n\f\n".join(_pdfium_pages(data))
    # pypdf misreads some embedded Type1 fonts, digits first, and sets some documents one glyph a line
    if _digits(other) > 2 * _digits(text) or (other.strip() and _shattered(text) and not _shattered(other)):
        text = other
    if len("".join(text.split())) < MIN_CHARS * len(pages):
        return None
    return text[:limit]


def slices(text: str, size: int) -> list[str]:
    """The text in pieces of at most `size` characters, cut after a line; joined they are the text."""
    out = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size) + 1 or size
        out.append(text[:cut])
        text = text[cut:]
    return [*out, text]


def parts(text: str, size: int = PART_CHARS) -> list[tuple[int, int, str]]:
    """The text in runs of whole pages, each at most `size` characters: (first page, last page,
    text), pages counted from 1. A page longer than `size` goes alone, cut to it."""
    out: list[tuple[int, int, str]] = []
    for n, page in enumerate(text.split("\n\f\n"), 1):
        page = page[:size]
        if out and len(out[-1][2]) + 3 + len(page) <= size:
            a, _, run = out[-1]
            out[-1] = (a, n, run + "\n\f\n" + page)
        else:
            out.append((n, n, page))
    return out


def scale(width: float, height: float) -> float:
    """150 dpi, or less when that would make the long side more than MAX_SIDE pixels."""
    return min(SCALE, MAX_SIDE / max(width, height, 1))


def pdf_pages(data: bytes) -> list[bytes]:
    """The first MAX_PAGES pages as PNG, the long side at most MAX_SIDE."""
    out = []
    for img in _rendered(data, range(MAX_PAGES)):
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        out.append(buf.getvalue())
    return out


def page_count(data: bytes) -> int:
    import pypdfium2 as pdfium
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            raise Unreadable(f"not a readable PDF: {e}") from e
        try:
            return len(pdf)
        finally:
            pdf.close()


def _rendered(data: bytes, pages: range):
    """Those of `pages` (from 0) the PDF has, as pictures, one at a time."""
    import pypdfium2 as pdfium
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            raise Unreadable(f"not a readable PDF: {e}") from e
        try:
            for i in range(pages.start, min(len(pdf), pages.stop)):
                page = pdf[i]
                yield page.render(scale=scale(*page.get_size())).to_pil()
        finally:
            pdf.close()


def first_page(data: bytes, mime: str, page: int = 0) -> bytes:
    """The first page of a PDF (or its `page`, from 0), or a picture upright, as a JPEG of at most MAX_SIDE."""
    from PIL import Image, ImageOps
    if mime == "application/pdf":
        img = next(iter(list(_rendered(data, range(page, page + 1)))), None)
        if img is None:
            raise Unreadable("the PDF has no pages")
    else:
        try:
            img = Image.open(io.BytesIO(data))
            img.draft("RGB", (MAX_SIDE, MAX_SIDE))   # a phone's photo is decoded near its shown size
            img = ImageOps.exif_transpose(img)
            img.thumbnail((MAX_SIDE, MAX_SIDE))
        except (OSError, ValueError, Image.DecompressionBombError) as e:
            raise Unreadable(f"not a readable picture: {e}") from e
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return buf.getvalue()


def sniff(data: bytes) -> str | None:
    """The type the bytes are, for a part sent as application/octet-stream (spec.md §11)."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None
