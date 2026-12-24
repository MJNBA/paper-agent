# 架构与交接契约

## 拆分原则

按证据流水线拆，不按角色扮演拆。四种活的上下文需求完全不同：检索只要元数据，解析要整页原文，写作只要证据条目。混在一个 agent 里会撑爆上下文，且幻觉来源无法定位。

四条边界：

1. 角色数量上限四个，不做七个。
2. 每个角色只吃自己需要的上下文，禁止全量透传。
3. 角色之间只通过结构化产物交接，不靠自然语言口述。
4. M3 之前不拆，先用单 agent 加工具跑通。

## 四个角色

| 角色 | 职责 | 输入上下文 | 输出产物 | 禁止事项 |
|:---|:---|:---|:---|:---|
| Searcher | 多源检索、去重、排序、引用扩展 | query 与论文元数据 | `papers.jsonl` | 禁止读 PDF 全文，禁止无限扩展引用 |
| Reader | 下载与解析 PDF、抽取 claim | 单篇原文与页码结构 | `evidence.jsonl` | 禁止下结论，禁止跨论文推断 |
| Synthesizer | 生成对比表与综述 | 仅 evidence.jsonl 与 papers.jsonl | `review.md`、`comparison.csv` | 禁止引入证据外的新事实 |
| Reviewer | 逐条核对引用是否支持结论 | 结论与对应证据片段 | `review_report.jsonl`、打回意见 | 禁止自己改写综述，只判定与打回 |

Reviewer 直接对应 citation_precision 与 hallucination_rate 两个指标，是本项目的灵魂。

## 编排拓扑

实际实现（M3+，LangGraph `graph.py`）：arXiv + OpenAlex 双源（非 Semantic Scholar），Reviewer 打回循环≤2 轮，超预算截断留痕。

```mermaid
flowchart TD
    Q[User Query] --> P[planner]
    P --> S[searcher<br/>arXiv + OpenAlex 去重排序<br/>引用扩展 depth≤2]
    S --> R[reader<br/>download_pdf / parse_pdf 列感知<br/>extract_claims 规则+LLM / gate]
    R --> E[(Evidence Store<br/>SQLite + JSONL)]
    E --> Y[synthesizer<br/>comparison.csv / review.md / papers.bib]
    Y --> V[reviewer<br/>机械预检 + LLM 语义判定]
    V -->|需重写 且 轮数<2| Y
    V -->|通过 或 轮数到上限| F[finalize<br/>仍不通过→降级证据不足入局限]
    F --> O[review.md / comparison.csv / papers.bib<br/>evidence.jsonl / review_report.jsonl / trace.jsonl]
    S -.->|预算护栏: 工具调用/token/墙钟| F
    R -.->|每篇前查预算| F
```

等价的线性视图：

```text
User Query
  -> Planner（M3 前由单 agent 承担，M3 后作为图的入口节点）
  -> Searcher（arXiv / OpenAlex，去重与排序）
  -> Reader（download_pdf、parse_pdf、extract_claims）
  -> Evidence Store（SQLite + JSONL）
  -> Synthesizer（comparison、review）
  -> Reviewer（引用核对，通过或打回≤2轮）
  -> Markdown / BibTeX / Eval Report
```

相对上游蓝图：Search 与 Rank 合并进 Searcher，PDF Reader 与 extract_claims 合并进 Reader（见 blueprint.md 改动点 1）。

## 交接契约

Evidence Store 每条记录的最小字段集（Reader 写入，Synthesizer 与 Reviewer 读取）：

```json
{
  "claim_id": "c0001",
  "paper_id": "arxiv:2501.14050",
  "claim_type": "contribution | method | dataset | metric | limitation",
  "text": "结论正文",
  "evidence": {
    "url": "论文可访问链接",
    "page": 7,
    "section": "4.2",
    "quote": "原文短引用"
  },
  "confidence": "high | medium | low",
  "extracted_by": "reader@v0.3.0"
}
```

Reviewer 判定结果的最小字段集：

```json
{
  "claim_id": "c0001",
  "verdict": "supported | unsupported | insufficient_evidence",
  "reason": "判定理由",
  "action": "pass | revise | drop"
}
```

## 循环与预算（全部落在 config.py）

| 规则 | 配置字段 | 默认值 |
|:---|:---|:---|
| 单次运行候选论文上限 | `max_candidates` | 20 |
| 进入 Reader 的精读上限 | `max_deep_read` | 8 |
| 引用扩展深度上限 | `citation_expand_depth` | 2 |
| Reviewer 打回后重写轮数上限 | `max_reviewer_rewrites` | 2 |
| M1 检索返回篇数 | `search_top_k` | 5 |
| 请求基础间隔（以数据源官方条款为准） | `request_interval_s` | 3.0 |
| 单请求重试上限 | `max_retries` | 3 |
| 单次运行时间预算（秒） | `run_budget_s` | 900 |
| 单次运行 token 预算 | `run_budget_tokens` | 200000 |

- 第三轮重写仍不通过：该结论降级为「证据不足」，保留在局限章节。
- 超预算：停止扩展，并在报告中说明截断位置。
- 环境变量 `PAPER_AGENT_<字段大写>` 可覆盖默认值，非法值直接报错。