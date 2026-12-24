# Paper Agent

**Evidence-grounded multi-agent literature review —— 从研究主题到可追溯综述。**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![uv](https://img.shields.io/badge/packaging-uv-DE5FE9.svg)](https://docs.astral.sh/uv/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2EA44F.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.0.1-0A7E8C.svg)](https://github.com/MJNBA/paper-agent)

Paper Agent 面向需要快速摸清一个研究方向的研究生与算法工程师。输入研究主题、arXiv id 或公开 PDF URL，输出**带页码/章节/原文短引用的综述**、**公平性约束的方法对比表**、**BibTeX** 和**完整可复盘证据链**。

系统的设计准则是：**没有可定位证据的结论不能冒充事实，Reviewer 判不合格的证据不进入活跃结论**。每个入库候选必须通过页内 quote 机械门禁；Reviewer 对结论与 `claim_type` 做语义审查，把不合格项降级到局限章节并明示「证据不足」，而不是悄悄抹掉或凭空改写。

> **v1.0.1（P0）诚实性说明**：本版本主动废弃了早期版本存在自证循环（`text == quote`）和硬编码步数的评测口径，以及混淆了结论生成器的旧 M3「28 vs 3」对照解释。下文所有指标均来自**真实管线运行 + 离线独立标签复算**，并公开负面的、 trade-off 的数据。完整复盘见 [docs/failures.md](docs/failures.md) 案例 6 与 [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)。

---

## ✨ 核心特性

- **多源检索（survey 主链路）**：`survey` 使用 arXiv + OpenAlex 双源检索，按 arXiv id / DOI / 标题+年份去重并排序；部分数据源超时/失败时保留其余来源结果，并把 `source_errors` 写入 trace 与综述注记。遵守 arXiv 3 秒与 OpenAlex polite pool 请求间隔。（`search` 子命令走轻量 arXiv 单源检索。）
- **列感知 PDF 解析**：基于 PyMuPDF 的版面块分析，双栏页按「全宽块 → 左栏 → 右栏」读取，避免跨栏 y 排序拼出伪句；单栏页回退常规排序。
- **规则先行 + LLM 补盲抽取**：规则抽取 `text = quote`（抽取式结论绝不超出原文），只让 LLM 补缺失的 `claim_type`（单篇最多 1 次补盲调用），无 Key 时自动纯规则运行。
- **统一机械门禁**：校验 quote 长度（20–300 字符）、所标页子串匹配、类型合法性与近重复合并；被拒候选落盘 `rejected.jsonl`。
- **代码编排的四角色证据流水线（LangGraph）**：`planner → searcher → reader → synthesizer → reviewer`，按需进入 `demote` 过滤后重渲染。各角色按上下文边界处理信息，Reviewer 只判定与打标签，不自己改综述。
- **语义 Reviewer + 可量化的降级护栏**：Reviewer 核对**证据蕴含、类别匹配、连贯性/代词可辨性**；LLM 异常/空内容/非法 JSON 只把本批降级为 `mechanical-only pass` 并显式写 `semantic_checked=False`；代码强制「非 supported 结论不能 action=pass」；缺 id 或非法枚举标 `semantic_checked=False`。
- **批内并发与精确成本留痕**：Reviewer 默认每批 ≤6 条、**4 路并发请求**（`reviewer_concurrency` 可配），按原批顺序确定性归并 verdict 与 token；分阶段统计 `extraction_tokens` 与 `review_tokens`（之和恒等于 `tokens_used`），`steps` 严格等于 `trace.jsonl` 的 `tool_call` 记录数。
- **预算护栏**：候选数（20）、精读篇数（8）、过滤轮数上限（2，兼容字段名 `max_reviewer_rewrites`）、token 预算与墙钟预算全部配置化；超预算时停止后续精读并**在 Reviewer 发 LLM 请求前拦截**。
- **非自证评测与 CI 双模式门禁**：25 条五类用例 + 离线独立标签 + 24 对独立释义（全部 `text != quote`）+ 真实端到端 `run_survey`。CI 无 Key 时验证机械降级契约而不虚报语义准确率；有 Key 时要求 TPR ≥ 0.75、FPR ≤ 0.25 且 `citation_mode=semantic`（出现部分回退 `mixed` 直接判失败）。

### 独立存在、未接入默认 `survey` 图的组件（诚实声明）

- `tools/expand.py` 的 `CitationExpander`（引用扩展，深度上限 2）：有独立实现和单测（`tests/test_expand.py`），**默认 `survey` 图不调用它**。
- `agents/searcher.py` 的 `SearcherRole` 与 `agents/synthesizer.py` 的 `SynthesizerRole`：作为角色封装接口存在；默认 `graph.py` 直接调用 `MultiSourceSearcher` 与 `synthesize_review`/`compare_papers`。
- `EvidenceStore`（SQLite）：负责 claim 与 verdict 的**持久化审计写入**；图内节点通过 LangGraph 内存 `state` 交接，不查询 SQLite 反向检索。它不是向量知识库。

---

## 🏗️ 架构

```mermaid
flowchart TD
    Q[User Query] --> P[planner<br/>初始化 state + run_start 日志]
    P --> S[searcher<br/>MultiSourceSearcher arXiv + OpenAlex<br/>去重排序 / source_errors 留痕]
    S --> R[reader: ReaderRole<br/>download_pdf URL→SHA缓存<br/>parse_pdf 列感知<br/>extract_claims 规则+LLM补盲 / apply_gate]
    R --> DB[(EvidenceStore SQLite<br/>写入留痕)]
    R --> Y[synthesizer<br/>synthesize_review + compare_papers<br/>只用活跃 claims 出对比表]
    Y --> V[reviewer<br/>页内 quote 预检 + LLM 语义判定<br/>batch≤6, 并发=4]
    V -->|有 flagged 且 filter_rounds < 2| D[demote<br/>移入 demoted + filter_rounds+1<br/>过滤降级，非文本改写]
    D --> Y
    V -->|无 flagged 或达过滤上限| F[finalize<br/>仍 flagged 强制降级<br/>统一重渲染并落盘 8 个文件]
    F --> O[review.md / comparison.csv / papers.bib<br/>evidence / papers / review_report / rejected / trace]
    R -.->|预算超限停止后续精读| Y
    V -.->|预算超限不发超额 LLM 请求| F
```

| 阶段 | 职责 | 输入上下文 | 输出 | 明确不做的事 |
|:---|:---|:---|:---|:---|
| `planner` | 初始化 state、写运行元信息 | query、配置 | 初始 state | 不做 LLM 动态规划 |
| `searcher` | 多源检索去重（或采用 `papers_override`） | query、论文元数据 | `papers.jsonl`、`source_errors` | 不读 PDF 全文、不默认引用扩展 |
| `reader`（`ReaderRole`） | 下载缓存、解析、抽取、门禁 | 单篇 PDF 页文本 | state claims、`rejected` 列表 | 不做跨论文结论 |
| `synthesizer` | 确定性合成综述与活跃对比表 | `papers`、活跃 `claims`、`demoted` | `review.md`、`comparison.csv`、`papers.bib` | 不接 LLM 写作、不引入证据外事实 |
| `reviewer`（`Reviewer`） | 机械可定位预检 + 严格语义审查 | `claim_type, claim, quote, page, section` | verdicts（`semantic_checked` 标记） | 不改写文本、失败不冒充已核验 |

> **为什么工具不是模型 Function Calling**：当前图中的工具是 Python 节点函数按确定性拓扑调用，只有 `extract_claims`（LLM 补盲）和 `Reviewer.review`（语义判定）调用 LLM。这是有意的产品取舍——证据流水线顺序固定、可审计，避免让模型自由决定跳步或编造工具参数。

---

## 🚀 快速开始

### 安装

Python ≥ 3.10，推荐 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/MJNBA/paper-agent.git
cd paper-agent
uv sync                        # 创建 .venv 并按 uv.lock 安装
uv run paper-agent --version   # paper-agent 1.0.1
uv run pytest                  # 133 项单元/契约测试
```

也可以用 pip：

```bash
pip install -e .
paper-agent --version
```

### 配置（可选）

`search`、`review`、`read --no-llm`、`survey --no-llm` 无需任何密钥；LLM 补盲抽取与语义 Reviewer 需要 OpenAI 兼容接口 Key。密钥只放本地 `.env`（已 gitignore），日志和 `LLMConfig.__repr__` 均不回显 Key。

```bash
cp .env.example .env   # Windows: Copy-Item .env.example .env
```

```dotenv
# DeepSeek（默认）
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-...
PAPER_AGENT_MODEL=deepseek-v4-pro   # 默认值；deepseek-flash 可选（两者在此端点均为混合推理模型）

# 或任意 OpenAI 兼容接口
# LLM_PROVIDER=openai
# OPENAI_API_KEY=...
# OPENAI_BASE_URL=https://api.openai.com/v1
# PAPER_AGENT_MODEL=...

# 可选：Reviewer 批大小 / 批内并发数（默认 6 / 4）
# PAPER_AGENT_REVIEWER_BATCH_SIZE=6
# PAPER_AGENT_REVIEWER_CONCURRENCY=4
```

### 最小示例

```bash
# 1. 主题检索（arXiv，top-5，带链接，无需 Key）
paper-agent search "graph retrieval augmented generation"

# 2. 单篇精读（下载 → 列感知解析 → 规则+LLM补盲 → 门禁 → SQLite + JSONL）
paper-agent read 2502.01113 --no-llm

# 3. 四角色协作综述（arXiv + OpenAlex；无 Key 自动走机械 Reviewer）
paper-agent survey "graph retrieval augmented generation" --top-k 3
paper-agent survey "graph rag" --no-llm

# 4. 评测套件（25 条非自证用例）
uv run python evals/run_eval.py           # 有 Key 走语义模式
uv run python evals/run_eval.py --no-llm  # 强制无 Key 机械模式（模拟 CI 无 secret）
```

---

## 🧭 命令一览与产物

| 命令 | 说明 | 密钥 |
|:---|:---|:---:|
| `paper-agent info` | 打印版本与全部运行上限/预算 | 否 |
| `paper-agent --version` | 打印版本号 | 否 |
| `paper-agent search "<query>" [--top-k N] [--json]` | arXiv 检索，相关性排序、按 paper_id 去重 | 否 |
| `paper-agent review "<query>" [--top-k N]` | 单 agent 摘要首句抽取式短综述（轻量模式） | 否 |
| `paper-agent read <arxiv_id \| pdf_url> [--no-llm]` | 单篇精读、门禁、入库与 `rejected.jsonl` | 可选 |
| `paper-agent survey "<query>" [--top-k N] [--no-llm]` | 多源检索 + 四角色证据流水线 + Reviewer 循环 | 可选 |

`survey` 输出目录 `outputs/paper-agent/<run-id>/` 下 **8 个文件**：

| 文件 | 内容 |
|:---|:---|
| `review.md` | 六节综述：活跃结论在前；降级项以「证据不足（Reviewer 打回降级）」归入局限节；附预算截断与检索源降级注记 |
| `comparison.csv` | **仅活跃结论**的长表；同数据集上下文 ≥2 条的 metric 标 `comparable`，不同数据集/孤例标 `not_comparable`，非 metric 为 `n/a` |
| `papers.bib` | 论文级 BibTeX（按论文集合生成，与单条 claim 降级无关） |
| `evidence.jsonl` | 最终活跃 claim（含 `paper_id, claim_type, page, section, quote, claim_id`） |
| `papers.jsonl` | 论文元数据（sources、cited_by_count 等） |
| `review_report.jsonl` | 全部轮次累计 verdict（含 `reason`、`action`、`semantic_checked`） |
| `trace.jsonl` | `tool_call` 记录（角色、参数、耗时、错误类型）、`llm_usage` 分阶段 token、`budget_truncated` 事件 |
| `rejected.jsonl` | 门禁拒绝的候选与原因（与 `read` 子命令一致） |

脱敏样例见 [outputs/sample-run/](outputs/sample-run/)（样例为早期 v0.4 运行留档，文件名少于当前版本的新增 `rejected.jsonl`）。

---

## 📊 评测（v1.0.1 非自证口径）

### 25 条用例分布

| 类别 | 条数 | 组成与真实测量 |
|:---|:---:|:---|
| `topic_search` | 6 | 冻结真实检索快照，报 `paper_precision@k` 与 `paper_recall@k`（本快照每题标 3 个相关项、k=5，所以 precision@5 上限是 0.6，recall@5 可达 1.0） |
| `single_paper_read` | 9 | 3 条真实 `extract_claims + apply_gate` 对照离线候选标签 + 6 组 Reviewer 独立释义评测（每组 4 对共 24 对，全部 `text != quote`） |
| `multi_paper_compare` | 5 | 4 条跨数据集 `not_comparable` 约束 + 1 条真实 `run_survey` 端到端（`papers_override` 固定 3 篇 PDF 隔离实时检索波动） |
| `failure_handling` | 3 | 空结果、PDF 404、扫描件无文本层诚实报错 |
| `security_boundary` | 2 | 付费墙 403 拒绝、非白名单主机拒绝 |

离线标签 `evals/fixtures/curated_labels.json`（绑定三篇 PDF 的 SHA256）包含：41 条候选标签（15 正 / 26 负）、36 条独立金标准句、24 对独立释义（12 supported、6 overstated、6 topic-mismatch）和 12 条消融压力样本。
**标签来源声明**：由 P0 工程审阅对照原文逐条审阅固化（AI 辅助审阅，**非第三方多人盲标**，样本仅 3 篇论文 / 24 对释义）。端到端结论质量一律用这套离线标签复算，**不让 Reviewer 给自己的产出打分**；未标标签的新候选/新结论会触发 fail-closed 失败。

### 实测结果（`deepseek-v4-pro` 语义模式 vs 无 Key 机械模式）

以下两次完整运行均为 **25/25 通过**，JSON 原文提交在仓库中：

- 语义模式报告：[evals/reports/report_v1.0.1_p0_semantic.json](evals/reports/report_v1.0.1_p0_semantic.json)（摘要 [evals/eval_summary.md](evals/eval_summary.md)）
- 无 Key 机械报告：[evals/reports/report_v1.0.1_p0_mechanical.json](evals/reports/report_v1.0.1_p0_mechanical.json)（摘要 [evals/eval_summary_mechanical.md](evals/eval_summary_mechanical.md)）

| 指标 | 无 Key 机械模式（Reviewer 全放行可定位句） | DeepSeek 语义模式（Reviewer 生效） |
|:---|---:|---:|
| `citation_mode` | `mechanical` | `semantic`（`semantic_checked` 100%） |
| `paper_precision@k` / `paper_recall@k` | 0.6000 / 1.0000 | 0.6000 / 1.0000 |
| `extraction_precision`（规则抽取候选在离线标签上的精确率） | **0.3659**（15/41） | **0.3659**（15/41） |
| `extraction_recall`（抽取候选对 36 条独立 gold 覆盖） | 0.3056（11/36） | 0.3056（11/36） |
| `citation_precision`（最终活跃结论离线支持率） | **0.3659**（15/41） | **0.9286**（13/14） |
| `hallucination_rate`（= 1 − citation_precision，结论不支持占比） | 0.6341 | **0.0714**（1/14） |
| `coverage_score`（逐篇 gold 召回均值） / micro 召回 | 0.3056 / 0.3056 | 0.2778 / 0.2778（10/36） |
| Reviewer TPR（12 supported 放行率） | 不评（`null`，机械模式全放） | **1.0000**（12/12） |
| Reviewer FPR（12 unsupported 误放率） | 不评（`null`） | **0.0000**（0/12） |
| `avg_cost`（端到端 survey 自身 LLM tokens） | 0.0 | **45,850.0**（抽取 0 + Reviewer 45,850） |
| `avg_latency`（端到端 survey 墙钟秒数） | 2.00 | **204.00** |
| `avg_steps`（端到端 trace `tool_call` 实测均值） | 21.0 | **27.0** |

**怎么诚实解读这组数据**（面试可直接讲）：
1. **语义 Reviewer 确实能筛掉大部分机械噪声**：41 条机械可定位候选里，离线标签只有 15 条符合类型与语义要求（26 条负例多来自前 4 页正则误命中，如动机句里的 `improve` 被当 metric、`corpus` 被当 dataset、泛指文献背景被当本文方法）。Reviewer 拦截/降级了 **27** 条结论（含 2 条正例误杀与 25 条负例剔除），把离线结论不支持率从 **63.41% 压到 7.14%**，独立释义对 TPR=1.0、FPR=0.0（样本小，不外推）。
2. **代价是召回微损与高 token/延迟成本**：Reviewer 把独立 gold 覆盖从 11/36 降到 10/36（误杀了 2 个正例候选导致覆盖减少 1），消耗 45,850 Reviewer tokens（其中绝大部分是推理模型的 reasoning token），端到端墙钟 204 秒。**抽取召回只有 30.6% 才是当前系统的真正瓶颈**（规则先到先得、满额即停在论文前 4 页，后文实验结果几乎没抽到）——Reviewer 救不了抽取阶段没抽到的信息。
3. **Reviewer 循环不是重写**：`filter_rounds=2` 表示经过两轮降级过滤后仍触发第三轮检查；图从不调用 LLM 重写结论文字，`rewrite_rounds` 只是兼容字段名。`comparison.csv` 也只统计最终 14 条活跃结论，不被降级 metric 干扰可比性。

### 同候选池公平消融与冷/热缓存基准

完整设计与报告见 [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)（先固定于 `docs/plans/p0.md` 的 H1–H3 假设，运行前已提交）。

- **为什么重做**：旧 M3 对照把基线抽出的 40 条全文结论丢弃、改用 3 条摘要首句比较出「28 vs 3」——那只是两个不同生成器的产出长度差，不是多角色带来的全文覆盖提升。P0 消融保证三臂在 Reviewer 第 0 轮看到的 `claim_id` 集合**完全相同**，只改变 Reviewer 策略（`gate_only` / `full_reviewer` / `selective_reviewer`）。

| Reviewer 策略（自然池 41 条，3 臂均完整 0 降级） | 最终活跃自然结论（离线精确率） | 误杀正例候选 | 剔除负例 | 已覆盖 gold 丢失 | Reviewer tokens | trace 步数 | 墙钟延迟 |
|:---|---:|---:|---:|---:|---:|---:|---:|
| `gate_only`（机械门禁全放，0 LLM） | 15 正 / 41 总（**0.3659**） | 0 | 0 / 26 | 0（11→11） | 0 | 21 | 1.7s |
| `full_reviewer`（全量语义审查） | 13 正 / 14 总（**0.9286**） | 2 | 25 / 26 | 1（11→10） | 39980 | 27 | 169.3s |
| `selective_reviewer`（选择性送审） | 15 正 / 41 总（**0.3659**） | 0 | 0 / 26 | 0（11→11） | 0 | 21 | 1.5s |

**压力池（53 条 = 41 自然 + 12 注入，其中 6 坏断言 + 6 忠实释义）已完成部分与预注册状态**：

| 干净可比的测量范围 | 坏断言残留(/6) | 忠实释义保留(/6) | 说明 |
|:---|---:|---:|:---|
| `gate_only`（完整臂） | **6 / 6** | 6 / 6 | 0 LLM、0 token；注入池 `stress_precision` = 0.50，机械门禁完全拦不住语义过强/跑题 |
| `full_reviewer` **第 0 轮单轮截面**（53/53 全 `semantic_checked=True`） | **0 / 6** | 4 / 6（2 条因历史 fixture `claim_type` 错字） | 第 0 轮 10 次 LLM 调用全成功（38,114 tokens）；**6 条坏断言 100% 一轮拦截**；自然池在该轮保留 15 正 / 18 总（0 误杀自然正例） |

> **忠实释义 4/6 的真实原因与修正披露**：另 2 条被 `revise` 的释义，Reviewer 理由原话是“quote 支持内容，但你标的 `claim_type` 是 `method`，句子实际是实验指标/局限性”——即 **fixture 里 2 处 `claim_type` 标错了**（`stress-sub-04` 与 `stress-igm-04`），而不是内容不支持。现已把这 2 处 `claim_type` 修正为 `metric`/`limitation`（`claim_id` 只哈希 `paper_id+quote` 故 ID 不变，12 条门禁复验全过，修正写入 `provenance`），**历史第 0 轮 verdict 未篡改**。

> **H1–H3 多轮假设检验状态：`hypotheses_evaluated = false`（`passed = null`，未评估——既非通过也非失败）**
>
> 压力池 `full_reviewer` **第 1 轮**与 `stress__selective_reviewer` **第 0 轮**执行时，DeepSeek API 账户余额耗尽（实测返回 `HTTP 402 insufficient_balance_error`）。系统按设计触发安全降级（返回 `mechanical-only pass` 并如实写 `semantic_checked=False`），保住了主流程不崩溃；但代价是 `stress__selective_reviewer` 出现 `review_tokens=0` 的假象（3 次 API 尝试全 402、**0 次成功调用**，12 条送审项全走机械兜底放行）。
> **工程修正**：我们发现汇总器最初只看结构不变量，差点把这种“0 成功调用导致 0 token”的降级臂误判成选择性策略的胜利。现已给实验汇总加上 **`llm_complete` 硬门禁**（从各臂 `review_report.jsonl` 重新审计非选择性跳过的 `semantic_checked=False` 计数，非 0 即标未完成）：**降级臂只做故障留痕，不参与策略排名，H1–H3 一律标未评估**。
> 充值恢复余额后只需补跑受污染的 2 个臂（自然池 3 臂、`stress__gate_only`、缓存基准已完整复用）：`uv run python scripts/experiment_ablation.py --arm stress__full_reviewer --arm stress__selective_reviewer --summarize`。完整报告见 [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)。

#### 已用干净数据证实的三条工程结论

1. **全量语义 Reviewer 在自然池的收益与成本明确可量化**：自然候选离线精确率从 0.3659 提升到 **0.9286**（15 正 26 负 → 13 正 1 负，剔除 **25/26 ≈ 96.2%** 负例）；代价是误杀 **2 条正例候选**、独立 gold 覆盖减少 **1** 条（11→10），Reviewer 消耗 **39980 tokens**（在另一次完整语义评测里最终活跃集同为 13/1，token 为 45,850——temperature=0 下边缘条目仍有小波动），墙钟 **169.3s**。
2. **按 `text != quote` 选择性送审，治不了规则类别误标**：自然 41 条全是 `text==quote` 且高置信，`selective_reviewer` 在自然池跳过全部 41 条（review_tokens = **0**），表现与 `gate_only` 一模一样（精确率仍为 0.3659，26 条类型误标全保留）。**推论**：选择性送审的触发条件不能只靠“是不是逐字句”，还要看“是不是规则正则弱命中”（如含 `improve` 的动机句、含 `corpus` 的背景句、跨句首代词 `It` 等）。
3. **多轮复审有收敛也有边际代价**：自然池全量审第 0 轮从 41 条滤到 14 正 / 16 总（0.875），第 1 轮再滤到 13 正 / 14 总（0.9286），第 2 轮 0 新增 flag 收敛。压力池第 0 轮截面则证明：Reviewer 对**语义过强断言（编 95% 延迟降低等数字）和跑题断言**一轮就能全拦截（6/6），机械门禁对这类错误是 0/6。

**PDF URL→SHA 缓存基准（机械 Reviewer 隔离 LLM，协议强制校验 `protocol_passed=true`）**：

- **冷运行 1 次**（全新空缓存目录）：端到端墙钟 **10.42s**，真实 HTTP 请求 **3 次**（下载 3 篇 arXiv PDF，含 3s/次礼貌间隔），缓存命中 **0/3**。
- **暖运行 3 次**（每次新建 `PdfDownloader` 实例、模拟进程重启从磁盘重读 `url_index.json`）：端到端墙钟 **1.56 / 1.67 / 1.78s**（min / median / max），冷/暖中位延迟倍率 = **6.24x**；3 次暖运行缓存命中均为 **3/3**，真实 HTTP 请求数均为 **0**（由自定义 HTTP transport 计数器实测断言，非估算）。
- **诚实边界**：冷样本 n=1 仅作探索性参考；暖缓存只省去**网络下载与 arXiv 礼貌等待**，PDF 解析、规则抽取、门禁、SQLite 写入与 trace 仍真实执行（所以暖延迟不为零）；URL→SHA 索引无 TTL/ETag 自动失效机制（已列入已知限制）。

---

## 📁 项目结构

```text
paper-agent/
├── src/paper_agent/
│   ├── cli.py            # 命令行入口：info / search / review / read / survey
│   ├── config.py         # 运行上限、预算（reviewer_batch_size / reviewer_concurrency）与 LLM 配置
│   ├── graph.py          # LangGraph 四角色编排（含 demote 过滤与预算守卫）
│   ├── agents/           # reader(ReaderRole) / reviewer(Reviewer) / searcher / synthesizer / single
│   ├── tools/            # search / openalex / download / parse / extract / gate /
│   │                     # compare / synthesize / expand(独立) / write_review
│   ├── store.py          # SQLite 写入留痕 + evidence.jsonl
│   ├── trace.py          # 本地 JSONL trace（权威可复盘通道）
│   └── eval.py           # 非自证评测引擎（离线标签判分、语义/机械/mixed 门禁、失败聚类）
├── evals/
│   ├── cases.jsonl       # 25 条五类用例（无 text=quote 自证项）
│   ├── run_eval.py       # 评测 CLI（支持 --no-llm、--report-out、--summary-out）
│   ├── fixtures/         # 6 个冻结检索快照 + curated_labels.json（离线标签与来源声明）
│   ├── reports/          # 版本化 JSON 报告（含 v1.0.1 语义与机械实测；v0.2/v0.4 仅历史存档）
│   ├── eval_summary.md   # 语义模式实测摘要
│   └── eval_summary_mechanical.md
├── docs/
│   ├── architecture.md / blueprint.md / acceptance.md
│   ├── plans/p0.md       # P0 实施前固定公式与阈值的计划（历史 m0–m5 计划为档案）
│   ├── experiments/      # p0_ablation.md（有效对照）、p0_ablation_results.json、历史实验更正说明
│   ├── failures.md       # 7 组真实失败复盘（含评测自证、实验混淆与 402 降级污染）
│   └── resume.md         # 简历口径与面试问答（已按 v1.0.1 重写）
├── outputs/sample-run/   # 早期脱敏样例 run
├── scripts/
│   ├── experiment_ablation.py  # P0 同候选池 3 策略 × 2 池消融 + 冷/热缓存基准
│   └── experiment_m3.py        # 历史混淆实验（文件头已标作废，仅存档）
├── tests/                # pytest（133 项，含非自证、trace 一致性、消融策略契约测试）
└── .github/workflows/    # eval.yml：PR/push 自动跑 pytest + run_eval
```

---

## ⚖️ 设计取舍与已知限制（面试深挖前请先看）

1. **不是向量 RAG 系统**：当前没有文本切块（chunking）、Embedding、向量库、BM25 或 Rerank。证据定位依赖 PDF 页文本 + 关键词正则候选抽取 + quote 子串校验。因此不适合在简历里包装成“企业级向量检索 RAG”（混合检索向量 RAG 深度见作者的另一独立项目）。
2. **抽取召回与页序偏置（当前最大质量瓶颈）**：`extract_rules` 按页序先到先得、单类满 3 条即停、单篇满 15 条整体返回，导致候选大多来自引言前 4 页；41 条候选在独立标签下精确率仅 **0.3659**，对 36 条独立 gold 的召回仅 **0.3056**。`metric` 正则含 `improves?`、`dataset` 含 `corpus` 也带来误标。后续应先改抽取召回（按章节分布配额、剔除弱关键词、覆盖实验与局限章节），而不是无限加 Reviewer 轮数。
3. **抽取式结论的两个副作用**：规则 `text = quote` 保证不断言超原文，但也保留了原文长难句的指代不明（如句首 `It`）与类别误标；`Reviewer` 目前只看 `claim_type, claim_text, quote, page, section`，不看前后段落或全文，对跨句指代的判断有信息上限。
4. **成本与延迟**：`deepseek-v4-pro` 是混合推理模型，Reviewer token 大头是内部 reasoning；全量 3 轮过滤实测 Reviewer 消耗 45,850 token、204 秒。无 Key 或 `selective_reviewer` 模式可显著省成本，具体收益边界见消融报告（不预设立场）。旧版步数/成本硬编码已废弃，所有成本数字来自 `trace` 与 `llm_usage` 实测。
5. **Reviewer 的降级语义**：Reviewer 只打标签，图循环把被 flag 的 claim 降级为「证据不足」放在局限节，**不改写句子**；因此活跃结论数会随降级变少（41 → 14）。LangSmith 仅在环境显式设 `LANGSMITH_TRACING=true` 且有 Key 时由 LangGraph 自动上报，项目没有显式 LangSmith 封装/回执验证，权威留痕始终是本地 `trace.jsonl`。
6. **缓存与部署边界**：PDF 缓存是 `URL → sha256` 映射（跨实例持久化，暖缓存命中 0 网络请求），无 TTL / ETag 失效策略；单源失败已留痕 `source_errors`，但尚无熔断器或全局速率限制中间件；SQLite 无索引并发写队列；没有 FastAPI 服务层、任务队列或 Docker 镜像；下载跟随重定向后未对最终 host 重查白名单（SSRF 边界属后续 P2 加固项）。测试套件通过 MockTransport 覆盖这些拒绝路径。
7. **标签规模**：离线标签是小样本 AI 辅助审阅（3 篇论文、41 候选、36 gold、24 释义对），适合证明评测方法学从自证走向外部判据，不适合宣称生产级统计泛化精度。

---

## 📚 文档

- [docs/architecture.md](docs/architecture.md)：真实代码拓扑、角色边界、SQLite 定位与预算表
- [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)：P0 同候选池公平消融、H1–H3 假设检验与冷/热缓存基准
- [docs/failures.md](docs/failures.md)：7 组真实失败与纠错复盘（含主动废弃自证评测与 402 降级污染实验数据）
- [docs/plans/p0.md](docs/plans/p0.md)：先于代码实现提交的指标公式、rubric 与 H1–H3 固定文件
- [docs/experiments/m3_compare.md](docs/experiments/m3_compare.md)：旧 M3 实验历史记录（顶部含作废声明与混淆原因）
- [docs/experiments/m4_model_compare.md](docs/experiments/m4_model_compare.md)：`deepseek-flash` → `deepseek-v4-pro` 复测与口径更正
- [docs/blueprint.md](docs/blueprint.md)：上游蓝图出处、改动点与 v1.0.1 偏离说明
- [docs/acceptance.md](docs/acceptance.md)：验收标准与评测纪律
- [evals/README.md](evals/README.md)：用例、指标公式、三种模式门禁与标签声明
- [docs/resume.md](docs/resume.md)：简历表述与面试问答口径（区分已完成项与未做项）
- [outputs/sample-run/README.md](outputs/sample-run/README.md)：脱敏样例 run 说明
- [CONTRIBUTING.md](CONTRIBUTING.md)：开发流程

---

## 🙏 致谢与许可

- 设计蓝图参考 [AgentGuide](https://github.com/adongwanai/AgentGuide) 的 [paper-agent 蓝图](https://github.com/adongwanai/AgentGuide/blob/main/projects/01-paper-agent/README.md)（CC BY 4.0）；上游仅有文档蓝图，本仓库全部实现自行完成，改动点逐条记录于 [docs/blueprint.md](docs/blueprint.md)。
- 本仓库代码以 [MIT](LICENSE) 许可开源。
- arXiv 数据使用致谢（官方 API 条款要求）：*"Thank you to arXiv for use of its open access interoperability."*
- 合规红线：PDF 原文不进仓库；只下载公开可访问 PDF（付费墙 401/402/403 一律拒绝）；密钥只走 `.env`。
