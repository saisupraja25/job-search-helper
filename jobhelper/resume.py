"""Read an uploaded resume (PDF, Word or text) into plain text."""
from __future__ import annotations

import io

from docx import Document
from pypdf import PdfReader

MAX_BYTES = 10 * 1024 * 1024  # 10 MB is far more than any resume needs


class ResumeError(ValueError):
    pass


def extract_text(filename: str, data: bytes) -> str:
    """Plain text of the resume (used for keyword matching and for Word/text files)."""
    if len(data) > MAX_BYTES:
        raise ResumeError("That file is larger than 10 MB. Please upload a smaller resume file.")
    name = filename.lower()
    try:
        if name.endswith(".pdf"):
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        elif name.endswith(".docx"):
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables:  # many resume templates put content in tables
                for row in table.rows:
                    parts.append(" | ".join(cell.text for cell in row.cells))
            text = "\n".join(parts)
        elif name.endswith((".txt", ".md")):
            text = data.decode("utf-8", errors="replace")
        else:
            raise ResumeError("Please upload a PDF, Word (.docx) or text (.txt) file. Old .doc files are not supported.")
    except ResumeError:
        raise
    except Exception as e:
        raise ResumeError(f"Could not read that file ({e}). Try saving it again as PDF or .docx.") from e
    return text.strip()
