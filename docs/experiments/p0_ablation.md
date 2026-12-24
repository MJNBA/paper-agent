# P0 公平消融与冷/热缓存基准报告

- 生成时间：2026-12-24T17:04:09；版本：`v1.0.1`；语义模型：`deepseek-v4-pro`
- 事先固定的指标公式、标签 rubric 与 H1–H3 假设见 `docs/plans/p0.md`（先于运行提交，commit `58c6b46`）。
- **结构公平不变量**（Reviewer 第 0 轮输入候选集合精确一致、`trace.jsonl` 工具步数等于 `res.steps`、分阶段 token 之和等于总 token）：**全部通过**。
- **LLM 语义完成度**（非选择性跳过的条目没有发生 `mechanical-only` 降级）：**部分臂因 DeepSeek HTTP 402 余额不足未完成**（H1–H3 是否评估：`false`）。

> **⚠️ 本次运行的真实中断事实（必须阅读）**
> 运行在压力池 `stress__full_reviewer` **第 0 轮全部 53 条完成语义核验之后**，DeepSeek API 账户余额耗尽（`HTTP 402 insufficient_balance_error`，实测确认），触发程序按设计的安全降级：`Reviewer` 返回 `mechanical-only pass` 并显式标记 `semantic_checked=False`。
> - `stress__full_reviewer` 第 1 轮 22 条全部走机械兜底留在活跃集（非选择性降级的 verdict 数 = 22），导致多轮最终指标失真（不能把没审成的条目算作 Reviewer 放行）。
> - `stress__selective_reviewer` 正确识别出 12 条非抽取式压力项送交 LLM（分 3 次 API 尝试），**3 次全部返回 402** → 全部回退 `mechanical-only pass`（0 次成功调用、0 token），41 条自然项按策略本地跳过 → 表面上出现 `review_tokens=0`、`bad_kept=6`。**这不是选择性策略的效果，是 API 欠费 0 成功调用的产物。**
> - **处理纪律**：业务系统降级是鲁棒性优点，但实验汇总器若把降级臂当正常策略对比，就会得出假的“0 token 完美策略”。本脚本现已把 `llm_complete`（非选择性跳过的 `semantic_checked=False` 计数为 0）作为假设评估的硬前提：**受降级污染的臂只作故障留痕，H1–H3 标记为“未评估”（`passed=null`），既不判过也不判不过**，绝不通过改标签或降阈值伪造结论。
>
> **补跑命令（充值恢复 API 余额后执行，只重跑受污染的 2 个臂，自然池 3 臂 + `stress__gate_only` + 缓存基准已完整可复用）**：
> ```bash
> uv run python scripts/experiment_ablation.py --arm stress__full_reviewer --arm stress__selective_reviewer --summarize
> ```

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

### 4.1 已完成的压力池对照臂（只有完整跑完语义审查的臂可做策略结论）

| 策略 | LLM 完整性 | 坏断言放行数 / 6 | 忠实释义保留数 / 6 | 注入池 stress_precision | 整体活跃精确率 | Reviewer tokens | trace 步数 | 墙钟延迟(s) |
|:---|:---|---:|---:|---:|---:|---:|---:|
| `gate_only` | 完整 | 6 | 6 | 0.5000 (50.0%) | 0.3962 (39.6%) | 0 | 21 | 1.75 |

### 4.2 受 402 降级污染的臂（故障留痕，**不作为策略效果排名**）

| 臂 | 第 0 轮输入数 | 非选择性跳过的未核验 verdict 数 | 程序记录 review_tokens | 表面残留坏断言 | 表面自然精确率 | 为什么这些数字不能解释为策略效果 |
|:---|---:|---:|---:|---:|---:|:---|
| `stress__full_reviewer` | 53 | 22 | 38114 | 0 | 0.8333 (83.3%) | 第 1 轮 22 条因 402 全部回退 mechanical-only pass 留在活跃集 |
| `stress__selective_reviewer` | 53 | 12 | 0 | 6 | 0.3659 (36.6%) | 第 0 轮 12 条送审全部返回 402，回退 mechanical-only pass；0 token 是 0 次成功 API 调用所致 |

### 4.3 干净的压力池第 0 轮单轮截面（53/53 全部 `semantic_checked=True`，不受第 1 轮 402 影响）

来自 `stress__full_reviewer` 第 0 轮（LLM 调用 10/10 成功，消耗 38114 tokens）：

| 指标 | 第 0 轮单轮审查后 | `gate_only` 对照（0 LLM） |
|:---|---:|---:|
| 注入坏断言残留（6 条：3 overstated + 3 topic-mismatch） | **0 / 6** | 6 / 6 |
| 注入忠实释义保留（6 条 supported_paraphrase） | **4 / 6**（另 2 条因历史 fixture `claim_type` 标签错字被判类别不符，详见下注） | 6 / 6 |
| 自然池候选保留 | 15 正 / 18 总（精确率 0.8333 (83.3%)） | 15 正 / 41 总（0.3659） |

> **标签修正披露**：该历史第 0 轮中，2 条忠实释义（`stress-sub-04` 标成 `method` 但句子讲实验增益，`stress-igm-04` 标成 `method` 但句子讲评估局限）被 Reviewer 判“内容支持但 `claim_type` 不符”而 `revise`——这恰好验证了 Reviewer 的类别检查有效，同时暴露了 fixture 的 2 处 `claim_type` 标注错字。依据 `docs/acceptance.md` 规则 6，已将 fixture 中这两处 `claim_type` 修正为 `metric`/`limitation`（`claim_id` 只哈希 `paper_id+quote` 故 ID 不变，12 条门禁复验 100% 通过，修正记录写入 fixture `provenance`）。**历史第 0 轮 verdict 原样保留未篡改**；修正后的全 6 臂多轮对照仍需充值后重跑上方 2 个臂再下结论。

## 5. 事先固定的非平凡假设检验（未过也不改假设、不改标签；不完整则不强行判过/判不过）

| 假设 | 判据 | 实测 | 结论 |
|:---|:---|:---|:---|
| H1 | full_reviewer.injected_bad_kept < gate_only.injected_bad_kept | 未计算（输入臂含降级兜底，不可比） | **未评估（`passed=null`，因 402 降级污染拒绝判过/判不过）** |
| H2 | selective_reviewer.review_tokens < full_reviewer.review_tokens | 未计算（输入臂含降级兜底，不可比） | **未评估（`passed=null`，因 402 降级污染拒绝判过/判不过）** |
| H3 | selective_reviewer.injected_bad_kept <= ceil(0.5*bad_stress_total) AND stress_precision >= gate_only.stress_precision | 未计算（输入臂含降级兜底，不可比） | **未评估（`passed=null`，因 402 降级污染拒绝判过/判不过）** |

**三项假设全部成立标记：`null（未评估，非通过也非失败）`**（`hypotheses_evaluated = false`）。

### 5.1 已证实的机制解读（只基于完整臂与干净截面）

- **自然池 3 臂（均完整、无降级污染）**：自然规则候选 41 条全部是 `text == quote` 且 `confidence='high'`，`selective_reviewer` 在自然池跳过全部 41 条（review_tokens = 0），表现与 `gate_only` 完全一致（保留 15 正 / 41 总，26 条类型误标全部留下，精确率 0.3659）。这说明 **`text != quote` 不能当作“需要语义复核”的充分条件**：正则把 `improve` 当 metric、把语料当 dataset 时，句子本身仍是逐字可定位的高置信句。
- **全量 Reviewer 在自然池的真实收益与代价**：`full_reviewer` 把自然精确率从 0.3659 提升到 0.9286（13 正 / 14 总），剔除 25/26 负例；代价是误杀 2 条正例候选、丢失 1 个已覆盖 gold，消耗 39980 Reviewer tokens（全在 Reviewer，抽取补盲 0 token），墙钟 169.3s，trace 实测 27 步。
- **多轮复审的边际效应与模型边界波动**：自然池全量审第 0 轮后保留 14 正 / 16 总（精确率 0.875），第 1 轮再滤后收敛到 13 正 / 14 总（0.9286），第 2 轮 0 新增 flag；2 条正例误杀中 1 条发生在第 0 轮、1 条发生在第 1 轮复审。另观察到自然池两次独立全量 run 最终活跃集相同（13 正 / 1 负），但中间轮 token 为 39,980 与 45,850（temperature=0 下模型对边缘条目的输出仍有波动）。
- **压力池第 0 轮单轮截面（53/53 全语义核验，不受第 1 轮 402 影响）**：单轮语义审查拦掉全部 **6/6** 条注入坏断言（残留 0/6，而 `gate_only` 残留 6/6），对比 `gate_only` 的注入池精确率 0.50 提升到第 0 轮后注入项零坏例（第 0 轮保留 4/6 条忠实释义；未保留的 2 条均因 fixture 中 `claim_type` 标签写成了 `method` 而句子实为 `metric`/`limitation`，非内容不支持——该标签错别字已修正并留档，历史 run 结果未篡改）。该轮次 Reviewer token（同时审自然 41 + 压力 12 共 53 条）为 38114。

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
