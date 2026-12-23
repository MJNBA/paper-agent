"""Hybrid extraction contract: rules baseline, LLM gap-filling, graceful degradation."""

import json
import re
from types import SimpleNamespace

from pdf_helpers import make_pdf

from paper_agent.config import load_limits, load_llm_config
from paper_agent.tools.extract import LLMExtractor, extract_claims, extract_rules
from paper_agent.tools.parse import parse_pdf

SAMPLE_PAGES = [
    [
        "1 Introduction",
        "We propose a graph-based retrieval framework for scientific review.",
        "Retrieval augmented generation suffers from hallucination.",
    ],
    [
        "4 Experiments",
        "We evaluate on two benchmark datasets.",
        "Our method achieves 92.5% accuracy and outperforms baselines.",
    ],
    [
        "5 Conclusion",
        "A limitation is that we only test on English corpora.",
        "Future work includes multilingual support.",
    ],
]


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


def parsed_fixture(tmp_path):
    return parse_pdf(make_pdf(tmp_path / "p.pdf", SAMPLE_PAGES))


def test_rules_cover_types_and_quotes_locatable(tmp_path):
    parsed = parsed_fixture(tmp_path)
    cands = extract_rules(
        parsed,
        paper_id="arxiv:2502.01113",
        url="https://arxiv.org/abs/2502.01113",
        limits=load_limits(env={}),
    )
    types = {c.claim_type for c in cands}
    assert "contribution" in types  # "We propose"
    assert "metric" in types  # "achieves 92.5% accuracy"
    assert "limitation" in types  # "A limitation is"
    assert all(c.provenance == "rule" for c in cands)
    assert len(cands) <= load_limits(env={}).max_claims_per_paper
    for c in cands:
        page_text = parsed.pages[c.page - 1].text
        assert norm(c.quote) in norm(page_text)


def test_rule_text_never_exceeds_quote(tmp_path):
    """Real finding 2026-12-23: a 300-400 char sentence gave text longer than the
    truncated quote; the Reviewer rightly flagged the unsupported tail. Rule
    claims are extractive: text must not assert beyond the quote."""
    long_sent = "We propose a novel framework " + "with many carefully designed components " * 8 + "for evidence grounded review."
    assert 300 < len(long_sent) < 400
    parsed = parse_pdf(make_pdf(tmp_path / "long.pdf", [["1 Introduction", long_sent]]))
    cands = extract_rules(parsed, "arxiv:2502.01113", "u", limits=load_limits(env={}))
    assert cands
    for c in cands:
        assert len(c.text) <= len(c.quote)
        assert norm(c.text) in norm(c.quote)


class StubLLMClient:
    def __init__(self, content):
        self._content = content
        self.calls = []
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=outer._content))],
                    usage=SimpleNamespace(
                        model_dump=lambda: {
                            "prompt_tokens": 100,
                            "completion_tokens": 50,
                            "total_tokens": 150,
                        }
                    ),
                )

        self.chat = SimpleNamespace(completions=Completions())


def test_llm_fills_gaps(tmp_path):
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps(
        {
            "claims": [
                {
                    "claim_type": "method",
                    "text": "The framework uses graph traversal.",
                    "quote": "We propose a graph-based retrieval framework for scientific review.",
                    "page": 1,
                    "section": "1",
                }
            ]
        }
    )
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    stub = StubLLMClient(payload)
    ex = LLMExtractor(cfg, client=stub)
    cands, usage, err = ex.extract(
        parsed, "arxiv:2502.01113", "https://arxiv.org/abs/2502.01113", existing=[]
    )
    assert err is None
    assert len(cands) == 1
    assert cands[0].provenance == "llm"
    assert cands[0].model == "deepseek-v4-pro"
    assert usage["total_tokens"] == 150
    assert stub.calls[0]["temperature"] == 0


def test_llm_invalid_json_degrades(tmp_path):
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    ex = LLMExtractor(cfg, client=StubLLMClient("NOT JSON"))
    cands, usage, err = ex.extract(parsed, "arxiv:2502.01113", "u", existing=[])
    assert cands == []
    assert err is not None
    assert err.type == "llm_error"


def test_llm_empty_content_reported_explicitly(tmp_path):
    """Reasoning models can spend the whole token budget on reasoning (real
    DeepSeek observation 2026-12-23): empty content must be diagnosed as such,
    not mislabeled as generic invalid JSON."""
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    ex = LLMExtractor(cfg, client=StubLLMClient(""))
    cands, usage, err = ex.extract(parsed, "arxiv:2502.01113", "u", existing=[])
    assert cands == []
    assert err is not None
    assert err.type == "llm_error"
    assert "empty content" in err.message
    assert cfg.max_tokens >= 8000  # headroom for reasoning + answer


def test_extract_claims_no_key_rules_only(tmp_path):
    parsed = parsed_fixture(tmp_path)
    res = extract_claims(
        parsed,
        "arxiv:2502.01113",
        "https://arxiv.org/abs/2502.01113",
        limits=load_limits(env={}),
        llm_config=load_llm_config(env={}),
    )
    assert res.llm_enabled is False
    assert len(res.candidates) > 0
    assert res.llm_error is None