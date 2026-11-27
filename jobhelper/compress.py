"""Shrink a resume file without losing anything, before saving it to the database.

Two lossless steps, each kept only if it actually saves space:
  1. PDF: recompress page content and remove duplicate or unused objects (pypdf). The result is kept only if
     its text reads back identical. Word (.docx): rewrite its zip at maximum compression.
  2. Storage: zlib-compress the bytes (undone automatically when you download the file).

Images are not re-encoded, so the file looks exactly the same.
"""
from __future__ import annotations

import io
import logging
import zipfile
import zlib

from pypdf import PdfReader, PdfWriter

log = logging.getLogger(__name__)


def _pdf_text(data: bytes) -> str:
    return "".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)


def _optimize_pdf(data: bytes) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    for page in writer.pages:
        page.compress_content_streams(level=9)
    writer.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)
    buf = io.BytesIO()
    writer.write(buf)
    out = buf.getvalue()
    return out if len(out) < len(data) and _pdf_text(out) == _pdf_text(data) else data


def _optimize_docx(data: bytes) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    out = buf.getvalue()
    zipfile.ZipFile(io.BytesIO(out)).testzip()  # raises if the new file is broken
    return out if len(out) < len(data) else data


def shrink(filename: str, data: bytes) -> dict:
    """Returns {file_size, stored, encoding, original_size, stored_size}. `stored` is what goes in the database."""
    name = filename.lower()
    file_bytes = data
    try:
        if name.endswith(".pdf"):
            file_bytes = _optimize_pdf(data)
        elif name.endswith(".docx"):
            file_bytes = _optimize_docx(data)
    except Exception as e:  # an unusual file: keep it as it is
        log.warning("Could not optimize %s: %s", filename, e)
        file_bytes = data
    packed = zlib.compress(file_bytes, 9)
    use_zlib = len(packed) < len(file_bytes) * 0.98
    stored = packed if use_zlib else file_bytes
    return {"stored": stored, "encoding": "zlib" if use_zlib else "none", "original_size": len(data),
            "file_size": len(file_bytes), "stored_size": len(stored)}


def restore(stored: bytes, encoding: str) -> bytes:
    return zlib.decompress(stored) if encoding == "zlib" else stored
