"""Build tiny real PDFs for parse/extract/gate tests (PyMuPDF).

Long lines are wrapped at word boundaries so the FULL text really exists
inside the page (insert_text would silently clip at the page edge, which
would make gate substring checks test the fixture bug instead of the gate).
"""

from pathlib import Path

import pymupdf

_WIDTH = 595
_MARGIN = 72
_FONTSIZE = 11
_MAX_TEXT_WIDTH = _WIDTH - 2 * _MARGIN


def _wrap(line: str) -> list[str]:
    if pymupdf.get_text_length(line, fontname="helv", fontsize=_FONTSIZE) <= _MAX_TEXT_WIDTH:
        return [line]
    chunks: list[str] = []
    current = ""
    for word in line.split():
        trial = f"{current} {word}".strip()
        if pymupdf.get_text_length(trial, fontname="helv", fontsize=_FONTSIZE) <= _MAX_TEXT_WIDTH:
            current = trial
        else:
            if current:
                chunks.append(current)
            current = word
    if current:
        chunks.append(current)
    return chunks


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=_WIDTH, height=842)
        y = _MARGIN
        for line in lines:
            if line.strip():
                for chunk in _wrap(line):
                    page.insert_text((_MARGIN, y), chunk, fontsize=_FONTSIZE, fontname="helv")
                    y += 16
            else:
                y += 16
    doc.save(str(path))
    doc.close()
    return path