"""Upload a file into the document store (Sidebar v3, chunk 3).

Text files (.txt .md .csv .json .log) and PDFs, max 10 MB. The file's
TEXT is stored as a managed document; the original bytes are not kept.
The filename is only ever a title: it never becomes a path.

PDF text comes from pypdf (pure Python, no network). A PDF is untrusted
input, so: the '%PDF-' magic is checked first, encrypted files are
refused, pages and extracted characters are capped, and any parser error
becomes a plain "cannot read this PDF" instead of a crash.
"""

import base64
import binascii
import io
import re

from .config import Settings
from .database import Database
from .documents import create_document

MAX_BYTES = 10 * 1024 * 1024
# base64 is 4/3 the size; refuse bigger JSON before decoding anything.
MAX_B64_CHARS = (MAX_BYTES * 4) // 3 + 8
TEXT_TYPES = (".txt", ".md", ".csv", ".json", ".log")
PDF_TYPE = ".pdf"
MAX_PDF_PAGES = 300
MAX_TEXT_CHARS = 2_000_000
_TITLE_MAX = 200
TYPES_LABEL = ".txt, .md, .csv, .json, .log or .pdf"


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _title_and_ext(filename: str) -> tuple[str, str]:
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    dot = name.rfind(".")
    ext = name[dot:].lower() if dot > 0 else ""
    stem = name[:dot] if dot > 0 else name
    stem = stem.replace("..", "").strip(" .")
    return stem[:_TITLE_MAX], ext


def _pdf_text(data: bytes) -> tuple[str | None, str]:
    if data.lstrip()[:5] != b"%PDF-":
        return None, "this is not a PDF file"
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            return None, "this PDF is password protected — not read"
        parts: list[str] = []
        total = 0
        for i, page in enumerate(reader.pages):
            if i >= MAX_PDF_PAGES:
                break
            t = page.extract_text() or ""
            parts.append(t)
            total += len(t)
            if total > MAX_TEXT_CHARS:
                break
    except Exception:  # noqa: BLE001 — a bad PDF is data, never a crash
        return None, "cannot read this PDF"
    text = "\n\n".join(parts).strip()[:MAX_TEXT_CHARS]
    if not text:
        return None, "no text found in this PDF (a scan?)"
    return text, ""


def upload_document(db: Database, settings: Settings, filename: str,
                    content_base64: str) -> dict:
    title, ext = _title_and_ext(filename)
    if ext != PDF_TYPE and ext not in TEXT_TYPES:
        return _err(f"file type not allowed — use {TYPES_LABEL}")
    if not title:
        return _err("the file needs a name")
    if not isinstance(content_base64, str) or len(content_base64) > MAX_B64_CHARS:
        return _err("file is too big — the limit is 10 MB")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError):
        return _err("the file data is not valid")
    if not data:
        return _err("the file is empty")
    if len(data) > MAX_BYTES:
        return _err("file is too big — the limit is 10 MB")
    if ext == PDF_TYPE:
        text, why = _pdf_text(data)
        if text is None:
            return _err(why)
    else:
        if b"\x00" in data:
            return _err("this does not look like a text file")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return _err("this text file is not UTF-8")
    return create_document(db, settings, title, text)
