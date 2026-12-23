"""Gate contract: mechanical evidence validation; fabricated quotes never enter the store."""

from pdf_helpers import make_pdf

from paper_agent import __version__
from paper_agent.config import load_limits
from paper_agent.tools.gate import apply_gate
from paper_agent.tools.parse import parse_pdf
from paper_agent.tools.schemas import ClaimCandidate

PAGE_TEXT = (
    "We propose a graph-based retrieval framework. "
    "It improves citation precision on scientific questions."
)


def make_parsed(tmp_path):
    return parse_pdf(make_pdf(tmp_path / "p.pdf", [["1 Introduction", PAGE_TEXT]]))


def cand(**kw):
    base = dict(
        paper_id="arxiv:2502.01113",
        claim_type="contribution",
        text="We propose a graph-based framework.",
        quote="We propose a graph-based retrieval framework.",
        page=1,
        section="1",
        provenance="rule",
        url="https://arxiv.org/abs/2502.01113",
    )
    base.update(kw)
    return ClaimCandidate(**base)


def test_valid_rule_claim_high(tmp_path):
    out = apply_gate([cand()], make_parsed(tmp_path), limits=load_limits(env={}))
    assert len(out.accepted) == 1
    assert out.rejected == []
    c = out.accepted[0]
    assert c.confidence == "high"
    assert c.extracted_by.startswith("reader-rules@")
    assert c.evidence.page == 1
    assert c.evidence.section == "1"
    assert c.claim_id.startswith("c-")


def test_fabricated_quote_rejected(tmp_path):
    out = apply_gate(
        [cand(quote="This sentence never appears in the paper at all.")],
        make_parsed(tmp_path),
        limits=load_limits(env={}),
    )
    assert out.accepted == []
    assert out.rejected[0].reason == "quote_not_in_pdf"


def test_wrong_page_corrected(tmp_path):
    parsed = parse_pdf(
        make_pdf(
            tmp_path / "p.pdf",
            [["1 Introduction", "Intro text."], ["4 Experiments", PAGE_TEXT]],
        )
    )
    out = apply_gate([cand(page=1, section="1")], parsed, limits=load_limits(env={}))
    assert len(out.accepted) == 1
    assert out.accepted[0].evidence.page == 2
    assert out.accepted[0].evidence.section == "4"
    assert any(c["field"] == "page" for c in out.corrections)


def test_llm_confidence_medium_with_model(tmp_path):
    out = apply_gate(
        [cand(provenance="llm", model="deepseek-flash")],
        make_parsed(tmp_path),
        limits=load_limits(env={}),
    )
    assert out.accepted[0].confidence == "medium"
    assert out.accepted[0].extracted_by == f"reader-llm:deepseek-flash@v{__version__}"


def test_short_quote_rejected(tmp_path):
    out = apply_gate([cand(quote="We propose")], make_parsed(tmp_path), limits=load_limits(env={}))
    assert out.accepted == []
    assert out.rejected[0].reason == "quote_too_short"


def test_long_quote_llm_rejected_rule_truncated(tmp_path):
    long_sentence = "We propose a framework " + "with many components " * 20 + "for review."
    parsed = parse_pdf(make_pdf(tmp_path / "p.pdf", [["1 Introduction", long_sentence]]))
    limits = load_limits(env={})
    out_llm = apply_gate(
        [cand(quote=long_sentence, provenance="llm", model="m")], parsed, limits=limits
    )
    assert out_llm.accepted == []
    assert out_llm.rejected[0].reason == "quote_too_long"
    out_rule = apply_gate([cand(quote=long_sentence)], parsed, limits=limits)
    assert len(out_rule.accepted) == 1
    assert len(out_rule.accepted[0].evidence.quote) <= limits.quote_max_chars


def test_dedup_merge_keeps_high_confidence(tmp_path):
    c1 = cand()
    c2 = cand(provenance="llm", model="deepseek-flash", text="We propose a graph based framework.")
    out = apply_gate([c1, c2], make_parsed(tmp_path), limits=load_limits(env={}))
    assert len(out.accepted) == 1
    assert out.accepted[0].confidence == "high"
    assert out.accepted[0].extracted_by_extra is not None