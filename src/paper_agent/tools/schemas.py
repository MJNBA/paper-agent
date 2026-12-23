"""Strict schemas for tool inputs/outputs (manual §4: typed and validated)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

ErrorType = Literal[
    "invalid_input",
    "empty_result",
    "rate_limited",
    "timeout",
    "network",
    "parse_error",
    "http_error",
    # M2 additions
    "paywall",
    "not_pdf",
    "too_large",
    "llm_error",
]


class Paper(BaseModel):
    """Normalized paper metadata; paper_id strips the arXiv version suffix."""

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int
    abstract: str = ""
    abs_url: str
    pdf_url: str | None = None
    primary_category: str | None = None
    version: str | None = None
    source: Literal["arxiv", "openalex", "merged"] = "arxiv"
    # M3: cross-source metadata
    doi: str | None = None
    cited_by_count: int | None = None
    sources: list[str] = Field(default_factory=lambda: ["arxiv"])

    @field_validator("paper_id")
    @classmethod
    def _paper_id_prefixed(cls, v: str) -> str:
        if not v.startswith(("arxiv:", "openalex:")):
            raise ValueError("paper_id must start with 'arxiv:' or 'openalex:'")
        return v

    @field_validator("title")
    @classmethod
    def _title_nonempty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("title must not be empty")
        return v

    @field_validator("abs_url")
    @classmethod
    def _abs_url_http(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("abs_url must be an http(s) URL")
        return v

    @field_validator("year")
    @classmethod
    def _year_sane(cls, v: int) -> int:
        if not 1900 <= v <= 2100:
            raise ValueError("year out of range")
        return v


class ToolError(BaseModel):
    """Structured failure: tools return this instead of raising (manual §7.4)."""

    type: ErrorType
    message: str
    retryable: bool = False
    attempts: int = 1


class SearchResult(BaseModel):
    """search_papers output contract."""

    query: str
    papers: list[Paper] = Field(default_factory=list)
    total_found: int | None = None
    error: ToolError | None = None
    attempts: int = 1
    source_errors: dict[str, ToolError] = Field(default_factory=dict)  # M3 partial failures

    @property
    def ok(self) -> bool:
        return self.error is None


# --- M2: evidence chain contracts (manual §3.4) ---

ClaimType = Literal["contribution", "method", "dataset", "metric", "limitation"]


class ClaimEvidence(BaseModel):
    url: str
    page: int
    section: str | None = None
    quote: str


class Claim(BaseModel):
    """Ingested claim: passed the mechanical gate; semantic check is M3 Reviewer."""

    claim_id: str
    paper_id: str
    claim_type: ClaimType
    text: str
    evidence: ClaimEvidence
    confidence: Literal["high", "medium", "low"]
    extracted_by: str
    extracted_by_extra: str | None = None  # merged provenance after dedup


class ClaimCandidate(BaseModel):
    """Pre-gate candidate from rules or LLM."""

    paper_id: str
    claim_type: str
    text: str
    quote: str
    page: int
    section: str | None = None
    provenance: Literal["rule", "llm"]
    url: str = ""
    model: str | None = None


class RejectedClaim(BaseModel):
    candidate: ClaimCandidate
    reason: str


class GateOutput(BaseModel):
    accepted: list[Claim] = Field(default_factory=list)
    rejected: list[RejectedClaim] = Field(default_factory=list)
    corrections: list[dict] = Field(default_factory=list)


# --- M3: Reviewer verdict contract (manual §3.4) ---


class Verdict(BaseModel):
    claim_id: str
    verdict: Literal["supported", "unsupported", "insufficient_evidence"]
    reason: str
    action: Literal["pass", "revise", "drop"]
    reviewer: str
    semantic_checked: bool = False
    round: int = 0