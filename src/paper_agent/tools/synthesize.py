"""Deterministic synthesis: review.md (manual §6.3) + papers.bib from evidence only.

M3 decision: no LLM writing here — every conclusion is an evidence claim with
locator, so 'no facts beyond evidence' is mechanically verifiable. The semantic
checkpoint lives in the Reviewer. Filtering = demoting flagged claims out of
active conclusions into the limitations section as 证据不足 (NOT text rewriting).
`papers.bib` is paper-level metadata; `comparison.csv` covers active claims only
(handled in graph.py / SynthesizerRole).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from .schemas import Claim, Paper


class SynthesisResult(BaseModel):
    review_md: str
    bib_text: str
    conclusion_ids: list[str] = Field(default_factory=list)


def _bib_key(paper_id: str) -> str:
    return paper_id.replace(":", "_").replace(".", "_")


def synthesize_review(
    query: str,
    papers: list[Paper],
    claims: list[Claim],
    demoted: list[Claim] | None = None,
) -> SynthesisResult:
    demoted = demoted or []
    demoted_ids = {c.claim_id for c in demoted}
    active = [c for c in claims if c.claim_id not in demoted_ids]
    lines = [f"# {query} — 主题综述", "", "## 结论先行", ""]
    if active:
        for c in active:
            ev = c.evidence
            lines.append(
                f"- [{c.claim_id}] {c.text}（{c.paper_id}, p.{ev.page}, §{ev.section or '-'}；置信度 {c.confidence}）"
            )
    else:
        lines.append("- 证据不足：当前没有可支撑结论的入库 claim。")
    lines += ["", "## 代表论文", "", "| Paper | Year | Core Idea | Evidence |", "|:---|:---:|:---|:---|"]
    for p in papers:
        pc = next((c for c in active if c.paper_id == p.paper_id), None)
        core = pc.text if pc else "证据不足"
        evid = f"{pc.claim_id} p.{pc.evidence.page}" if pc else "-"
        lines.append(f"| [{p.title}]({p.abs_url}) | {p.year} | {core} | {evid} |")
    lines += ["", "## 方法谱系", ""]
    for ctype, label in [("contribution", "贡献"), ("method", "方法")]:
        lines.append(f"### {label}")
        group = [c for c in active if c.claim_type == ctype]
        if group:
            for c in group:
                lines.append(f"- [{c.claim_id}] {c.paper_id}: {c.text}")
        else:
            lines.append("- 证据不足。")
        lines.append("")
    lines += ["## 实验设置对比", "", "完整对比见 comparison.csv（不同任务的指标标记 not_comparable，不做硬比较）。", ""]
    for c in active:
        if c.claim_type in ("dataset", "metric"):
            lines.append(f"- [{c.claim_id}] {c.paper_id}: {c.text}（p.{c.evidence.page}）")
    lines += ["", "## 局限与开放问题", ""]
    lim = [c for c in active if c.claim_type == "limitation"]
    for c in lim:
        lines.append(f"- [{c.claim_id}] {c.paper_id}: {c.text}")
    for c in demoted:
        lines.append(f"- [{c.claim_id}] 证据不足（Reviewer 打回降级）: {c.text}")
    if not lim and not demoted:
        lines.append("- 未抽取到局限类 claim。")
    lines += ["", "## 延伸阅读", ""]
    for p in papers:
        lines.append(f"- {p.title}（{p.year}）: {p.abs_url}")
    review_md = "\n".join(lines) + "\n"

    bib_entries = []
    for p in papers:
        bib_entries.append(
            "@misc{" + _bib_key(p.paper_id) + ",\n"
            f"  title = {{{p.title}}},\n"
            f"  year = {{{p.year}}},\n"
            f"  url = {{{p.abs_url}}},\n"
            f"  note = {{{p.paper_id}}}\n"
            "}"
        )
    return SynthesisResult(
        review_md=review_md,
        bib_text="\n\n".join(bib_entries) + "\n",
        conclusion_ids=[c.claim_id for c in active],
    )