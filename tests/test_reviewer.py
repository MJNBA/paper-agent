"""Reviewer contract: mechanical precheck + LLM semantic verdicts, degradation, no rewriting."""

import json
from types import SimpleNamespace

from pdf_helpers import make_pdf

from paper_agent.config import load_limits, load_llm_config
from paper_agent.tools.parse import parse_pdf
from paper_agent.tools.schemas import Claim, ClaimEvidence
from paper_agent.agents.reviewer import Reviewer

QUOTE = "We propose a graph-based retrieval framework."


def parsed_fixture(tmp_path):
    return parse_pdf(make_pdf(tmp_path / "p.pdf", [["1 Introduction", QUOTE + " It improves precision."]]))


def claim(cid="c-1", quote=QUOTE, paper_id="arxiv:2502.01113"):
    return Claim(
        claim_id=cid, paper_id=paper_id, claim_type="contribution",
        text="We propose a graph-based framework.",
        evidence=ClaimEvidence(url="https://arxiv.org/abs/2502.01113", page=1, section="1", quote=quote),
        confidence="high", extracted_by="reader-rules@v0.2.0",
    )


class StubLLM:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=outer.payload), finish_reason="stop")],
                    usage=SimpleNamespace(model_dump=lambda: {"total_tokens": 120}),
                )

        self.chat = SimpleNamespace(completions=Completions())


def test_mechanical_fabricated_quote_dropped_without_llm(tmp_path):
    parsed = parsed_fixture(tmp_path)
    rev = Reviewer(llm_config=load_llm_config(env={}))
    res = rev.review([claim(quote="This quote never appears in the paper.")], {"arxiv:2502.01113": parsed})
    v = res.verdicts[0]
    assert v.verdict == "unsupported"
    assert v.action == "drop"
    assert "quote_not_in_pdf" in v.reason
    assert v.semantic_checked is False


def test_no_key_mechanical_only_explicit(tmp_path):
    parsed = parsed_fixture(tmp_path)
    rev = Reviewer(llm_config=load_llm_config(env={}))
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    v = res.verdicts[0]
    assert v.verdict == "supported"
    assert v.action == "pass"
    assert v.semantic_checked is False
    assert "mechanical-only" in v.reason


def test_llm_semantic_verdicts(tmp_path):
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps({"verdicts": [
        {"claim_id": "c-1", "verdict": "unsupported", "reason": "quote talks about retrieval, claim overstates", "action": "revise"}
    ]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    stub = StubLLM(payload)
    rev = Reviewer(llm_config=cfg, llm_client=stub)
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    v = res.verdicts[0]
    assert v.verdict == "unsupported"
    assert v.action == "revise"
    assert v.semantic_checked is True
    assert "deepseek-v4-pro" in v.reviewer
    assert res.llm_usage["total_tokens"] == 120
    assert stub.calls[0]["temperature"] == 0


def test_llm_invalid_verdict_falls_back_insufficient(tmp_path):
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps({"verdicts": [{"claim_id": "c-1", "verdict": "maybe", "reason": "?", "action": "pass"}]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    rev = Reviewer(llm_config=cfg, llm_client=StubLLM(payload))
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    assert res.verdicts[0].verdict == "insufficient_evidence"
    assert res.verdicts[0].action == "revise"


def test_llm_failure_degrades_mechanical(tmp_path):
    parsed = parsed_fixture(tmp_path)

    class Boom:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    raise RuntimeError("api down")

    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    rev = Reviewer(llm_config=cfg, llm_client=Boom())
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    assert res.llm_error is not None
    assert res.llm_error.type == "llm_error"
    assert res.verdicts[0].semantic_checked is False
    assert res.verdicts[0].action == "pass"  # locatable quote, semantic unverified


def test_llm_empty_content_falls_back_mechanical_not_demote(tmp_path):
    """Real finding 2026-12-23: a reasoning model can return empty content for a
    large batch; good claims must degrade to mechanical-only, not be demoted."""
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    rev = Reviewer(llm_config=cfg, llm_client=StubLLM(""))
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    assert res.llm_error is not None
    v = res.verdicts[0]
    assert v.action == "pass"
    assert v.semantic_checked is False
    assert "mechanical-only" in v.reason


def test_batch_chunking_respects_config(tmp_path):
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps({"verdicts": [
        {"claim_id": f"c-{i}", "verdict": "supported", "reason": "ok", "action": "pass"}
        for i in range(1, 6)
    ]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    stub = StubLLM(payload)
    rev = Reviewer(llm_config=cfg, llm_client=stub,
                   limits=load_limits(env={"PAPER_AGENT_REVIEWER_BATCH_SIZE": "2"}))
    claims = [claim(f"c-{i}") for i in range(1, 6)]
    res = rev.review(claims, {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 3  # 5 claims / batch 2 -> 2+2+1
    assert len(res.verdicts) == 5
    assert all(v.action == "pass" for v in res.verdicts)


def test_reviewer_non_supported_verdict_cannot_pass_and_attempts(tmp_path):
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps({"verdicts": [
        {"claim_id": "c-1", "verdict": "unsupported", "reason": "overstated", "action": "pass"}
    ]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    rev = Reviewer(llm_config=cfg, llm_client=StubLLM(payload))
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    v = res.verdicts[0]
    assert v.verdict == "unsupported" and v.action == "revise"
    assert v.semantic_checked is True  # model really judged unsupported
    assert res.llm_attempts == 1 and res.llm_usage["attempts"] == 1


def test_reviewer_missing_claim_id_semantic_checked_false(tmp_path):
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    rev = Reviewer(llm_config=cfg, llm_client=StubLLM('{"verdicts": []}'))
    res = rev.review([claim()], {"arxiv:2502.01113": parsed})
    v = res.verdicts[0]
    assert v.semantic_checked is False and v.action == "revise" and v.verdict == "insufficient_evidence"
    assert res.llm_attempts == 1


def test_reviewer_payload_includes_claim_type_and_prompt_rejects_text_equals_quote(tmp_path):
    from paper_agent.agents.reviewer import _SYS_PROMPT
    parsed = parsed_fixture(tmp_path)
    payload = json.dumps({"verdicts": [
        {"claim_id": "c-1", "verdict": "supported", "reason": "paraphrase supported", "action": "pass"}
    ]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    stub = StubLLM(payload)
    rev = Reviewer(llm_config=cfg, llm_client=stub)
    c = claim()
    c = c.model_copy(update={"claim_type": "metric", "text": "The model reaches high accuracy on the benchmark."})
    res = rev.review([c], {"arxiv:2502.01113": parsed})
    sent = json.loads(stub.calls[0]["messages"][1]["content"])[0]
    assert sent["claim_type"] == "metric"
    assert "paraphrase" in _SYS_PROMPT.lower() and "claim_type" in _SYS_PROMPT
    assert res.verdicts[0].action == "pass" and res.verdicts[0].semantic_checked is True


def test_batch_one_call_per_paper(tmp_path):
    p1 = parsed_fixture(tmp_path)
    p2 = parse_pdf(make_pdf(tmp_path / "q.pdf", [["1 Introduction", QUOTE]]))
    payload = json.dumps({"verdicts": [
        {"claim_id": "c-1", "verdict": "supported", "reason": "ok", "action": "pass"},
        {"claim_id": "c-2", "verdict": "supported", "reason": "ok", "action": "pass"},
    ]})
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    stub = StubLLM(payload)
    rev = Reviewer(llm_config=cfg, llm_client=stub)
    c1 = claim("c-1")
    c2 = claim("c-2", paper_id="arxiv:2410.20724")
    res = rev.review([c1, c2], {"arxiv:2502.01113": p1, "arxiv:2410.20724": p2})
    assert len(stub.calls) == 2  # one batched call per paper
    assert len(res.verdicts) == 2
    assert all(v.action == "pass" for v in res.verdicts)