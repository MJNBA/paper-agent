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
3. **Reviewer 打回循环**：打回后 Synthesizer 最多重写两轮，第三轮仍不通过则降级为「证据不足」并保留在局限章节（上游未规定循环上限）。
4. **预算与上限**：单次运行候选论文 ≤20、精读 ≤8、引用扩展深度 ≤2，另设 token 与时间预算；全部写入 `src/paper_agent/config.py`，不硬编码在提示词。
5. **交接契约**：evidence 与 verdict 的最小字段集固定（见 architecture.md），角色之间只通过结构化产物交接，禁止全量透传上下文。
6. **追踪落地**：LangSmith 配合自写 JSONL trace 双通道，无 LangSmith 密钥时 trace.jsonl 仍可完整复盘（上游未规定实现方式）。
7. **eval 前移与配额**：M2 即固化 10 条可定位 claim 的 eval 雏形，M4 补齐 ≥20 条；五类条数固定为 6/6/4/3/2，失败处理与安全边界不得省略。
8. **单仓库策略**：只开一个主仓库；可选的 paper-agent-skills 仓库必须等 M4 跑通后再考虑。
9. **.gitignore 修正**：样例 run 白名单写为 `outputs/*` + `!outputs/sample-run/`；字面的 `outputs/**` + `!outputs/sample-run/**` 因 git 父目录排除规则无法重新包含子文件（偏离记录见 docs/plans/m0.md）。
10. **技术栈收敛**：上游为并列备选，本项目选定 LangGraph（M3 引入）、PyMuPDF 起步、SQLite + JSONL、自定义 pytest 评测、arXiv 起步；选型理由记录于 docs/plans/m0.md，后续变更留变更记录。

## 变更记录

| 版本 | 日期 | 变更 |
|:---|:---|:---|
| v0.0.1 | 2026-12-23 | 初版：署名上游 CC BY 4.0，逐条标注十项改动 |