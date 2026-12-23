"""Central limits and budgets.

Manual §3.5: every cap lives in configuration, never hardcoded in prompts.
Values here are project defaults; environment variables named
``PAPER_AGENT_<FIELD_NAME_UPPERCASE>`` override them at load time.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from typing import Mapping


@dataclass(frozen=True)
class Limits:
    """Hard caps for a single run (see docs/architecture.md, budgets section)."""

    max_candidates: int = 20  # candidate papers kept per run
    max_deep_read: int = 8  # papers allowed into the Reader
    citation_expand_depth: int = 2  # max depth of citation expansion
    max_reviewer_rewrites: int = 2  # Synthesizer rewrite rounds after rejection
    search_top_k: int = 5  # M1 acceptance: stable 5 papers per query
    request_interval_s: float = 3.0  # base delay between API calls; re-check source terms in M1/M3
    max_retries: int = 3  # retries per request on transient failures
    run_budget_s: int = 900  # wall-clock budget per run
    run_budget_tokens: int = 200_000  # token budget per run


def load_limits(env: Mapping[str, str] | None = None) -> Limits:
    """Load defaults, applying ``PAPER_AGENT_*`` overrides with validation.

    Raises ValueError on non-numeric or non-positive overrides so a bad
    environment fails fast instead of silently changing run behavior.
    """
    source = os.environ if env is None else env
    overrides: dict[str, object] = {}
    for f in fields(Limits):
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