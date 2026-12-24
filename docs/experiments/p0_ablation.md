# P0 公平消融与冷/热缓存基准报告

- 生成时间：2026-12-24T17:39:02；版本：`v1.0.1`；语义模型：`deepseek-v4-pro`
- 事先固定的指标公式、标签 rubric 与 H1–H3 假设见 `docs/plans/p0.md`（先于运行提交，commit `58c6b46`）。
- **结构公平不变量**（Reviewer 第 0 轮输入候选集合精确一致、`trace.jsonl` 工具步数等于 `res.steps`、分阶段 token 之和等于总 token）：**全部通过**。
- **LLM 语义完成度**（非选择性跳过的条目没有发生 `mechanical-only` 降级）：**全部完成**（H1–H3 是否评估：`true`）。

> **历史运行追溯（不影响下文完整结果）**：2026-12-24 首次运行压力多轮臂时，DeepSeek 账户曾发生 `HTTP 402` 余额耗尽降级（当时部分臂已按 `llm_complete` 规则标记未评估，原始汇总存档于 git commit `d006e6f`）。随后修正了 2 处压力 fixture `claim_type` 标签错字（记录于 `stress_claim_type_corrections`，`claim_id` 不变），充值恢复后用 `--arm stress__full_reviewer --arm stress__selective_reviewer --summarize` 重新实跑了这 2 个臂。当前压力池多轮结果全部来自这次新鲜完整运行（自然池 3 臂、`stress__gate_only` 与缓存基准沿用此前已完整验证且无降级的结果）。

## 1. 为什么废弃旧 M3「28 vs 3」的因果解释

旧 `scripts/experiment_m3.py` 的单 Agent 基线实际用 `SingleAgent.read_paper` 抽取了 **40 条全文规则候选**（`read_claims: 40`），但随后**丢弃了这 40 条结论**，改用 M1 `write_review` 只凭每篇摘要首句生成 **3 条摘要结论**送去 Reviewer，并拿它与 M3 臂的 28 条活跃结论对比。
因此“28 vs 3”衡量的是两个不同生成器产出的**句子数量差**，不是“单 Agent 抽不出全文证据”。此外：
- 旧基线 `steps=17` 是公式写死的常数，M3 的 `steps` 却是 `trace` 工具调用计数，分母口径不同。
- 旧 Reviewer 测试输入大量是 `text == quote` 的抽取句；在 M4 列感知解析修复前，M3 臂被降级的 12 条主要是双栏跨列拼接乱句——Reviewer 实质充当了**解析乱码过滤器**。
- 本报告用**同一候选流、同一 PDF、同一渲染器、只替换 Reviewer 策略**的方式做同池对照。

## 2. 三臂策略定义

| 策略 | 行为 | 语义 LLM 送审范围 |
|:---|:---|:---|
| `gate_only` | 只做页内 quote 可定位门禁，可定位即保留（`action=pass`），`semantic_checked=False` | 0（0 token） |
| `full_reviewer` | 默认 Reviewer 严格蕴含 + `claim_type` 类别检查 + 连贯性/代词检查 | 全部可定位候选 |
| `selective_reviewer` | 只把 `normalize(text) != normalize(quote)` 或 `confidence != "high"` 的候选送内部 Reviewer；高置信抽取式条目直接本地放行（`reviewer=ablation:selective-skip`、明示未跑 LLM） | 非抽取式或低置信子集 |

> 注：Reviewer 只打标签，图里的循环是**降级过滤 + 确定性重渲染**（`filter_rounds`），不改写文本。

## 3. 自然候选池（真实规则抽取，无注入）

候选池基线：共 41 条（15 条正例、26 条负例，离线候选标签精确率基线 = **0.3659**）；独立 gold 共 36 条，抽取阶段覆盖 **11/36（30.6%）**。评分完全基于离线标签，不用 Reviewer 自评。

| 策略 | LLM 完整性 | 最终活跃自然结论 | 自然活跃精确率 | 错留负例数 | 误杀正例候选数 | 抽取已覆盖 gold 丢失数 | 自然 gold 召回 micro | Reviewer tokens | trace 步数 | 墙钟延迟(s) |
|:---|:---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gate_only` | 完整 | 41 | 0.3659 (36.6%) | 26 | 0 | 0 | 0.3056 (30.6%) | 0 | 21 | 1.69 |
| `full_reviewer` | 完整 | 14 | 0.9286 (92.9%) | 1 | 2 | 1 | 0.2778 (27.8%) | 39980 | 27 | 169.34 |
| `selective_reviewer` | 完整 | 41 | 0.3659 (36.6%) | 26 | 0 | 0 | 0.3056 (30.6%) | 0 | 21 | 1.53 |

## 4. 压力诊断池（自然池 + 12 条标注注入样本）

注入构成：每篇 1 条 `overstated` + 1 条 `topic_mismatch`（合计 **6 条坏断言，`label=0`**），加 2 条 `supported_paraphrase`（合计 **6 条忠实释义，`label=1`**）。
12 条全部通过真实 `apply_gate` 入库（`text != quote`、`provenance=llm`，与自然 41 条无 ID 冲突）。`stress_precision` 指**12 条注入样本内部**的活跃正例率；`整体活跃精确率` 把自然池剩余负例也计入。

### 4.1 压力池三臂完整对照结果

| 策略 | LLM 完整性 | 坏断言放行数 / 6 | 忠实释义保留数 / 6 | 注入池 stress_precision | 整体活跃精确率 | Reviewer tokens | trace 步数 | 墙钟延迟(s) |
|:---|:---|---:|---:|---:|---:|---:|---:|
| `gate_only` | 完整 | 6 | 6 | 0.5000 (50.0%) | 0.3962 (39.6%) | 0 | 21 | 1.75 |
| `full_reviewer` | 完整 | 0 | 6 | 1.0000 (100.0%) | 0.9500 (95.0%) | 57386 | 27 | 208.17 |
| `selective_reviewer` | 完整 | 0 | 6 | 1.0000 (100.0%) | 0.4468 (44.7%) | 9657 | 24 | 29.30 |

### 4.2 压力池全量审第 0 轮单轮截面（53/53 全部 `semantic_checked=True`）

来自当前落盘的 `stress__full_reviewer` run 的第 0 轮（消耗 32565 Reviewer tokens；本 run 所有非跳过 verdict 均通过语义核验：`true`）：

| 指标 | 第 0 轮单轮审查后 | `gate_only` 对照（0 LLM） |
|:---|---:|---:|
| 注入坏断言残留（6 条：3 overstated + 3 topic-mismatch） | **0 / 6** | 6 / 6 |
| 注入忠实释义保留（6 条 supported_paraphrase） | **6 / 6** | 6 / 6 |
| 自然池候选保留 | 14 正 / 16 总（精确率 0.8750 (87.5%)） | 15 正 / 41 总（0.3659） |

> 注：本完整对照运行使用了已修正 `claim_type` 的标签（2 处修正：`stress-sub-04` method→metric、`stress-igm-04` method→limitation，已在 fixture `provenance` 与本报告 JSON 的 `stress_claim_type_corrections` 中留档）。


## 5. 事先固定的非平凡假设检验（未过也不改假设、不改标签；不完整则不强行判过/判不过）

| 假设 | 判据 | 实测 | 结论 |
|:---|:---|:---|:---|
| H1 | full_reviewer.injected_bad_kept < gate_only.injected_bad_kept | {"full_reviewer": 0, "gate_only": 6} | 通过 |
| H2 | selective_reviewer.review_tokens < full_reviewer.review_tokens | {"selective_reviewer": 9657, "full_reviewer": 57386} | 通过 |
| H3 | selective_reviewer.injected_bad_kept <= ceil(0.5*bad_stress_total) AND stress_precision >= gate_only.stress_precision | {"selective_bad_kept": 0, "cap": 3, "bad_stress_total": 6, "selective_stress_precision": 1.0, "gate_only_stress_precision": 0.5} | 通过 |

**三项假设全部成立标记：`true`**（`hypotheses_evaluated = true`）。

### 5.1 机制解读与业务权衡（只基于通过完整性校验的测量）

- **自然池 3 臂（完整、无降级）**：自然规则候选 41 条全部是 `text == quote` 且 `confidence='high'`，`selective_reviewer` 在自然池跳过全部 41 条（review_tokens = 0），表现与 `gate_only` 一致（保留 15 正 / 41 总，26 条类型误标全部留下，精确率 0.3659）。这说明 **`text != quote` 不是判断“语义错误风险”的有效代理指标**：正则把 `improve` 当 metric、把语料当 dataset 时，句子本身仍是逐字可定位的高置信句。
- **全量 Reviewer 在自然池的真实收益与代价**：`full_reviewer` 把自然精确率从 0.3659 提升到 0.9286（13 正 / 14 总），剔除 25/26 负例；代价是误杀 2 条正例候选、丢失 1 个已覆盖 gold，消耗 39980 Reviewer tokens（抽取补盲 0 token），墙钟 169.3s，trace 实测 27 步。
- **压力池 token 经济性对比**：压力注入的 12 条均 `text != quote` 或低置信，全部会被 `selective_reviewer` 送审；它省下的是对 41 条自然抽取句的复审。实测 `selective` Reviewer tokens = **9657**（`filter_rounds=1`，墙钟 29.3s），`full_reviewer` = **57386**（`filter_rounds=2`，墙钟 208.2s）——`selective` 比 `full` 少消耗 **83.2%** 的 Reviewer tokens（绝对节省 47729 tokens），（`gate_only` 虽然恒为 0 token，但注入坏断言全部放行，即 6/6）
- **压力池质量与误杀边界**：`gate_only` 放行坏断言 6/6、保留忠实释义 6/6（注入池精确率 0.5000 (50.0%)）；`full_reviewer` 放行坏断言 **0/6**、保留释义 **6/6**（精确率 1.0000 (100.0%)）；`selective` 放行坏断言 **0/6**、保留释义 **6/6**（精确率 1.0000 (100.0%)）。
- **为什么 `stress_precision` 和 `整体活跃精确率` 必须分开看**：`selective` 主动放过了 41 条自然抽取句（其中 26 条是离线标签负例），因此压力池 `selective` 的整体活跃精确率只有 **0.4468 (44.7%)**，而 `full_reviewer` 为 **0.9500 (95.0%)**。选择性送审在“非抽取式注入子集”上表现好，并不代表它能替代自然抽取句上的语义审查。这直接指导下一步：选择性送审的触发条件应改为“非抽取式 **或** 命中弱规则模式/低规则置信度”。
- **关于 H3 的如实判定**：`H3` 判据为坏断言放行 ≤ ⌈0.5×6⌉ = 3 且注入池 `stress_precision` ≥ `gate_only` 的 0.5000 (50.0%)；实测 `selective` 残留坏断言 0 条、注入池精确率 1.0000 (100.0%)（子条件：{"bad_kept_within_half_cap": true, "stress_precision_ge_gate_only": true}），结论 **通过**。按事先约定，无论通过与否都不改标签、不改阈值。

## 6. 冷 / 热 PDF 缓存基准（机械 Reviewer 隔离 LLM 变量，协议完整通过）

- 协议：Fresh empty PDF cache for 1 cold run, then 3 warm runs each with a fresh PdfDownloader instance reading the same on-disk URL index; mechanical Reviewer (LLM disabled) isolates download/parse/pipeline cost; HTTP counted via custom httpx transport.
- 样本限制：**n=1 cold sample (exploratory, network-speed dependent); warm n=3.** 协议校验（冷运行确有 HTTP 请求且 0 缓存命中；3 次暖运行均 3/3 命中且 **HTTP 请求数 = 0**、Reviewer token = 0）：`true`。

| 运行 | 端到端延迟(s) | HTTP 请求数 | download 缓存命中 | download 单次耗时(ms) | trace 步数 | Reviewer token |
|:---|---:|---:|---:|:---|---:|---:|
| 冷运行（全新缓存目录） | 10.42 | 3 | 0/3 | [3175.91, 3158.46, 2305.29] | 21 | 0 |
| 暖运行 1（新实例重读磁盘索引） | 1.67 | 0 | 3/3 | [0.66, 0.55, 0.32] | 21 | 0 |
| 暖运行 2（新实例重读磁盘索引） | 1.78 | 0 | 3/3 | [0.47, 0.66, 0.96] | 21 | 0 |
| 暖运行 3（新实例重读磁盘索引） | 1.56 | 0 | 3/3 | [0.28, 0.45, 0.27] | 21 | 0 |

- 冷延迟 **10.42s**；暖延迟 min/median/max = **1.56 / 1.67 / 1.78s**；冷/暖中位数倍率 = **6.24x**。
- 限制：暖缓存只省去**PDF 网络下载**环节（主要节省 arXiv 3s/次礼貌间隔与传输时间）；PDF 解析、规则抽取、门禁、SQLite 写入与 trace 仍真实执行（所以暖延迟不为零）。缓存按 URL→SHA 索引，无 TTL/ETag 失效机制。

## 7. 可复算路径

- 结果汇总 JSON（随仓库提交）：`docs/experiments/p0_ablation_results.json`
- 离线标签与压力样本定义（含 `claim_type` 修正记录）：`evals/fixtures/curated_labels.json`
- 复现全部命令（在 DeepSeek API 余额充足时）：
  - `uv run python scripts/experiment_ablation.py --all --cache-benchmark --summarize`
  - 仅补跑未完成臂：`uv run python scripts/experiment_ablation.py --arm stress__full_reviewer --arm stress__selective_reviewer --summarize`
- 离线重新生成报告（不调用 LLM，仅重算本地 `review_report.jsonl` / `trace.jsonl`）：`uv run python scripts/experiment_ablation.py --summarize`
