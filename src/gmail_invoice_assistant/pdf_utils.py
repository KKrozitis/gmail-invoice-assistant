from __future__ import annotations

import io
import logging

LOGGER = logging.getLogger(__name__)


def extract_text_from_pdf_bytes(data: bytes) -> str:
    """Extract text from a PDF attachment. Returns empty string on failure."""
    if not data:
        return ""

    try:
        from pypdf import PdfReader
    except Exception as exc:
        LOGGER.warning("pdf_reader_unavailable error=%s", exc)
        return ""

    try:
        reader = PdfReader(io.BytesIO(data))
        chunks: list[str] = []
        for page in reader.pages:
            page_text = page.extract_text() or ""
            if page_text.strip():
                chunks.append(page_text)
        return "\n".join(chunks).strip()
    except Exception as exc:
        LOGGER.warning("pdf_text_extraction_failed error=%s", exc)
        return ""
