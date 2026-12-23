"""parse_pdf: PyMuPDF page text + heuristic section structure (manual §7.5).

Preserves 1-based page numbers and section ids. Honest failures: corrupt or
text-less (scanned) PDFs return parse_error, never fabricated content.
Section mapping is page-level: a page maps to the latest heading seen up to
and including that page (documented approximation).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pymupdf
from pydantic import BaseModel, Field

from .schemas import ToolError

_NUM_HEADING = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s+([A-Za-z][^\n]{2,80})\s*$")
_KNOWN_HEADINGS = {
    "abstract",
    "introduction",
    "related work",
    "background",
    "method",
    "methods",
    "methodology",
    "approach",
    "experiment",
    "experiments",
    "evaluation",
    "results",
    "discussion",
    "conclusion",
    "conclusions",
    "limitations",
    "future work",
    "references",
    "appendix",
    "acknowledgments",
    "acknowledgements",
}


class ParsedPage(BaseModel):
    page: int
    text: str


class Section(BaseModel):
    section_id: str
    title: str
    page_start: int
    page_end: int


class ParseResult(BaseModel):
    path: str
    sha256: str = ""
    n_pages: int = 0
    pages: list[ParsedPage] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    page_sections: dict[int, str] = Field(default_factory=dict)
    error: ToolError | None = None


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")


def _column_aware_text(page) -> str:
    """Read two-column pages left-column-then-right-column instead of letting
    ``sort=True`` interleave columns into garbled cross-column fragments (M3/M4
    real finding). Full-width blocks (title/abstract) come first; single-column
    pages fall back to sorted text."""
    width = page.rect.width
    blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
    if not blocks:
        return page.get_text("text", sort=True)
    mid = width / 2
    full, left, right = [], [], []
    for x0, y0, x1, y1, text, _no, _typ in blocks:
        if (x1 - x0) > width * 0.6:
            full.append((y0, text))
        elif (x0 + x1) / 2 < mid:
            left.append((y0, text))
        else:
            right.append((y0, text))
    if left and right:
        full.sort(key=lambda t: t[0])
        left.sort(key=lambda t: t[0])
        right.sort(key=lambda t: t[0])
        return "\n".join(t for _, t in full + left + right)
    return page.get_text("text", sort=True)


def parse_pdf(path: str | Path, sha256: str | None = None) -> ParseResult:
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as exc:
        return ParseResult(
            path=str(p),
            error=ToolError(type="parse_error", message=f"cannot read file: {exc}"),
        )
    digest = sha256 or hashlib.sha256(data).hexdigest()
    try:
        doc = pymupdf.open(str(p))
    except Exception as exc:
        return ParseResult(
            path=str(p),
            sha256=digest,
            error=ToolError(type="parse_error", message=f"cannot open PDF: {exc}"),
        )
    pages: list[ParsedPage] = []
    sections: list[Section] = []
    page_sections: dict[int, str] = {}
    current_id: str | None = None
    open_section: Section | None = None
    try:
        for i, page in enumerate(doc, 1):
            text = _column_aware_text(page)
            pages.append(ParsedPage(page=i, text=text))
            for line in text.splitlines():
                line_s = line.strip()
                if not line_s or len(line_s) > 90:
                    continue
                new_id: str | None = None
                new_title: str | None = None
                m = _NUM_HEADING.match(line_s)
                if m:
                    new_id, new_title = m.group(1), m.group(2).strip()
                elif line_s.lower() in _KNOWN_HEADINGS:
                    new_id, new_title = _slug(line_s), line_s
                if new_id:
                    if open_section is not None:
                        open_section.page_end = i
                    open_section = Section(
                        section_id=new_id, title=new_title or new_id, page_start=i, page_end=i
                    )
                    sections.append(open_section)
                    current_id = new_id
            page_sections[i] = current_id or "front"
    finally:
        doc.close()
    if open_section is not None:
        open_section.page_end = len(pages)
    if not pages or all(not pg.text.strip() for pg in pages):
        return ParseResult(
            path=str(p),
            sha256=digest,
            n_pages=len(pages),
            error=ToolError(
                type="parse_error",
                message="no extractable text layer (scanned PDF?); refusing to fabricate content",
            ),
        )
    return ParseResult(
        path=str(p),
        sha256=digest,
        n_pages=len(pages),
        pages=pages,
        sections=sections,
        page_sections=page_sections,
    )