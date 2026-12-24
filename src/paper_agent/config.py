"""Central limits, budgets and LLM configuration.

Manual §3.5: every cap lives in configuration, never hardcoded in prompts.
Values here are project defaults; environment variables named
``PAPER_AGENT_<FIELD_NAME_UPPERCASE>`` override numeric limits at load time.
LLM settings come from .env (loaded by the CLI); keys never enter the repo,
logs, traces or repr output.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from typing import Mapping


@dataclass(frozen=True)
class Limits:
    """Hard caps for a single run (see docs/architecture.md, budgets section)."""

    max_candidates: int = 20  # candidate papers kept per run
    max_deep_read: int = 8  # papers allowed into the Reader
    citation_expand_depth: int = 2  # max depth of citation expansion
    max_reviewer_rewrites: int = 2  # Legacy field name: max filter/demote passes after Reviewer flagging (NOT LLM text rewriting)
    search_top_k: int = 5  # M1 acceptance: stable 5 papers per query
    request_interval_s: float = 3.0  # base delay between API calls; re-check source terms in M1/M3
    openalex_request_interval_s: float = 0.2  # OpenAlex official: max 10 req/s (docs verified 2026-12-23)
    max_retries: int = 3  # retries per request on transient failures
    run_budget_s: int = 900  # wall-clock budget per run
    run_budget_tokens: int = 200_000  # token budget per run
    # --- M2: evidence chain ---
    quote_max_chars: int = 300  # copyright: short quotes only (manual §10.1)
    quote_min_chars: int = 20  # reject trivially short quotes
    max_claims_per_paper: int = 15  # ingestion cap per paper
    llm_max_calls_per_paper: int = 2  # Compatibility upper cap; current gap-fill issues at most 1 LLM call per paper
    reviewer_batch_size: int = 6  # claims per reviewer LLM call (reasoning models need small batches)
    reviewer_concurrency: int = 4  # bounded parallel batch calls inside Reviewer.review (merged in deterministic order)
    llm_input_max_chars: int = 12_000  # LLM context truncation
    max_pdf_bytes: int = 50_000_000  # download size cap
    download_allowed_hosts: tuple[str, ...] = (
        "arxiv.org",
        "export.arxiv.org",
        "openreview.net",
        "aclanthology.org",
    )
    # --- P2 additions (all strictly > 0 so load_limits validates them uniformly) ---
    llm_timeout_s: float = 120.0
    llm_circuit_failure_threshold: int = 5
    llm_circuit_cooldown_s: float = 60.0
    max_redirects: int = 5
    pdf_cache_ttl_s: float = 604800.0
    pdf_download_total_timeout_s: float = 120.0


def load_limits(env: Mapping[str, str] | None = None) -> Limits:
    """Load defaults, applying ``PAPER_AGENT_*`` overrides with validation.

    Raises ValueError on non-numeric or non-positive overrides so a bad
    environment fails fast instead of silently changing run behavior.
    Non-numeric fields (host allowlist) are not env-overridable.
    """
    source = os.environ if env is None else env
    overrides: dict[str, object] = {}
    for f in fields(Limits):
        if not isinstance(f.default, (int, float)):
            continue
        key = f"PAPER_AGENT_{f.name.upper()}"
        if key not in source:
            continue
        raw = source[key]
        caster = float if isinstance(f.default, float) else int
        try:
            value = caster(raw)
        except ValueError as exc:
            raise ValueError(f"{key}={raw!r} is not a valid number") from exc
        if value <= 0:
            raise ValueError(f"{key} must be positive, got {value}")
        overrides[f.name] = value
    return Limits(**overrides)


@dataclass(frozen=True)
class LLMConfig:
    """LLM endpoint settings. api_key is excluded from repr to prevent leaks."""

    provider: str  # deepseek | openai | none
    model: str
    base_url: str
    api_key: str | None = field(default=None, repr=False)
    enabled: bool = False
    temperature: float = 0.0
    # Reasoning models (deepseek-flash) spend completion tokens on reasoning
    # before the answer; 2000 was fully consumed by reasoning in a real run
    # (2026-12-23), leaving empty content. 8000 gives headroom.
    max_tokens: int = 8000
    disable_reason: str | None = None


def load_llm_config(env: Mapping[str, str] | None = None) -> LLMConfig:
    """Resolve LLM settings; missing key/model disables the LLM path (rules-only).

    Default provider is deepseek (model deepseek-v4-pro since M4; deepseek-flash
    remains available via PAPER_AGENT_MODEL). Both are hybrid reasoning models on
    this endpoint (verified 2026-12-23); v4-pro measured faster/cheaper on the
    Reviewer task. LLM_PROVIDER=openai switches to any OpenAI-compatible endpoint.
    """
    source = os.environ if env is None else env
    provider = (source.get("LLM_PROVIDER") or "deepseek").strip().lower()
    model_override = (source.get("PAPER_AGENT_MODEL") or "").strip()
    if provider == "deepseek":
        key = (source.get("DEEPSEEK_API_KEY") or "").strip() or None
        base = (source.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1").strip()
        model = model_override or "deepseek-v4-pro"
    elif provider == "openai":
        key = (source.get("OPENAI_API_KEY") or "").strip() or None
        base = (source.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
        model = model_override
    else:
        return LLMConfig(
            provider="none",
            model="",
            base_url="",
            enabled=False,
            disable_reason=f"unknown provider {provider!r}",
        )
    if not key:
        return LLMConfig(
            provider=provider,
            model=model,
            base_url=base,
            enabled=False,
            disable_reason="missing api key",
        )
    if not model:
        return LLMConfig(
            provider=provider,
            model="",
            base_url=base,
            api_key=key,
            enabled=False,
            disable_reason="missing model name (set PAPER_AGENT_MODEL)",
        )
    return LLMConfig(provider=provider, model=model, base_url=base, api_key=key, enabled=True)


def _parse_bool(raw: str) -> bool:
    s = str(raw).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"expected boolean (true/false/1/0), got {raw!r}")


@dataclass(frozen=True)
class ServiceOptions:
    """P2 resilience/service knobs that may be 0 or boolean (not for load_limits).

    ``llm_cache_enabled`` is read ONLY by the service layer; CLI, evals and
    ablations never implicitly turn on the LLM result cache from ambient env.
    """

    llm_max_retries: int = 2
    llm_cache_enabled: bool = False
    llm_cache_ttl_s: float = 604800.0
    service_workers: int = 2
    task_poll_interval_s: float = 0.2
    task_heartbeat_interval_s: float = 5.0
    task_stale_after_s: float = 120.0
    task_max_attempts: int = 2
    sse_keepalive_s: float = 15.0
    sse_poll_interval_s: float = 0.1


def load_service_options(env: Mapping[str, str] | None = None) -> ServiceOptions:
    source = os.environ if env is None else env
    overrides: dict[str, object] = {}
    bool_fields = {"llm_cache_enabled"}
    zero_ok_int = {"llm_max_retries"}
    pos_floats = {"llm_cache_ttl_s", "task_heartbeat_interval_s", "task_stale_after_s",
                  "sse_keepalive_s", "sse_poll_interval_s"}
    nonneg_floats = {"task_poll_interval_s"}
    for f in fields(ServiceOptions):
        key = f"PAPER_AGENT_{f.name.upper()}"
        if key not in source or source[key] == "":
            continue
        raw = source[key]
        if f.name in bool_fields:
            try:
                overrides[f.name] = _parse_bool(raw)
            except ValueError as exc:
                raise ValueError(f"{key}={raw!r}: {exc}") from exc
        elif isinstance(f.default, bool):
            continue
        elif isinstance(f.default, int):
            try:
                value = int(raw)
            except ValueError as exc:
                raise ValueError(f"{key}={raw!r} is not a valid integer") from exc
            min_v = 0 if f.name in zero_ok_int else 1
            if value < min_v:
                raise ValueError(f"{key} must be >= {min_v}, got {value}")
            overrides[f.name] = value
        else:
            try:
                fval = float(raw)
            except ValueError as exc:
                raise ValueError(f"{key}={raw!r} is not a valid number") from exc
            if f.name in pos_floats and fval <= 0:
                raise ValueError(f"{key} must be > 0, got {fval}")
            if f.name in nonneg_floats and fval < 0:
                raise ValueError(f"{key} must be >= 0, got {fval}")
            overrides[f.name] = fval
    return ServiceOptions(**overrides)