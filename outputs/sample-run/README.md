# Sample Run（真实脱敏样例）

本目录是**唯一一份进仓库的样例 run**，取自一次真实的四角色 `survey` 运行（非手工编造）：

- 命令：`paper-agent survey "graph retrieval augmented generation" --top-k 3`
- run_id：`20261223-225103-293d53`（M3 验收运行，2026-12-23）
- 多源：arXiv + OpenAlex；精读 2 篇（GRAIL `2508.05498` 因 PDF 404 诚实失败，见 review.md 失败说明）

## 文件

| 文件 | 内容 |
|---|---|
| review.md | 六节结构综述（结论先行/代表论文/方法谱系/实验设置对比/局限与开放问题/延伸阅读），每条结论带 claim_id + page + section |
| comparison.csv | 长表对比，metric 行带 comparability（跨数据集 not_comparable） |
| papers.bib | BibTeX 条目 |
| evidence.jsonl | 入库 claim 与可定位证据（quote≤300 字符） |
| papers.jsonl | 检索论文元数据（含多源 sources/引用数） |
| review_report.jsonl | Reviewer 逐条判定（verdict/reason/action/round） |
| trace.jsonl | 全工具调用 trace（含 role/预算/失败留痕） |

## 合规

- **无 PDF 原文、无密钥**：PDF 仅缓存于 `.cache/pdfs/`（gitignored）；密钥只走 `.env`。
- quote 均为≤300 字符短引用（版权合规，手册 §10.1）。
- 其余运行输出位于 `outputs/paper-agent/<run-id>/`，被 `.gitignore` 忽略，不进仓库。