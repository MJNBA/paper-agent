"""Build tiny real PDFs for parse/extract/gate tests (PyMuPDF)."""

from pathlib import Path

import pymupdf


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=595, height=842)
        y = 72
        for line in lines:
            if line.strip():
                page.insert_text((72, y), line, fontsize=11, fontname="helv")
            y += 16
    doc.save(str(path))
    doc.close()
    return path