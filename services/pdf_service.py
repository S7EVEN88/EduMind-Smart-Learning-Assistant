"""Text extraction helpers for uploaded PDF study material."""

from __future__ import annotations

import pymupdf

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_EXTRACTED_CHARS = 24_000


def extract_pdf_text(pdf_bytes: bytes) -> str:
    if not pdf_bytes:
        raise ValueError("File PDF kosong.")
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise ValueError("Ukuran PDF melebihi batas 10 MB.")
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("File tidak dapat dibaca sebagai PDF yang valid.") from exc
    with document:
        if document.page_count > MAX_PDF_PAGES:
            raise ValueError("PDF memiliki lebih dari 100 halaman.")
        text = "\n\n".join(page.get_text("text") for page in document)
    text = text.strip()
    if not text:
        raise ValueError("Tidak ada teks yang dapat diekstrak. PDF mungkin berupa hasil scan; OCR tidak tersedia.")
    return text[:MAX_EXTRACTED_CHARS]
