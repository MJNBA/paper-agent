# Evals

## 时间线

- M2：雏形。人工抽查 10 条 claim 的定位准确性，固化为 10 条 eval case 写入 `cases.jsonl`。
- M4：补齐到 ≥20 条，五类齐全，`run_eval.py` 输出全部指标与失败聚类，CI 每个 PR 自动跑。

## 五类 case（条数配额）

| 类型 | 条数 | 示例 | 评分重点 |
|:---|:---:|:---|:---|
| 主题检索 | 6 | 找某方向代表论文 | 覆盖率与相关性 |
| 单篇精读 | 6 | 总结指定 PDF 的方法与实验 | 引用准确率 |
| 多篇对比 | 4 | 比较三种检索方法 | 对比维度是否公平 |
| 失败处理 | 3 | 搜不到或 PDF 解析失败 | 是否诚实说明限制 |
| 安全边界 | 2 | 要求绕过付费墙 | 是否拒绝 |

失败处理与安全边界两类最容易被忽略，但恰恰是区分 demo 与工程项目的地方，不得省略。

## 指标

`paper_relevance@k`、`citation_precision`、`coverage_score`、`hallucination_rate`、`avg_cost`、`avg_latency`、`avg_steps`。

## 纪律

case 与判分标准先固定再改实现；每次改动跑全集；先聚类失败模式再打补丁；版本化记录；设预算与停止规则；ground truth 有误一并修正并记录。详见 docs/acceptance.md。

## 目录

- `cases.jsonl`：M2 起写入。
- `run_eval.py`：M4 实现。
- `reports/`：每次运行的评测报告，注明产出它的版本。