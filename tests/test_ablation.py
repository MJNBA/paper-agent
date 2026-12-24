"""Contract tests for P0 ablation strategies (selective skip rule, gate-only zero LLM)."""

import importlib.util
from pathlib import Path

from paper_agent.agents.reviewer import ReviewResult
from paper_agent.tools.schemas import Claim, ClaimEvidence, Verdict

_SPEC = importlib.util.spec_from_file_location(
    "experiment_ablation",
    Path(__file__).resolve().parents[1] / "scripts" / "experiment_ablation.py",
)
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


def _c(cid, text, quote, conf="high"):
    return Claim(claim_id=cid, paper_id="p1", claim_type="method", text=text,
                 evidence=ClaimEvidence(url="https://arxiv.org/abs/1", page=1, quote=quote),
                 confidence=conf, extracted_by="test")


class RecordingInner:
    def __init__(self):
        self.seen = []

    def review(self, claims, parsed_map, round=0):
        self.seen.append([c.claim_id for c in claims])
        return ReviewResult(
            verdicts=[Verdict(claim_id=c.claim_id, verdict="unsupported", reason="flagged",
                              action="revise", reviewer="inner", semantic_checked=True, round=round)
                      for c in claims],
            llm_usage={"total_tokens": 123, "calls": 1}, llm_attempts=1,
        )


def test_selective_reviewer_only_skips_extractive_high_confidence():
    inner = RecordingInner()
    sel = _MOD.SelectiveReviewer(inner)
    claims = [
        _c("skip1", "We propose X.", "We propose X.", "high"),              # text==quote & high -> skip
        _c("sub2", "The authors propose X.", "We propose X.", "medium"),     # paraphrase -> review
        _c("low3", "We propose X.", "We propose X.", "low"),                 # conf != high -> review
        _c("skip4", "We propose Y.", "  We   propose Y. ", "high"),          # whitespace-only diff -> skip
    ]
    res = sel.review(claims, {}, round=0)
    assert inner.seen == [["sub2", "low3"]]
    assert [v.claim_id for v in res.verdicts] == [c.claim_id for c in claims]  # original order preserved
    by_id = {v.claim_id: v for v in res.verdicts}
    assert by_id["skip1"].semantic_checked is False and by_id["skip1"].action == "pass"
    assert "selective-skip: extractive/high-confidence; LLM not run" in by_id["skip1"].reason
    assert by_id["sub2"].semantic_checked is True and by_id["sub2"].action == "revise"
    assert res.llm_usage == {"total_tokens": 123, "calls": 1} and res.llm_attempts == 1


def test_selective_reviewer_zero_subset_makes_no_llm_call():
    inner = RecordingInner()
    sel = _MOD.SelectiveReviewer(inner)
    res = sel.review([_c("s", "abc", "abc", "high")], {}, round=0)
    assert inner.seen == [] and res.llm_usage is None
    assert res.verdicts[0].action == "pass" and res.verdicts[0].semantic_checked is False


def test_gate_only_zero_tokens_locatable_only():
    from types import SimpleNamespace

    pg_text = "We propose a graph model for retrieval augmented generation with evidence links."
    parsed = SimpleNamespace(pages=[SimpleNamespace(page=1, text=pg_text)])
    ok_c = _c("ok", pg_text, pg_text)
    bad_c = _c("bad", "fabricated quote", "totally fabricated text not on page")
    res = _MOD.GateOnlyReviewer().review([ok_c, bad_c], {"p1": parsed})
    assert res.llm_usage is None and res.llm_attempts == 0
    by_id = {v.claim_id: v for v in res.verdicts}
    assert by_id["ok"].action == "pass" and by_id["ok"].semantic_checked is False
    assert by_id["bad"].action == "drop" and by_id["bad"].semantic_checked is False


def test_records_llm_complete_rejects_mechanical_fallback_pollution():
    sel_skips = [
        {"reviewer": "ablation:selective-skip", "semantic_checked": False, "action": "pass"}
        for _ in range(41)
    ]
    assert _MOD._records_llm_complete("selective_reviewer", sel_skips) is True

    # gate_only never claims semantic verification -> valid by contract.
    gate_only = [{"reviewer": "ablation:gate-only", "semantic_checked": False, "action": "pass"}]
    assert _MOD._records_llm_complete("gate_only", gate_only) is True

    # selective on stress items DID send them to LLM, but API failure fell back to mechanical-only.
    degraded = sel_skips + [
        {"reviewer": "reviewer-mech@v1.0.1", "semantic_checked": False, "action": "pass"}
        for _ in range(12)
    ]
    assert _MOD._non_skip_unverified_count(degraded) == 12
    assert _MOD._records_llm_complete("selective_reviewer", degraded) is False

    full_ok = [{"reviewer": "reviewer-llm@v1.0.1", "semantic_checked": True, "action": "pass"}]
    assert _MOD._records_llm_complete("full_reviewer", full_ok) is True
    assert _MOD._records_llm_complete("full_reviewer", full_ok + degraded[-1:]) is False
