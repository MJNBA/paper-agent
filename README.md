# Paper Agent

> 能检索论文、阅读 PDF、抽取贡献、对比方法并生成**可追溯综述**的多 Agent 系统。
> 每条综述结论必须携带可定位证据（paper / page / section / quote）；无证据的断言显式标注为不确定。

**目标用户**：需要快速摸清一个方向代表工作的研究生与算法工程师。
**典型输入**：一个研究主题，或一篇指定 PDF，或一组待对比的论文。
**典型输出**：带页码与章节引用的综述、对比表、BibTeX、证据文件、评测报告。

项目的价值不在「总结论文」，而在完整覆盖学术检索、PDF 解析、证据引用、表格对比、笔记沉淀与评测六件事，并且**用指标证明幻觉被控制住了**。

## 里程碑状态

| 里程碑 | 内容 | 分支 | tag | 状态 |
|:---|:---|:---|:---|:---|
| M0 | 脚手架、核心文档、最小 CLI | `chore/scaffold` | v0.0.1 | ✅ |
| M1 | arXiv 检索 + 5 篇带链接短综述（单 agent） | `feat/m1-search-review` | v0.1.0 | ✅ |
| M2 | PDF 解析 + 混合证据链 + evidence.jsonl + trace | `feat/m2-pdf-evidence` | v0.2.0 | ✅ |
| M3 | 多源检索 + 四角色拆分 + 对照实验 | `feat/m3-multiagent-compare` | v0.3.0 | ✅ |
| M4 | ≥20 条 eval case + CI | `feat/m4-eval-trace` | v0.4.0 | ✅ |
| M5 | 可复现 README + 失败复盘 + 交付 | `chore/m5-docs-resume` | v1.0.0 | ✅ |

## 安装

需要 Python ≥ 3.10。推荐 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/MJNBA/paper-agent.git
cd paper-agent
uv sync                        # 创建虚拟环境并按 uv.lock 安装锁定版本
uv run paper-agent --version   # 输出: paper-agent 1.0.0
uv run pytest                  # 运行测试
```

或使用 pip：

```bash
pip install -e .
paper-agent --version
```

配置密钥（可选；M1 检索与 `read --no-llm` 纯规则精读无需任何密钥；M2 混合抽取的 LLM 路默认走 DeepSeek，无 Key 自动降级纯规则；密钥永不进仓库）：

```bash
cp .env.example .env   # Windows: Copy-Item .env.example .env
# 在 .env 中填入你自己的键值，例如：
#   LLM_PROVIDER=deepseek
#   DEEPSEEK_API_KEY=sk-...
#   PAPER_AGENT_MODEL=deepseek-v4-pro   # 缺省即 deepseek-v4-pro（M4 起；deepseek-flash 可选回退）
# 兼容任意 OpenAI 接口：LLM_PROVIDER=openai + OPENAI_API_KEY + OPENAI_BASE_URL + PAPER_AGENT_MODEL
```

## 最小示例

```bash
paper-agent --version   # paper-agent 1.0.0
paper-agent info        # 打印版本与全部运行上限/预算

# M1：arXiv 检索（默认 5 篇，相关性排序、按 paper_id 去重，遵守官方 3 秒请求间隔）
paper-agent search "graph retrieval augmented generation"
paper-agent search "graph rag" --top-k 5 --json

# M1：单 agent 短综述（每条结论附论文链接）
paper-agent review "graph retrieval augmented generation"
# 产出 outputs/paper-agent/<run-id>/：review.md / papers.jsonl / trace.jsonl（已被 .gitignore 忽略）

# M2：单篇精读证据链（arXiv id 或公开 PDF URL）
paper-agent read 2502.01113
paper-agent read 2502.01113 --no-llm     # 纯规则基线模式，无需密钥
# 流水线：download_pdf → parse_pdf → 混合抽取(规则打底+LLM补盲) → 机械校验门 → SQLite+JSONL
# 产出 outputs/paper-agent/<run-id>/：evidence.jsonl / rejected.jsonl / trace.jsonl
# PDF 只缓存于 .cache/pdfs/<sha256>.pdf（gitignored），仓库只留 URL/hash/短 quote

# M3：多源检索 + 四角色协作综述（LangGraph；配置 LLM 后 Reviewer 语义校验生效）
paper-agent survey "graph retrieval augmented generation" --top-k 3
paper-agent survey "graph rag" --no-llm   # 纯规则模式，无需密钥
# 产出 review.md / comparison.csv / papers.bib / evidence.jsonl / papers.jsonl / review_report.jsonl / trace.jsonl

# M4：评测体系（25 条五类 case，七指标 + 失败聚类；无 Key 机械模式，有 Key 语义模式）
uv run python evals/run_eval.py
# 产出 evals/reports/report_v<version>_<ts>.json 与 evals/eval_summary.md；CI 每个 PR 自动跑
```

M1 综述为**抽取式**：结论取自论文摘要原句并附链接，零编造、可复现、无需 LLM 密钥；全文证据链自 M2 起提供。检索失败（空结果/限流/超时等）返回结构化错误并在综述中诚实说明，不编造论文。

M2 精读为**规则+LLM 混合抽取**：规则先行，LLM（默认 DeepSeek `deepseek-v4-pro`，temperature=0）只补规则盲区；所有候选必须通过统一机械校验门（quote 必须是所标页解析文本的规范化子串、长度/章节/置信度/去重六查）才能入库，拒绝项写 `rejected.jsonl` 留痕。**边界声明**：校验门消灭的是*伪造证据*（编造 quote/页码），不能消灭*断章取义*（quote 真实但不支持结论）——后者由 M3 Reviewer 与 citation_precision 评测负责。付费墙（401/402/403）一律拒绝下载；扫描件/损坏 PDF 诚实报 `parse_error`，不硬抽。

M3 综述为**多源 + 四角色协作**：`survey` 用 LangGraph 编排 Searcher / Reader / Synthesizer / Reviewer。arXiv + OpenAlex 双源去重（arXiv id > DOI > 标题+年份）与引用扩展（深度≤2）；确定性对比表（metric 行数据集不同标 `not_comparable`，不跨任务硬比较）+ BibTeX；Reviewer 机械预检 + LLM 语义校验（分批调用，LLM 失败降级机械-only 而不误降级），打回≤2 轮，仍不通过→降级"证据不足"入局限章节；预算护栏（工具调用/token/墙钟/重写轮数）超限留痕。Synthesizer 为确定性合成，语义质量检查点在 Reviewer。双栏 PDF 自 M4 起采用**列感知解析**（左栏整列→右栏整列），根治跨列拼接伪句（M3 的 12 条降级在 M4 复测中降为 0）。

M4 评测与 CI：`evals/run_eval.py` 跑 **25 条五类 case**（主题检索 6 / 单篇精读 10 / 多篇对比 4 / 失败处理 3 / 安全边界 2），输出**七指标**（paper_relevance@k、citation_precision、coverage_score、hallucination_rate、avg_cost、avg_latency、avg_steps）+ **失败聚类** + `eval_summary.md`；套件门禁校验 ≥20 条、五类齐全、七指标齐全。`.github/workflows/eval.yml` 每个 PR 自动跑 pytest + eval，**无密钥可跑通**（citation_precision 降级机械可定位下界并显式标注 `citation_mode`；配 `DEEPSEEK_API_KEY` secret 启用语义判分）；检索类 case 用冻结真实快照 fixture 保证确定性。默认模型 M4 起切 `deepseek-v4-pro`（实测单次更快更省，仍为推理模型；`deepseek-flash` 保留回退）。

## 目录结构

```text
paper-agent/
├── docs/            blueprint(出处与改动) / acceptance(验收) / architecture(架构) / plans(里程碑计划)
├── src/paper_agent/ config(上限与预算) / tools(工具集) / agents(四角色) / graph(LangGraph编排) / store(证据库) / cli
├── evals/           cases.jsonl(25 条五类) / run_eval.py(七指标) / fixtures(冻结检索快照) / reports / eval_summary.md
├── scripts/         验收与对照实验脚本（acceptance_m1/m2、experiment_m3）
├── .github/workflows/eval.yml  每个 PR 自动跑 pytest + eval
├── tests/           pytest
└── outputs/         运行输出（仅保留一份脱敏样例 run，其余被 .gitignore 忽略）
```

## 文档

- [docs/blueprint.md](docs/blueprint.md)：上游蓝图出处与逐条改动
- [docs/acceptance.md](docs/acceptance.md)：六条完成标准与里程碑验收门槛
- [docs/architecture.md](docs/architecture.md)：四角色划分、编排拓扑与交接契约
- [docs/plans/](docs/plans/)：每个里程碑一份计划（先写计划再实现）
- [docs/experiments/m3_compare.md](docs/experiments/m3_compare.md)：M3 单 agent vs 四角色对照实验（真实数据与诚实解读）
- [docs/experiments/m4_model_compare.md](docs/experiments/m4_model_compare.md)：M4 模型优化复测（flash→v4-pro，含混淆变量声明）
- [docs/failures.md](docs/failures.md)：失败复盘（≥3 真实案例 + 修复过程与提交）
- [docs/resume.md](docs/resume.md)：简历表述与面试必答三问（真实指标）
- [outputs/sample-run/](outputs/sample-run/)：唯一一份真实脱敏样例 run（无 PDF/密钥）
- [CONTRIBUTING.md](CONTRIBUTING.md)：开发流程与插件安装

## 已知限制

- 仅 arXiv 公开 PDF；付费墙（401/402/403）一律拒绝，扫描件/损坏 PDF 诚实报 `parse_error`，不硬抽。
- 第二源为 OpenAlex（非 Semantic Scholar）；引用扩展为 arXiv 摘要页启发式，深度≤2。
- Synthesizer 为确定性合成（不接 LLM 写作），语义质量检查点在 Reviewer；LLM 叙事增强留待后续可选。
- 抽取式结论的 citation_precision 是天花板指标（text 与 quote 逐字一致时平凡支持）；多角色的真实价值在全文证据覆盖、主动降级坏证据、结构化对比与多源融合，而非抬高已触顶的 precision。
- 推理模型（deepseek-flash / v4-pro）仍消耗 reasoning token；空回复靠分批≤6 + max_tokens 8000 + 失败降级机械-only 兜底，而非换模型根除。
- 无 LLM Key 时全链路降级纯规则/机械-only，trace 留痕，流水线不中断；语义判分需配 `DEEPSEEK_API_KEY`。

## 致谢与许可

- 项目蓝图改自 [AgentGuide](https://github.com/adongwanai/AgentGuide) 的 [paper-agent 蓝图](https://github.com/adongwanai/AgentGuide/blob/main/projects/01-paper-agent/README.md)（CC BY 4.0）。上游仅有文档蓝图、无可运行代码；本仓库全部实现自行完成，改动点逐条记录于 [docs/blueprint.md](docs/blueprint.md)。
- 本仓库代码以 [MIT](LICENSE) 许可开源。
- arXiv 数据使用致谢（官方 API 条款要求）："Thank you to arXiv for use of its open access interoperability."
- 版权与合规红线：PDF 原文不进仓库；只下载公开可访问 PDF；密钥只走 `.env`。