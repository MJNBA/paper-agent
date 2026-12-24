# M4 模型优化复测：deepseek-flash → deepseek-v4-pro

> **P0 口径更正提示（v1.0.1）**：下文 `citation_precision=1.0 (40/40)` 与 `降级 12→0` 的输入主要是规则 `text=quote` 句，Reviewer 只做逐字一致性核对就能通过，不能证明语义判断精度；基线列复用了旧 `experiment_m3.py` 的摘要首句 3 条结论（见 [m3_compare.md](m3_compare.md) 顶部作废声明）。此外 `steps`（19/22）来自旧脚本计数/公式，不是 `trace.jsonl` 实测。下文数据揭示了一个**真实且重要**的产品信号：当输入全是高置信抽取句时，全量语义 Reviewer **0 拦截却消耗约 20,795 token**（v4-pro 复测）——这正是 P0 设计“选择性送审（`selective_reviewer`）”对照的动机。有效消融见 [p0_ablation.md](p0_ablation.md)。

- 日期：2026-12-24
- 背景：M3 发现 deepseek-flash 为混合推理模型，推理 token 挤占输出致大批量空回复。用户确认 M4 评估切换通用模型。
- 接口实测可用模型：仅 `deepseek-flash` 与 `deepseek-v4-pro`（无纯非推理模型）。

## 1. 隔离微探针（同 Reviewer 任务，2 条结论，max_tokens=2000，temp=0）

| 模型 | 延迟 | completion | 其中 reasoning | total | JSON 合法 |
|---|---|---|---|---|---|
| deepseek-flash | 4.4s | 309 | 224 | 500 | ✓ |
| deepseek-v4-pro | 3.3s | 222 | 130 | 464 | ✓ |

结论：v4-pro **更快、更省**，但**仍消耗推理 token**（130），并非"通用模型不推理"。切换可缓解挤占、不能根除；根除靠 M3 已落地的分批≤6 + max_tokens 8000 + 失败降级机械-only。

## 2. M3 协议全量复测（M4 默认栈：v4-pro + 列感知解析）

同 query「graph retrieval augmented generation」、同 3 篇（2502.01113 / 2410.20724 / 2602.07525），判分协议不变。

| 指标 | M3（flash + sort=True） | M4（v4-pro + 列感知） |
|---|---|---|
| citation_precision | 1.0（28/28） | **1.0（40/40）≥ 基线 1.0** |
| 降级「证据不足」 | 12 | **0** |
| 臂 tokens | 18791 | 20795 |
| 延迟（墙钟） | 45.78s | 168.4s |
| steps | 22 | 19 |
| pass | True | True |

原始报告：`outputs/acceptance/m3_experiment_20261224-001202/report.json`（gitignored，可复现）。

## 3. 诚实解读（含混淆变量声明）

1. **降级 12→0 归因于列感知解析，而非模型**：M4 同时切换了模型与解析。双栏列感知解析根治了跨列拼接伪句（M3 的 12 条降级来源），Reviewer 不再需要降级坏证据；候选 40 条全部可定位且语义支持。这是列感知解析的真实收益验证。
2. **模型切换无精度回归**：v4-pro 下 citation_precision 仍 1.0 ≥ 基线，分批/降级机制兼容；微探针显示单次调用更快更省。
3. **成本/延迟不可直接横比**：M4 候选数（40）与 M3（28）不同（解析改变），且本次运行含 PDF 下载耗时（168s），故 tokens/延迟差异混淆了模型与解析/网络因素，不作为"模型更贵"的结论。模型层面的成本比较以隔离微探针为准（v4-pro 更省）。
4. **决策**：默认模型切 `deepseek-v4-pro`（单次更快更省、无精度回归）；`deepseek-flash` 保留为 `PAPER_AGENT_MODEL` 可选回退。

## 4. 复现

```bash
uv run python scripts/experiment_m3.py   # 读取 .env 的 PAPER_AGENT_MODEL（默认 v4-pro）
```