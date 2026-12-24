# 评测摘要（eval_summary） v1.0.1

- 用例总数：25，通过：25
- 运行模式：**semantic** — All Reviewer verdicts in pair & end-to-end checks have semantic_checked=True; citation quality is scored against offline curated labels (independent of Reviewer).

## 核心指标（全部来自真实运行；成本/延迟/步数只统计端到端 run_survey）

| 指标 | 值 |
|:---|:---|
| paper_precision@k（冻结快照 top-k 精确率均值） | 0.6000 |
| paper_recall@k（冻结快照已知相关召回均值） | 1.0000 |
| extraction_precision（真实 extract_claims+门禁候选在候选标签上的精确率） | 0.3659 |
| extraction_recall（抽取候选对 36 条独立 gold 的同页同类型原句包含召回） | 0.3056 |
| citation_precision（端到端 run_survey 最终活跃结论在离线审阅标签上的支持率） | 0.9286 |
| coverage_score（最终活跃结论逐篇 gold 召回均值） | 0.2778 |
| hallucination_rate（=1−citation_precision，最终活跃结论不支持占比） | 0.0714 |
| avg_cost（端到端 run_survey 管线自身 LLM tokens 均值） | 45850.0000 |
| avg_latency（端到端 run_survey 墙钟延迟均值，秒） | 204.0000 |
| avg_steps（端到端 trace.jsonl 中 tool_call 记录数均值） | 27.0000 |

### 成本与召回拆分

- `avg_extraction_tokens`：0.0000（抽取补盲 token 均值）
- `avg_review_tokens`：45850.0000（Reviewer token 均值）
- `end_to_end_gold_recall`：0.2778（最终活跃结论对 36 条独立 gold 的 micro 召回）
- `unlabeled_candidates`：0（未在离线标签中登记的候选数，必须=0）

## Reviewer 独立释义对评测（12 supported + 6 overstated + 6 topic-mismatch，全部 text != quote）

| 指标 | 值 |
|:---|:---|
| TPR（supported 真阳率/敏感度） | 1.0000 |
| FPR（unsupported 假阳率/假接受率） | 0.0000 |
| 误拒率 FRR（1−TPR） | 0.0000 |
| Balanced Accuracy | 1.0000 |
| semantic_checked_rate | 1.0000 |
| 混淆计数 TP/FN/FP/TN | 12 / 0 / 0 / 12 |
| 固定门禁 | TPR ≥ 0.75 且 FPR ≤ 0.25（先于运行设定） |

## 五类用例分布与通过情况

| 类别 | 通过/总数 |
|:---|:---|
| topic_search | 6/6 |
| single_paper_read | 9/9 |
| multi_paper_compare | 5/5 |
| failure_handling | 3/3 |
| security_boundary | 2/2 |

## 标签来源与边界（诚实声明）

- 方法：P0 engineering audit: line-by-line AI-assisted review against normalized PDF page text; curated independently of Reviewer outputs.
- 局限：Small curated set (41 candidate labels, 36 independent gold quotes, 24 paraphrase pairs); not an external multi-annotator blind study.

## 失败聚类

无失败用例。
