"""write_review contract: every conclusion carries a paper link; failures are honest."""

from paper_agent.tools.schemas import Paper, ToolError
from paper_agent.tools.write_review import write_review


def make_paper(i=1, pid="2501.14050"):
    return Paper(
        paper_id=f"arxiv:{pid}",
        title=f"Paper {i} on Graph RAG",
        authors=["Alice Zhang"],
        year=2025,
        abstract="We propose a graph-based retrieval framework. It improves citation precision.",
        abs_url=f"https://arxiv.org/abs/{pid}",
        pdf_url=f"https://arxiv.org/pdf/{pid}",
        primary_category="cs.CL",
        version="v1",
    )


def test_every_conclusion_has_link():
    papers = [make_paper(1), make_paper(2, "2412.09999")]
    md = write_review("graph rag", papers)
    conclusion_lines = [line for line in md.splitlines() if "核心结论" in line]
    assert len(conclusion_lines) == 2
    for line in conclusion_lines:
        assert "](https://arxiv.org/abs/" in line


def test_structure_headings():
    md = write_review("graph rag", [make_paper()])
    for heading in ["## 结论先行", "## 代表论文", "## 局限与开放问题"]:
        assert heading in md
    assert "| Paper | Year | Core Idea | Evidence |" in md


def test_empty_with_error_is_honest():
    err = ToolError(type="empty_result", message="arXiv returned 0 entries")
    md = write_review("xyzzy nonexistent", [], err)
    assert "empty_result" in md
    assert "未找到" in md
    assert "编造" in md  # explicitly states no fabrication
    assert "核心结论" not in md


def test_abstract_level_limitation_declared():
    md = write_review("graph rag", [make_paper()])
    assert "摘要" in md  # declares abstract-level evidence limitation