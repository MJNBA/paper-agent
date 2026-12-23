# 评测摘要（eval_summary） v0.4.0

- 用例总数：25，通过：25
- 引用判分口径：**semantic**（semantic=LLM 语义判定；mechanical=机械可定位下界，无 Key 降级）

## 七指标

| 指标 | 值 |
|:---|:---|
| paper_relevance@k | 0.6 |
| citation_precision | 1.0 |
| coverage_score | 0.8 |
| hallucination_rate | 0.0 |
| avg_cost | 181.28 |
| avg_latency | 1.2944 |
| avg_steps | 1.4 |

## 五类用例分布

| 类别 | 条数 |
|:---|:---|
| topic_search | 6 |
| single_paper_read | 10 |
| multi_paper_compare | 4 |
| failure_handling | 3 |
| security_boundary | 2 |

## 失败聚类

无失败用例。

## 改进项

- 当前全集通过；持续扩充边界/失败类用例以暴露新失败模式。
