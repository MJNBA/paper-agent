"""write_review: link-cited Markdown short review (M1: abstract-level evidence).

Every conclusion line carries the paper's abs link. On search failure the
review honestly reports the failure type and fabricates nothing (manual §10.5).
"""

from __future__ import annotations

import re

from .schemas import Paper, ToolError

_MAX_IDEA_CHARS = 160
_MAX_CONCLUSION_CHARS = 240


def _first_sentence(abstract: str) -> str:
    text = re.sub(r"\s+", " ", abstract).strip()
    if not text:
        return ""
    return re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _core_idea(paper: Paper) -> str:
    sentence = _first_sentence(paper.abstract)
    return _truncate(sentence, _MAX_IDEA_CHARS) if sentence else "(abstract unavailable)"


def write_review(query: str, papers: list[Paper], error: ToolError | None = None) -> str:
    lines: list[str] = [f"# {query} — 短综述（M1）", "", "## 结论先行", ""]
    if error is not None or not papers:
        etype = error.type if error else "empty_result"
        emsg = error.message if error else "no papers returned"
        lines += [
            f"- 未找到可引用的论文：检索失败（`{etype}`）— {emsg}。",
            "- 本综述不编造任何论文或结论；以下仅说明失败情况与建议。",
            "",
            "## 失败说明",
            "",
            f"- 失败类型：`{etype}`",
            f"- 详情：{emsg}",
            "- 建议：更换更常见的主题词、检查网络，或稍后重试（限流/超时类错误可重试）。",
            "",
            "## 局限与开放问题",
            "",
            "- 本次运行无证据产出；不存在可引用的结论。",
            "",
        ]
        return "\n".join(lines)

    lines += [
        f"- 针对主题「{query}」从 arXiv 检索到 {len(papers)} 篇去重后的论文（按相关性排序）。",
        "- 下方每条结论均附论文链接；M1 结论基于论文摘要（abstract）级证据，全文证据自 M2 起提供。",
        "",
        "## 代表论文",
        "",
        "| Paper | Year | Core Idea | Evidence |",
        "|:---|:---:|:---|:---|",
    ]
    for p in papers:
        idea = _core_idea(p).replace("|", "\\|")
        title = p.title.replace("|", "\\|")
        lines.append(f"| {title} | {p.year} | {idea} | [abs]({p.abs_url}) |")
    lines += ["", "## 逐篇要点", ""]
    for i, p in enumerate(papers, 1):
        lines += [f"### {i}. {p.title}（{p.year}）", ""]
        conclusion = _truncate(_first_sentence(p.abstract), _MAX_CONCLUSION_CHARS)
        if not conclusion:
            conclusion = "摘要缺失，无法给出结论（证据不足）"
        lines.append(f"- 核心结论：{conclusion}（[论文链接]({p.abs_url})）")
        if p.authors:
            lines.append(f"- 作者：{', '.join(p.authors)}")
        if p.primary_category:
            lines.append(f"- 主分类：{p.primary_category}")
        lines.append("")
    lines += [
        "## 局限与开放问题",
        "",
        "- M1 仅使用摘要级证据，未读全文；方法与实验细节的结论需 M2 全文证据支持。",
        "- 检索仅覆盖 arXiv 单源；跨源覆盖与引用扩展自 M3 起提供。",
        "",
    ]
    return "\n".join(lines)