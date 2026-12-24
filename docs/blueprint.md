# 项目蓝图：出处与改动

## 上游来源

- 上游仓库：https://github.com/adongwanai/AgentGuide
- 蓝图原文：https://github.com/adongwanai/AgentGuide/blob/main/projects/01-paper-agent/README.md
- 项目完成标准：https://github.com/adongwanai/AgentGuide/blob/main/projects/README.md
- 上游许可证：CC BY 4.0（https://github.com/adongwanai/AgentGuide/blob/main/LICENSE）

**重要边界**：上游 `projects/01-paper-agent/` 目录当前只有一个 README.md，是文档蓝图，不含可运行代码。本项目所有实现自行完成。

本文件是对上游蓝图的摘要与改编说明，依 CC BY 4.0 要求署名并标明改动；不整段复制上游原文，细节以链接为准。

## 采纳自上游的部分

| 内容 | 说明 |
|:---|:---|
| MVP 范围表 | 检索 / PDF 解析 / 摘要 / 证据引用 / 笔记 / 评测六项能力 |
| 核心工具设计 | 七个工具：search_papers、expand_citations、download_pdf、parse_pdf、extract_claims、compare_papers、write_review |
| 数据源清单 | arXiv、Semantic Scholar、OpenAlex、Crossref、Docling |
| 输出目录结构 | `outputs/paper-agent/<run-id>/` 六件套 |
| review.md 结构 | 结论先行 / 代表论文 / 方法谱系 / 实验设置对比 / 局限与开放问题 / 延伸阅读 |
| eval 设计 | 五类 case 与七项指标 |
| 实现里程碑 | M1–M4 四个里程碑的目标 |
| 六条完成标准 | 采纳为「定义完成」，量化门槛见 acceptance.md |
| 简历表述范例 | 按实际实现替换技术名词与指标数值，不照抄未做到的部分 |

## 本项目改动点（逐条）

1. **角色合并与上限**：上游链路中 Paper Search Tools 与 Paper Ranker 合并进 Searcher，PDF Reader 与 extract_claims 合并进 Reader；角色上限四个（Searcher / Reader / Synthesizer / Reviewer），M3 之前不拆，先用单 agent 加工具跑通。
2. **里程碑扩展**：上游四里程碑前后增加 M0 脚手架与 M5 文档交付，共六步；每步一个分支、一个 PR、一个 tag，未通过验收不合并。
3. **Reviewer 循环（P0 更正为过滤降级）**：Reviewer 打回后图执行 `demote`（把被 flag 的 claim 从活跃集移入 `demoted`）并用确定性 `synthesize_review` 重渲染，最多过滤 `max_reviewer_rewrites=2` 轮（字段名为历史兼容保留，真实字段为 `filter_rounds`）；循环上限后仍被 flag 的条目在 `finalize` 强制降级为「证据不足」，保留在局限章节。Reviewer 与 Synthesizer 均不改写 claim 文本（上游「改写」表述已按真实代码更正）。
4. **预算与上限**：单次运行候选论文 ≤20、精读 ≤8；引用扩展工具 `CitationExpander` 独立实现（`tools/expand.py`，深度上限 `citation_expand_depth=2`），**未接入默认 `survey` 图**（README 架构图已同步撤下该声明）；另设 token 与时间预算，全部写入 `src/paper_agent/config.py`。
5. **交接契约**：evidence 与 verdict 的最小字段集固定（见 architecture.md），默认图内节点通过 LangGraph 内存 `state` 传递结构化对象；SQLite `EvidenceStore` 负责落盘审计（当前为写入留痕，下游节点不查 SQLite 反取数据）。
6. **追踪落地（P0 更正）**：**本地 `trace.jsonl`（JSONL）是唯一有项目显式封装并写入/校验的追踪通道**。`langsmith` 包随 `langgraph` 传递依赖安装：若宿主环境显式设置 `LANGSMITH_TRACING=true` 与有效 `LANGSMITH_API_KEY`，LangGraph 客户端可自动上报 trace；但本项目没有显式 LangSmith 初始化/flush/回执校验封装，本地 `.env` 中 `LANGSMITH_TRACING` 与 `LANGSMITH_PROJECT` 默认为空（未开启）。
7. **eval 前移与配额（v1.0.1 更新）**：M2 起建立可定位 claim 用例，M4 补齐 25 条；v1.0.1 起五类条数为 **6 / 9 / 5 / 3 / 2 = 25**（单篇精读 9 条 = 3 真实抽取评测 + 6 独立释义 Reviewer 组；多篇对比 5 条 = 4 可比性 + 1 真实端到端 `run_survey`），废弃 `text=quote` 自证判分与硬编码步数；失败处理与安全边界不得省略。
8. **单仓库策略**：只开一个主仓库；可选的 paper-agent-skills 仓库必须等 M4 跑通后再考虑。
9. **.gitignore 修正**：样例 run 白名单写为 `outputs/*` + `!outputs/sample-run/`；字面的 `outputs/**` + `!outputs/sample-run/**` 因 git 父目录排除规则无法重新包含子文件（偏离记录见 docs/plans/m0.md）。
10. **技术栈收敛**：上游为并列备选，本项目选定 LangGraph（M3 引入）、PyMuPDF 起步、SQLite + JSONL、自定义 pytest 评测、arXiv 起步；选型理由记录于 docs/plans/m0.md，后续变更留变更记录。

## 变更记录

| 版本 | 日期 | 变更 |
|:---|:---|:---|
| v0.0.1 | 2026-12-23 | 初版：署名上游 CC BY 4.0，逐条标注十项改动 |
| v1.0.1 | 2026-12-24 | P0 诚实性纠偏：更正「过滤降级非文本改写」「引用扩展未接入默认图」「LangSmith 无显式封装、JSONL 为主通道」「SQLite 写入留痕非主读取通道」，更新评测配比与改动说明 |