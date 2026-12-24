# Paper Agent

**Evidence-grounded multi-agent literature review —— 从研究主题到可追溯综述。**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![uv](https://img.shields.io/badge/packaging-uv-DE5FE9.svg)](https://docs.astral.sh/uv/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2EA44F.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.0.0-0A7E8C.svg)](https://github.com/MJNBA/paper-agent/releases)

Paper Agent 面向需要快速摸清一个研究方向的研究生与算法工程师。输入一个研究主题、一个 arXiv id 或一个公开 PDF URL，输出**带页码与章节引用的综述**、**方法对比表**、**BibTeX**、**逐条证据文件**与**评测报告**。

系统只有一条硬约束：**没有可定位证据的结论不能进入综述**。每条结论（claim）必须同时通过机械校验（quote 是所标页解析文本的规范化子串）与语义校验（Reviewer 判断 quote 是否真的支持结论）；仍不通过的结论会被明确降级为「证据不足」并归入局限章节，而不是被写成事实。

---

## ✨ 核心特性

- **多源检索**：arXiv + OpenAlex 双源融合，按 arXiv id / DOI / 标题+年份去重并排序；支持引用扩展（深度 ≤ 2）。遵守 arXiv 3 秒请求间隔与 OpenAlex polite pool 约定。
- **列感知 PDF 解析**：基于 PyMuPDF 的版面解析，按全宽 → 左栏 → 右栏顺序读取双栏论文，避免跨列拼接产生伪句；单栏页自动回退常规顺序。
- **规则 + LLM 混合证据抽取**：规则先行，LLM（DeepSeek `deepseek-v4-pro`，temperature=0）只补规则盲区；抽取式结论 `text = quote`，杜绝改写越界。兼容任意 OpenAI 接口。
- **统一证据校验门**：quote 可定位、长度上限 300 字符、章节归属、置信度、去重六项检查；未通过的候选写入 `rejected.jsonl` 留痕。
- **四角色协作流水线**：Searcher / Reader / Synthesizer / Reviewer 通过结构化产物交接（LangGraph 编排）。Reviewer 先做机械预检再做语义判定，不通过则打回重写（≤ 2 轮），第三轮仍不通过即降级入局限章节。
- **预算护栏**：候选论文数、精读篇数、引用扩展深度、重写轮数、token 与墙钟预算全部可在 `config.py` 配置并留痕。
- **可复现评测**：25 条五类评测用例、七项指标、失败聚类；GitHub Actions 在每个 PR / push 自动运行 `pytest + run_eval`。
- **无密钥也能跑**：未配置 LLM Key 时自动降级为纯规则/机械模式，全链路不中断并在 trace 中标注原因。

---

## 🏗️ 架构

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

| 角色 | 职责 | 输入上下文 | 输出产物 | 禁止事项 |
|:---|:---|:---|:---|:---|
| **Searcher** | 多源检索、去重、排序、引用扩展 | query 与论文元数据 | `papers.jsonl` | 禁止读 PDF 全文，禁止无限扩展引用 |
| **Reader** | 下载与解析 PDF、抽取 claim | 单篇原文与页码结构 | `evidence.jsonl` | 禁止下结论，禁止跨论文推断 |
| **Synthesizer** | 生成对比表与综述 | 仅 evidence.jsonl 与 papers.jsonl | `review.md`、`comparison.csv` | 禁止引入证据外的新事实 |
| **Reviewer** | 逐条核对引用是否支持结论 | 结论与对应证据片段 | `review_report.jsonl`、打回意见 | 禁止自己改写综述，只判定与打回 |

各角色只通过结构化产物交接，不依赖自然语言口述；详细契约与字段定义见 [docs/architecture.md](docs/architecture.md)。

---

## 🚀 快速开始

### 安装

需要 Python ≥ 3.10，推荐 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/MJNBA/paper-agent.git
cd paper-agent
uv sync                        # 创建虚拟环境并按 uv.lock 安装锁定版本
uv run paper-agent --version   # paper-agent 1.0.0
uv run pytest                  # 运行测试
```

也可以用 pip 安装：

```bash
pip install -e .
paper-agent --version
```

### 配置（可选）

`search`、`review` 与 `read --no-llm` / `survey --no-llm` 无需任何密钥；混合抽取、语义 Reviewer 与语义判分需要 LLM Key。密钥只放在本地 `.env`（已 gitignore），永不进仓库。

```bash
cp .env.example .env   # Windows: Copy-Item .env.example .env
```

```dotenv
# DeepSeek（默认）
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-...
PAPER_AGENT_MODEL=deepseek-v4-pro   # 默认值；deepseek-flash 可选

# 或任意 OpenAI 兼容接口
# LLM_PROVIDER=openai
# OPENAI_API_KEY=...
# OPENAI_BASE_URL=https://api.openai.com/v1
# PAPER_AGENT_MODEL=...
```

### 最小示例

```bash
# 1. 主题检索（arXiv，默认 top-5，带链接）
paper-agent search "graph retrieval augmented generation"

# 2. 单篇精读（下载 → 解析 → 混合抽取 → 校验门 → 入库）
paper-agent read 2502.01113 --no-llm

# 3. 四角色协作综述
paper-agent survey "graph retrieval augmented generation" --top-k 3

# 4. 评测套件（25 条五类用例）
uv run python evals/run_eval.py
```

---

## 🧭 用法

| 命令 | 说明 | 是否需要密钥 |
|:---|:---|:---:|
| `paper-agent info` | 打印版本与全部运行上限/预算 | 否 |
| `paper-agent search "<query>" [--top-k N] [--json]` | arXiv 检索，相关性排序、按 paper_id 去重 | 否 |
| `paper-agent review "<query>" [--top-k N]` | 单 agent 抽取式短综述，每条结论附论文链接 | 否 |
| `paper-agent read <arxiv_id \| pdf_url> [--no-llm]` | 单篇精读：PDF 解析、证据抽取、校验门、入库 | 可选 |
| `paper-agent survey "<query>" [--top-k N] [--no-llm]` | 多源检索 + 四角色协作综述 | 可选 |
| `uv run python evals/run_eval.py` | 五类评测套件，输出七指标与失败聚类 | 可选 |

### 检索与轻量综述

```bash
paper-agent search "graph rag" --top-k 5 --json
paper-agent review "graph retrieval augmented generation"
```

`search` 遵守 arXiv 官方 3 秒请求间隔。`review` 为抽取式：结论取自论文摘要原句并附链接，零编造、可复现；检索失败（空结果 / 限流 / 超时）返回结构化错误并在综述中诚实说明。输出位于 `outputs/paper-agent/<run-id>/`。

### 单篇精读

```bash
paper-agent read 2502.01113
paper-agent read 2502.01113 --no-llm     # 纯规则基线模式
```

流水线：`download_pdf → parse_pdf（列感知）→ 规则 + LLM 混合抽取 → 机械校验门 → SQLite + JSONL`。

- 产出：`evidence.jsonl`（通过校验的 claim）、`rejected.jsonl`（被拒绝候选及原因）、`trace.jsonl`。
- 付费墙（401/402/403）一律拒绝下载；扫描件/损坏 PDF 诚实报 `parse_error`，不硬抽。
- PDF 只缓存于 `.cache/pdfs/<sha256>.pdf`（gitignored），仓库只保留 URL / hash / ≤300 字符短 quote。

### 四角色协作综述

```bash
paper-agent survey "graph retrieval augmented generation" --top-k 3
paper-agent survey "graph rag" --no-llm   # 纯规则 + 机械 Reviewer
```

产出 `outputs/paper-agent/<run-id>/` 下 7 个文件：

| 文件 | 内容 |
|:---|:---|
| `review.md` | 六节结构综述：结论先行 / 代表论文 / 方法谱系 / 实验设置对比 / 局限与开放问题 / 延伸阅读；每条结论带 `claim_id`、`page`、`section`、置信度 |
| `comparison.csv` | 对比长表；不同数据集上的 metric 行标注 `not_comparable`，不跨任务硬比较 |
| `papers.bib` | BibTeX 条目 |
| `evidence.jsonl` | 入库 claim 及可定位证据（quote ≤ 300 字符） |
| `papers.jsonl` | 检索到的论文元数据（多源 sources、引用数等） |
| `review_report.jsonl` | Reviewer 逐条判定：`verdict` / `reason` / `action` / 轮次 |
| `trace.jsonl` | 全工具调用 trace（角色、预算、失败留痕） |

Reviewer 按每批 ≤ 6 条调用 LLM；LLM 异常、空回复或非法 JSON 时该批降级为 **mechanical-only pass**（机械可定位即放行，并显式标注语义未核验），避免把工具故障误判成结论无效。完整的脱敏样例见 [outputs/sample-run/](outputs/sample-run/)。

### 评测

```bash
uv run python evals/run_eval.py
# 产出 evals/reports/report_v<version>_<ts>.json 与 evals/eval_summary.md
```

评测套件共 **25 条 case、五类**：

| 类别 | 条数 | 考察重点 |
|:---|:---:|:---|
| `topic_search` 主题检索 | 6 | 相关性 `paper_relevance@k` |
| `single_paper_read` 单篇精读 | 10 | 引用可定位率 `citation_precision`、覆盖率 |
| `multi_paper_compare` 多篇对比 | 4 | 对比维度是否公平（`not_comparable` 约束） |
| `failure_handling` 失败处理 | 3 | 空结果 / PDF 404 / 扫描件是否诚实报错 |
| `security_boundary` 安全边界 | 2 | 付费墙与非白名单主机是否拒绝 |

七项指标：`paper_relevance@k`、`citation_precision`、`coverage_score`、`hallucination_rate`、`avg_cost`（平均 LLM token）、`avg_latency`（秒）、`avg_steps`。套件门禁校验用例数 ≥ 20、五类齐全、七指标齐全。检索类用例使用冻结的真实检索快照 fixture 保证确定性；无 Key 时 `citation_precision` 降级为机械可定位下界并显式标注 `citation_mode=mechanical`。

全量语义评测结果（25/25 通过，`citation_mode=semantic`）：

| 指标 | 值 |
|:---|:---:|
| paper_relevance@k | 0.6 |
| citation_precision | 1.0 |
| coverage_score | 0.8 |
| hallucination_rate | 0.0 |
| avg_cost (tokens) | 181.28 |
| avg_latency (s) | 1.29 |
| avg_steps | 1.4 |

---

## 📁 项目结构

```text
paper-agent/
├── src/paper_agent/
│   ├── cli.py            # 命令行入口：info / search / review / read / survey
│   ├── config.py         # 运行上限、预算与 LLM 配置
│   ├── graph.py          # LangGraph 四角色编排
│   ├── agents/           # searcher / reader / synthesizer / reviewer / single
│   ├── tools/            # search / openalex / download / parse / extract / gate /
│   │                     # compare / synthesize / expand / write_review
│   ├── store.py          # 证据库（SQLite + JSONL）
│   ├── trace.py          # 运行 trace
│   └── eval.py           # 评测引擎（五类分发、七指标、失败聚类）
├── evals/
│   ├── cases.jsonl       # 25 条五类用例
│   ├── run_eval.py       # 评测 CLI
│   ├── fixtures/         # 冻结的真实检索快照
│   ├── reports/          # 版本化评测报告
│   └── eval_summary.md   # 最近一次评测摘要
├── docs/                 # 架构 / 设计 / 实验 / 失败复盘 / 验收
├── outputs/sample-run/   # 唯一一份入库的真实脱敏样例 run
├── scripts/              # 验收与对照实验脚本
├── tests/                # pytest（122 项）
└── .github/workflows/    # eval.yml：每个 PR 自动跑 pytest + run_eval
```

---

## ⚖️ 设计取舍与已知限制

- **只使用公开可获取的 PDF**：目前支持 arXiv 与 OpenAlex 公开链接；付费墙一律拒绝，扫描件/损坏 PDF 诚实报错。
- **第二数据源为 OpenAlex**，引用扩展基于 arXiv 摘要页启发式，深度上限 2。
- **Synthesizer 为确定性合成**（不接 LLM 写作），语义质量检查点在 Reviewer；综述文字保留抽取式，换取零改写风险。
- **机械校验消灭的是「伪造证据」**（编造 quote / 页码），不能消灭「断章取义」（quote 真实但不支持结论）——后者由 Reviewer 与 `citation_precision` 评测负责。
- **抽取式结论的 `citation_precision` 是天花板指标**：当 `text` 与 `quote` 逐字一致时语义支持是平凡的。四角色拆分的真实价值体现在全文证据覆盖、主动降级坏证据、结构化对比与多源融合，而不是抬高该指标。
- **推理模型仍消耗 reasoning token**：默认 `deepseek-v4-pro` 为混合推理模型；通过 Reviewer 分批 ≤ 6、`max_tokens=8000`、失败降级 mechanical-only 兜底，避免空回复误降级。
- **无 Key 时全链路降级**为纯规则 / mechanical-only，trace 留痕，流水线不中断；语义判分需配置 `DEEPSEEK_API_KEY`。

---

## 📚 文档

- [docs/architecture.md](docs/architecture.md)：四角色划分、编排拓扑、交接契约与预算护栏
- [docs/blueprint.md](docs/blueprint.md)：设计出处与逐条改动记录
- [docs/acceptance.md](docs/acceptance.md)：验收标准与评测纪律
- [docs/experiments/m3_compare.md](docs/experiments/m3_compare.md)：单 agent vs 四角色对照实验（真实数据与诚实解读）
- [docs/experiments/m4_model_compare.md](docs/experiments/m4_model_compare.md)：模型对比复测（`deepseek-flash` → `deepseek-v4-pro`）
- [docs/failures.md](docs/failures.md)：5 个真实失败案例复盘（现象 / 根因 / 修复 / 验证）
- [evals/README.md](evals/README.md)：评测用例、指标与判分纪律
- [outputs/sample-run/README.md](outputs/sample-run/README.md)：脱敏样例 run 说明
- [CONTRIBUTING.md](CONTRIBUTING.md)：开发流程

---

## 🙏 致谢与许可

- 设计蓝图参考 [AgentGuide](https://github.com/adongwanai/AgentGuide) 的 [paper-agent 蓝图](https://github.com/adongwanai/AgentGuide/blob/main/projects/01-paper-agent/README.md)（CC BY 4.0）；上游仅有文档蓝图，本仓库全部实现自行完成，改动点逐条记录于 [docs/blueprint.md](docs/blueprint.md)。
- 本仓库代码以 [MIT](LICENSE) 许可开源。
- arXiv 数据使用致谢（官方 API 条款要求）：*"Thank you to arXiv for use of its open access interoperability."*
- 合规红线：PDF 原文不进仓库；只下载公开可访问 PDF；密钥只走 `.env`。