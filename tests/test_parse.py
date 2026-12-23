"""parse_pdf contract: pages, sections, honest failures (manual §7.5)."""

import pymupdf
from pdf_helpers import make_pdf

from paper_agent.tools.gate import normalize_text
from paper_agent.tools.parse import parse_pdf


def test_pages_and_sections(tmp_path):
    path = make_pdf(
        tmp_path / "p.pdf",
        [
            ["1 Introduction", "We study evidence grounded review.", "Second line of intro."],
            ["4.2 Experimental Setup", "We evaluate on two benchmarks.", "More setup text."],
        ],
    )
    res = parse_pdf(path)
    assert res.error is None
    assert res.n_pages == 2
    assert res.pages[0].page == 1
    assert "We study evidence grounded review." in res.pages[0].text
    ids = [s.section_id for s in res.sections]
    assert "1" in ids
    assert "4.2" in ids
    assert res.page_sections[1] == "1"
    assert res.page_sections[2] == "4.2"
    assert res.sha256


def test_unnumbered_headings(tmp_path):
    path = make_pdf(
        tmp_path / "p.pdf",
        [["Abstract", "Summary text here."], ["References", "[1] Some reference."]],
    )
    res = parse_pdf(path)
    assert res.error is None
    ids = [s.section_id for s in res.sections]
    assert "abstract" in ids
    assert "references" in ids


def test_corrupt_file(tmp_path):
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"this is not a pdf")
    res = parse_pdf(p)
    assert res.error is not None
    assert res.error.type == "parse_error"


def test_no_text_layer(tmp_path):
    path = make_pdf(tmp_path / "blank.pdf", [["", ""]])
    res = parse_pdf(path)
    assert res.error is not None
    assert res.error.type == "parse_error"
    assert "text" in res.error.message.lower()


def test_two_column_not_interleaved(tmp_path):
    """M4: two-column pages must read left column fully then right column,
    not cross-column interleaved (M3 real finding: sort=True produced garbled
    cross-column fragments that the Reviewer had to demote)."""
    path = tmp_path / "twocol.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Left column sentence about", fontsize=11, fontname="helv")
    page.insert_text((72, 88), "graph retrieval methods.", fontsize=11, fontname="helv")
    page.insert_text((320, 72), "Right column sentence about", fontsize=11, fontname="helv")
    page.insert_text((320, 88), "experimental results here.", fontsize=11, fontname="helv")
    doc.save(str(path))
    doc.close()
    res = parse_pdf(path)
    assert res.error is None
    text = normalize_text(res.pages[0].text)
    assert "Left column sentence about graph retrieval methods." in text
    assert "Right column sentence about experimental results here." in text