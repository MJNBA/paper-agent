"""Synthesizer contract: §6.3 structure, evidence-only conclusions, demotion to limitations."""

from paper_agent.tools.schemas import Claim, ClaimEvidence, Paper
from paper_agent.tools.synthesize import synthesize_review

PAPERS = [
    Paper(paper_id="arxiv:2502.01113", title="GFM-RAG", year=2025,
          abs_url="https://arxiv.org/abs/2502.01113"),
]


def claim(cid, ctype, text):
    return Claim(
        claim_id=cid, paper_id="arxiv:2502.01113", claim_type=ctype, text=text,
        evidence=ClaimEvidence(url="https://arxiv.org/abs/2502.01113", page=2, section="4", quote=text[:50]),
        confidence="high", extracted_by="reader-rules@v0.2.0",
    )


CLAIMS = [
    claim("c-aaa", "contribution", "We propose a graph foundation model for RAG."),
    claim("c-bbb", "method", "We use a query-dependent GNN retriever."),
    claim("c-ccc", "limitation", "A limitation is English-only evaluation."),
]

SECTIONS = ["结论先行", "代表论文", "方法谱系", "实验设置对比", "局限与开放问题", "延伸阅读"]


def test_review_structure_and_evidence_locators():
    res = synthesize_review("graph rag", PAPERS, CLAIMS)
    for s in SECTIONS:
        assert f"## {s}" in res.review_md
    assert set(res.conclusion_ids) == {"c-aaa", "c-bbb", "c-ccc"}
    for cid in res.conclusion_ids:
        assert cid in res.review_md
    assert "p.2" in res.review_md  # page locator present
    assert "GFM-RAG" in res.review_md


def test_conclusions_only_from_evidence():
    res = synthesize_review("graph rag", PAPERS, CLAIMS)
    # every conclusion bullet maps to an input claim id; no invented ids
    import re
    ids_in_review = set(re.findall(r"c-[a-z0-9]+", res.review_md))
    assert ids_in_review <= {"c-aaa", "c-bbb", "c-ccc"}


def test_demoted_claims_go_to_limitations_not_conclusions():
    res = synthesize_review("graph rag", PAPERS, CLAIMS, demoted=[CLAIMS[0]])
    assert "c-aaa" not in res.conclusion_ids
    assert "证据不足" in res.review_md
    lim = res.review_md.split("## 局限与开放问题")[1].split("## 延伸阅读")[0]
    assert "c-aaa" in lim


def test_bib_entries():
    res = synthesize_review("graph rag", PAPERS, CLAIMS)
    assert "@" in res.bib_text
    assert "GFM-RAG" in res.bib_text
    assert "2025" in res.bib_text
    assert "https://arxiv.org/abs/2502.01113" in res.bib_text


def test_empty_evidence_honest_review():
    res = synthesize_review("graph rag", PAPERS, [])
    assert res.conclusion_ids == []
    assert "证据不足" in res.review_md or "无" in res.review_md