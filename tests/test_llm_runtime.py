"""Offline contract tests for P2-2 LLM resilience: timeout, retry, circuit breaker, cache."""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import openai
import pytest
from pdf_helpers import make_pdf

from paper_agent.agents.reviewer import Reviewer
from paper_agent.config import load_limits, load_llm_config, load_service_options
from paper_agent.llm_runtime import (
    CircuitBreaker,
    CircuitOpenError,
    LLMResultCache,
    call_chat_completion,
    counts_for_circuit,
    is_retryable_error,
)
from paper_agent.tools.extract import LLMExtractor, extract_claims
from paper_agent.tools.parse import parse_pdf

QUOTE = "We propose a graph-based retrieval framework."


class FakeMono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def http_exc(code: int, headers: dict | None = None) -> Exception:
    req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    resp = httpx.Response(code, request=req, headers=headers or {})
    return openai.APIStatusError(f"HTTP {code}", response=resp, body={})


def make_response(content: str, tokens: int = 120):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(model_dump=lambda: {"total_tokens": tokens, "prompt_tokens": 90, "completion_tokens": tokens - 90}),
    )


class ScriptedClient:
    """Returns queued outcomes (values or exceptions); records every create kwargs."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        outer = self

        class Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                item = outer.script.pop(0) if outer.script else "EXHAUSTED"
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, str) and item == "EXHAUSTED":
                    raise AssertionError("script exhausted: unexpected extra HTTP call")
                return make_response(item)

        self.chat = SimpleNamespace(completions=Completions())


def parsed_fixture(tmp_path):
    return parse_pdf(make_pdf(tmp_path / "p.pdf", [["1 Introduction", QUOTE + " It improves precision."]]))


def make_claim(cid="c-1", text="We propose a graph-based framework.", quote=QUOTE):
    from paper_agent.tools.schemas import Claim, ClaimEvidence

    return Claim(
        claim_id=cid, paper_id="arxiv:2502.01113", claim_type="contribution",
        text=text,
        evidence=ClaimEvidence(url="https://arxiv.org/abs/2502.01113", page=1, section="1", quote=quote),
        confidence="high", extracted_by="test",
    )


GOOD_PAYLOAD = json.dumps({"verdicts": [{"claim_id": "c-1", "verdict": "supported", "reason": "ok", "action": "pass"}]})


# --- classification ---

def test_retry_and_circuit_classification_matrix():
    assert is_retryable_error(http_exc(408))
    assert is_retryable_error(http_exc(409))
    assert is_retryable_error(http_exc(429))
    assert is_retryable_error(http_exc(503))
    assert is_retryable_error(openai.APITimeoutError(request=httpx.Request("POST", "https://x")))
    assert is_retryable_error(httpx.ReadTimeout("t"))

    for code in (400, 401, 402, 403, 404, 422):
        assert not is_retryable_error(http_exc(code)), code
    assert not is_retryable_error(RuntimeError("api down"))

    assert counts_for_circuit(http_exc(401))
    assert counts_for_circuit(http_exc(402))
    assert counts_for_circuit(http_exc(429))
    assert counts_for_circuit(http_exc(500))
    assert not counts_for_circuit(http_exc(400))
    assert not counts_for_circuit(http_exc(404))
    assert not counts_for_circuit(http_exc(422))
    assert not counts_for_circuit(RuntimeError("api down"))


# --- explicit timeout ---

def test_explicit_timeout_and_sdk_client_settings(monkeypatch):
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    lims = load_limits(env={"PAPER_AGENT_LLM_TIMEOUT_S": "37.5"})

    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.chat = ScriptedClient([GOOD_PAYLOAD]).chat

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    rev = Reviewer(llm_config=cfg, limits=lims)
    res = rev.review([make_claim()], {"arxiv:2502.01113": _parsed_inline(lims)}, 0)
    assert res.llm_error is None
    assert captured["timeout"] == 37.5
    assert captured["max_retries"] == 0

    ex_client = ScriptedClient(['{"claims": []}'])
    ex = LLMExtractor(cfg, client=ex_client, limits=lims, sleep=lambda s: None, jitter=lambda: 0.0)
    parsed = SimpleNamespace(pages=[SimpleNamespace(page=1, text="We propose a method and evaluate on dataset.")])
    cands, usage, err = ex.extract(parsed, "arxiv:1", "https://arxiv.org/abs/1", existing=[])
    assert err is None
    assert ex_client.calls[0]["timeout"] == 37.5


def _parsed_inline(lims):
    return SimpleNamespace(pages=[SimpleNamespace(page=1, text=QUOTE + " It improves precision.")])


# --- bounded retries & backoff ---

def test_retry_on_503_then_success_with_backoff():
    slept = []
    clock = FakeMono()
    br = CircuitBreaker(failure_threshold=3, cooldown_s=60, monotonic=clock)
    cli = ScriptedClient([http_exc(503), http_exc(502), GOOD_PAYLOAD])
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, timeout_s=12.0, max_retries=2, circuit_breaker=br,
        sleep=slept.append, jitter=lambda: 0.0,
    )
    assert out.error is None and out.attempts == 3 and out.calls == 1
    assert len(cli.calls) == 3
    assert all(c["timeout"] == 12.0 for c in cli.calls)
    assert slept == [1.0, 2.0]
    assert br.snapshot()["state"] == "closed" and br.snapshot()["consecutive_failures"] == 0


def test_retry_after_header_honored_and_capped():
    slept = []
    cli = ScriptedClient([http_exc(429, {"Retry-After": "5"}), GOOD_PAYLOAD])
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, max_retries=2, sleep=slept.append, jitter=lambda: 0.99,
    )
    assert out.error is None and out.attempts == 2
    assert slept == [5.0]  # Retry-After takes precedence over base+jitter

    slept2 = []
    cli2 = ScriptedClient([http_exc(503, {"Retry-After": "999"}), GOOD_PAYLOAD])
    call_chat_completion(
        cli2, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, max_retries=2, sleep=slept2.append, jitter=lambda: 0.0,
    )
    assert slept2 == [60.0]  # capped at 60s


@pytest.mark.parametrize("code", [400, 401, 402, 403, 404, 422])
def test_non_retryable_4xx_never_sleeps_or_retries(code):
    slept = []
    cli = ScriptedClient([http_exc(code), GOOD_PAYLOAD])
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, max_retries=3, sleep=slept.append, jitter=lambda: 0.0,
    )
    assert out.error is not None and out.attempts == 1 and out.calls == 0
    assert len(cli.calls) == 1
    assert slept == []


def test_generic_runtime_error_not_retried():
    slept = []
    cli = ScriptedClient([RuntimeError("api down"), GOOD_PAYLOAD])
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, max_retries=3, sleep=slept.append, jitter=lambda: 0.0,
    )
    assert out.attempts == 1 and len(cli.calls) == 1 and slept == []


def test_timeout_exception_retried():
    req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    slept = []
    cli = ScriptedClient([openai.APITimeoutError(request=req), GOOD_PAYLOAD])
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, max_retries=2, sleep=slept.append, jitter=lambda: 0.0,
    )
    assert out.error is None and out.attempts == 2 and slept == [1.0]


# --- three-state circuit breaker ---

def test_circuit_opens_on_402_storm_and_rejects_locally_until_half_open():
    clock = FakeMono()
    br = CircuitBreaker(failure_threshold=3, cooldown_s=60.0, monotonic=clock)
    cli = ScriptedClient([http_exc(402), http_exc(402), http_exc(402), GOOD_PAYLOAD])
    slept = []
    results = []
    for _ in range(4):
        out = call_chat_completion(
            cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
            max_tokens=100, max_retries=2, circuit_breaker=br, sleep=slept.append, jitter=lambda: 0.0,
        )
        results.append(out)
    # Attempt 4 is locally rejected: zero new HTTP calls, zero sleeps.
    assert len(cli.calls) == 3
    assert results[3].circuit_rejected and results[3].attempts == 0 and results[3].circuit_state == "open"
    assert slept == []
    assert br.snapshot()["state"] == "open"

    # Cooldown not elapsed yet -> still rejected locally.
    clock.t += 59.0
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, circuit_breaker=br, sleep=slept.append,
    )
    assert out.circuit_rejected and out.circuit_state == "open" and len(cli.calls) == 3

    # Cooldown elapsed -> half-open single probe admitted and succeeds -> closed.
    clock.t += 1.5
    out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, circuit_breaker=br, sleep=slept.append,
    )
    assert not out.circuit_rejected and out.error is None and len(cli.calls) == 4
    snap = br.snapshot()
    assert snap["state"] == "closed" and snap["consecutive_failures"] == 0


def test_half_open_admits_only_one_concurrent_probe():
    clock = FakeMono()
    br = CircuitBreaker(failure_threshold=2, cooldown_s=30.0, monotonic=clock)
    # Trip breaker directly.
    for _ in range(2):
        br.report_failure(http_exc(402), "closed")
    assert br.snapshot()["state"] == "open"
    clock.t += 31.0

    entered = threading.Event()
    release = threading.Event()
    http_calls = []

    class BlockingCompletions:
        def create(self, **kwargs):
            http_calls.append(kwargs)
            entered.set()
            release.wait(timeout=5.0)
            return make_response(GOOD_PAYLOAD)

    cli = SimpleNamespace(chat=SimpleNamespace(completions=BlockingCompletions()))
    outcomes = []

    def worker():
        outcomes.append(call_chat_completion(
            cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
            max_tokens=100, circuit_breaker=br, sleep=lambda s: None,
        ))

    t1 = threading.Thread(target=worker)
    t1.start()
    assert entered.wait(timeout=2.0)  # probe 1 is now in flight in half_open
    assert br.snapshot()["state"] == "half_open"

    # Concurrent caller while probe in flight: rejected locally, no HTTP.
    worker2_out = call_chat_completion(
        cli, model="m", messages=[{"role": "user", "content": "hi"}], temperature=0,
        max_tokens=100, circuit_breaker=br, sleep=lambda s: None,
    )
    assert worker2_out.circuit_rejected and worker2_out.circuit_state == "half_open"
    assert len(http_calls) == 1

    release.set()
    t1.join(timeout=5.0)
    assert not t1.is_alive()
    assert outcomes[0].error is None
    assert br.snapshot()["state"] == "closed" and br.snapshot()["half_open_in_flight"] is False
    assert len(http_calls) == 1


def test_half_open_failed_probe_reopens_immediately_with_fresh_cooldown():
    clock = FakeMono()
    br = CircuitBreaker(failure_threshold=2, cooldown_s=30.0, monotonic=clock)
    for _ in range(2):
        br.report_failure(http_exc(402), "closed")
    clock.t += 30.0
    permit = br.allow()
    assert permit == "half_open" and br.snapshot()["state"] == "half_open"
    # Even a non-counted failure inside half-open probe must re-open (probe not clean).
    br.report_failure(RuntimeError("probe bad"), permit)
    assert br.snapshot()["state"] == "open"
    clock.t += 29.9
    with pytest.raises(CircuitOpenError):
        br.allow()
    clock.t += 0.2
    assert br.allow() == "half_open"
    br.report_success("half_open")
    assert br.snapshot()["state"] == "closed"


def test_400_storm_does_not_trip_breaker():
    br = CircuitBreaker(failure_threshold=3, cooldown_s=60)
    for _ in range(10):
        br.report_failure(http_exc(400), "closed")
    assert br.snapshot()["state"] == "closed" and br.snapshot()["consecutive_failures"] == 0


def test_reviewer_shared_breaker_stops_402_batch_storm(tmp_path):
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    lims = load_limits(env={"PAPER_AGENT_REVIEWER_CONCURRENCY": "1"})
    ropts = load_service_options({"PAPER_AGENT_LLM_MAX_RETRIES": "2"})
    br = CircuitBreaker(failure_threshold=5, cooldown_s=60.0)

    calls = []

    class PaywallLLM:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    calls.append(kw)
                    raise http_exc(402)

    rev = Reviewer(
        llm_config=cfg, llm_client=PaywallLLM(), limits=lims,
        circuit_breaker=br, runtime_options=ropts, sleep=lambda s: None,
    )
    claims = [make_claim(f"c-{i}") for i in range(1, 9)]  # 8 claims / batch 6 -> 2 batches? use batch_size 1
    lims2 = load_limits(env={"PAPER_AGENT_REVIEWER_CONCURRENCY": "1", "PAPER_AGENT_REVIEWER_BATCH_SIZE": "1"})
    rev.limits = lims2
    res = rev.review(claims, {"arxiv:2502.01113": parsed})
    # 5 counted 402 failures trip breaker; remaining 3 batches make ZERO HTTP requests.
    assert len(calls) == 5
    assert len(res.verdicts) == 8
    assert all(v.semantic_checked is False and v.action == "pass" for v in res.verdicts)
    assert all(
        v.reviewer.startswith("reviewer-mech") and "mechanical-only" in v.reason and "unverified" in v.reason
        for v in res.verdicts
    )
    assert res.llm_error is not None

    # A second Reviewer sharing the same breaker is also blocked with zero HTTP calls.
    rev2 = Reviewer(llm_config=cfg, llm_client=PaywallLLM(), limits=lims2, circuit_breaker=br)
    res2 = rev2.review([make_claim("c-99")], {"arxiv:2502.01113": parsed})
    assert len(calls) == 5  # still no HTTP from second Reviewer
    assert res2.verdicts[0].semantic_checked is False
    assert res2.llm_error is not None and res2.llm_error.type == "rate_limited"


# --- opt-in result cache ---

def test_llm_cache_disabled_by_default_and_enabled_isolates_keys_and_ttl(tmp_path):
    parsed = parsed_fixture(tmp_path)
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    wall = [1000.0]

    # Default: cache off -> two identical reviews hit LLM twice.
    stub_default = ScriptedClient([GOOD_PAYLOAD, GOOD_PAYLOAD])
    rev_default = Reviewer(llm_config=cfg, llm_client=stub_default, limits=load_limits())
    rev_default.review([make_claim()], {"arxiv:2502.01113": parsed})
    rev_default.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub_default.calls) == 2

    # Enabled: first real call, second cache hit with 0 tokens and 0 HTTP calls.
    cache = LLMResultCache(db_path=tmp_path / "llm_cache.sqlite", ttl_s=50.0, wall_clock=lambda: wall[0])
    stub = ScriptedClient([GOOD_PAYLOAD, GOOD_PAYLOAD, GOOD_PAYLOAD])
    rev = Reviewer(llm_config=cfg, llm_client=stub, limits=load_limits(), llm_cache=cache)

    r1 = rev.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 1 and r1.llm_usage["total_tokens"] == 120 and r1.llm_usage["cache_hits"] == 0
    assert r1.verdicts[0].semantic_checked is True and r1.verdicts[0].action == "pass"

    r2 = rev.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 1  # no new HTTP call
    assert r2.llm_usage["total_tokens"] == 0 and r2.llm_usage["attempts"] == 0
    assert r2.llm_usage["cache_hits"] == 1
    assert r2.verdicts[0].semantic_checked is True and r2.verdicts[0].verdict == r1.verdicts[0].verdict

    # Different claim text changes messages -> different key -> fresh LLM call.
    rev.review([make_claim(text="We propose a slightly different graph framework.")], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 2

    # Identical claim again still hits original cache key while within TTL.
    rev.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 2

    # Expire TTL -> fresh LLM call.
    wall[0] += 51.0
    rev.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 3

    # Different model -> different key.
    from dataclasses import replace

    cfg2 = replace(cfg, model="other-model")
    rev2 = Reviewer(llm_config=cfg2, llm_client=stub, limits=load_limits(), llm_cache=cache)
    rev2.review([make_claim()], {"arxiv:2502.01113": parsed})
    assert len(stub.calls) == 4


def test_extract_cache_hit_reports_zero_tokens(tmp_path):
    parsed = SimpleNamespace(
        pages=[SimpleNamespace(page=1, text="A research paper about evaluation benchmarks on datasets.")],
        page_sections={},
    )
    cfg = load_llm_config(env={"DEEPSEEK_API_KEY": "sk-test"})
    payload = json.dumps({"claims": [{"claim_type": "dataset", "text": "Uses benchmark X.", "quote": "benchmarks on datasets", "page": 1}]})
    cli = ScriptedClient([payload, payload])
    cache = LLMResultCache(db_path=tmp_path / "ecache.sqlite", ttl_s=100.0)

    r1 = extract_claims(parsed, "arxiv:1", "https://arxiv.org/abs/1", llm_config=cfg, llm_client=cli, llm_cache=cache)
    r2 = extract_claims(parsed, "arxiv:1", "https://arxiv.org/abs/1", llm_config=cfg, llm_client=cli, llm_cache=cache)
    assert len(cli.calls) == 1  # second call served from cache
    assert r1.llm_usage["total_tokens"] > 0
    assert r2.llm_usage["total_tokens"] == 0
    assert r2.llm_error is None
