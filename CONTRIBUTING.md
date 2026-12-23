# 开发流程

## 纪律链（源自 obra/superpowers）

```text
brainstorming → writing-plans → using-git-worktrees → executing-plans
→ test-driven-development → systematic-debugging
→ requesting-code-review / receiving-code-review
→ verification-before-completion → finishing-a-development-branch
```

三条硬规则：

1. 未写计划不动手写实现，未通过验收不合并主分支。
2. 每条综述结论必须携带可定位证据，无证据的断言显式标注为不确定。
3. 密钥、受版权保护的 PDF 原文一律不进仓库。

## 里程碑流程

```bash
git checkout -b feat/mX-<name>
# 1. 先写 docs/plans/mX.md：任务拆分、验收条件、风险
# 2. 先写测试再写实现（TDD）
# 3. 小粒度提交：一个工具 / 一个角色 / 一组测试一个 commit
git commit -m "feat(tools): ..."
# 4. 推分支开 PR（gh CLI 或 GitHub MCP 均可）
git push -u origin feat/mX-<name>
# 5. 按 docs/acceptance.md 对应行验收，通过后合并（保留 merge commit）
# 6. 打 tag 并推送
git tag -a vX.Y.Z -m "..."
git push origin main --tags
```

禁止一个里程碑一个巨型 commit；提交历史是工程习惯的直接证据。

## 编码 agent 插件安装（可选）

两个上游 skill 仓库是知识来源，不是本项目的代码依赖。

langchain-skills（框架级实现指导，重点是追踪与评测）：

```bash
# Claude Code
/plugin marketplace add langchain-ai/langchain-skills
/plugin install langchain-skills@langchain-skills
# 跨工具（Codex / Cursor / Copilot 等）
npx skills add langchain-ai/langchain-skills --skill '*' --yes --global
```

superpowers（开发流程纪律）：

```bash
/plugin marketplace add obra/superpowers
```

注意事项：

- langchain-skills 自标 early development，每个里程碑开工前确认 skill 名称仍有效；旧 skill 名已进 `skills/.legacy/` 仅作重定向，不要照旧文章配置。
- superpowers 是强意见且自动触发的；与本项目手册冲突时以手册为准，并在 `docs/plans/` 记录偏离原因。
- 第三方 skill 的 `scripts/` 会被真实执行，安装前逐个文件读一遍。

## 提交规范

- 前缀：`feat` / `fix` / `test` / `docs` / `chore` / `build`，带 scope，如 `feat(tools): add arXiv search_papers with dedup`。
- 每个 PR 对应一个里程碑，PR 描述引用 `docs/plans/mX.md`。

## 安全红线

- 密钥只走 `.env`；`.env.example` 只放键名。
- 每次 push 前检查是否误提交密钥、PDF 或大文件。
- `outputs/` 只保留一份脱敏样例 run。
- 只下载公开可访问 PDF，遇付费墙必须拒绝并记录。