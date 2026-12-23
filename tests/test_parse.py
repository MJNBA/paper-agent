"""parse_pdf contract: pages, sections, honest failures (manual §7.5)."""

from pdf_helpers import make_pdf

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