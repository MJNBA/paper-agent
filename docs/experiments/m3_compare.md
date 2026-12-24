# M3 对照实验报告：单 Agent 基线 vs 四角色拆分

> **⚠️ v1.0.1（P0）历史作废声明（先读这里，勿直接引用下文结论）**
>
> 经 P0 代码审计（见 `docs/failures.md` 案例 6 与 `docs/experiments/p0_ablation.md`），下文的实验设计与部分指标口径存在混淆，**不能作为“多 Agent 优于单 Agent”的因果证据**：
> 1. **基线丢弃了自己抽出的 40 条全文结论**：基线代码调用 `SingleAgent.read_paper` 实际产出了 40 条全文候选（`read_claims: 40`），但对比时**没有使用它们**，而是调用 M1 `write_review` 仅用每篇摘要首句构造 **3 条摘要结论**送审。下文“28 vs 3（+25 条全文覆盖）”比较的是两个不同结论生成器产出的句子数，不是单/多角色阅读全文的能力差。
> 2. **基线 steps=17 与延迟不可比**：基线 `steps` 来自公式推导而非 `trace.jsonl` 工具记录；基线 Reviewer 判分 `tokens=983` 与 M3 内部判分合并口径不对称，且当时解析/模型版本混杂。
> 3. **“Reviewer 主动降级 12 条”实为乱码过滤**：这 12 条主要是 `sort=True` 双栏跨列拼接乱句，Reviewer 充当了解析乱码安全网（这一点是真实有效的安全网功能，但不能证明角色拆分优于同等解析的单 Agent）；M4 列感知修复后初始 40 条全是规则 `text=quote`，Reviewer 0 拦截却消耗约 2 万 token（见 `m4_model_compare.md`）。
> 4. **`citation_precision=1.0` 是 `text=quote` 抽取式结论的平凡天花板**，不能衡量语义质量。
>
> 保留下文原始数字仅作项目演进历史存档。**有效对照请以同候选池、只替换 Reviewer 策略的 P0 消融为准：[docs/experiments/p0_ablation.md](p0_ablation.md)**。

---

- 日期：2026-12-23
- 版本：v0.3.0（实验运行时 `__version__` 尚为 0.2.0，发布时 bump）
- 协议：`docs/plans/m3.md` §4（**判分标准先固定再实现**，手册 §8.3 纪律）
- 脚本：`scripts/experiment_m3.py`
- 原始报告：`outputs/acceptance/m3_experiment_20261223-233155/report.json`（gitignored，可复现）

## 1. 实验设计

同一 query「graph retrieval augmented generation」、**完全相同的 3 篇论文**（M2 已验证可读：GFM-RAG `2502.01113`、Simple Is Effective `2410.20724`、IGMiRAG `2602.07525`）。用 `papers_override` 给 M3 臂注入同一论文集，隔离「角色拆分」这一变量；多源去重收益单独报告（§2），不混入主指标。

- **基线臂（M2 单 agent）**：SingleAgent 检索 + 逐篇 `read_paper` + M1 抽取式 `write_review`（结论=摘要首句+链接）。
- **M3 臂**：LangGraph 四角色 + Reviewer 打回循环。
- **判分（两臂完全一致，事后测量，不属于任何一臂）**：同一 Reviewer（DeepSeek `deepseek-flash`，temp=0）判定每条结论的证据可定位性与语义支持。`citation_precision = supported / 活跃结论数`；被降级「证据不足」条目不计入结论、单独统计。判分 tokens 单列，不计入臂成本。

## 2. 多源检索真实探针（同日运行）

`MultiSourceSearcher.search("graph retrieval augmented generation", max_results=5)`，`source_errors={}`（两源均健康）：

| 名次 | paper_id | 主源 | 引用数 | 来源 |
|---|---|---|---|---|
| 1 | arxiv:2408.08921 | openalex | 1138 | openalex |
| 2 | arxiv:2508.05498 (GRAIL) | arxiv | — | arxiv |
| 3 | openalex:W4411120544 (GRAG) | openalex | 439 | openalex |
| 4 | arxiv:2611.13127 | arxiv | — | arxiv |
| 5 | arxiv:2501.13958 | openalex | 399 | openalex |

merged top-5 = OpenAlex 3 + arXiv 2，**本 query top-5 跨源重叠 0**（去重键 arXiv id > DOI > 标题+年份；重叠为 0 时合并逻辑由单测覆盖）。排序 = 源内相关性名次为主、引用数降序 tie-break。OpenAlex 提供 arXiv 缺失的引用数，混合排序把高引综述顶到前列——这是多源相对单源的实际收益。

## 3. 对照实验结果（真实运行）

| 指标 | 基线（M2 单 agent） | M3（四角色） | 变化 |
|---|---|---|---|
| citation_precision | **1.0**（3/3） | **1.0**（28/28） | **0.0（M3 ≥ 基线，通过）** |
| 活跃结论数 | 3（仅摘要首句） | 28（全文证据） | +25 |
| 降级「证据不足」 | 0 | 12 | +12 |
| 重写轮数 | 0 | 1 | +1 |
| avg_steps（tool_call） | 17 | 22 | +5 |
| 臂自身 LLM tokens | 0 | 18791 | +18791 |
| 判分 tokens（单列） | 983 | （含于 M3 Reviewer） | — |
| avg_latency（墙钟，缓存命中） | 4.81s | 45.78s | +40.97s |

**通过条件满足**：M3 citation_precision ≥ 基线（1.0 ≥ 1.0）。成本/延迟/步数上升如实记录。

## 4. 诚实解读（不夸大）

1. **precision 对抽取式结论是天花板指标**：两臂结论都是「text 与 quote 逐字一致」的抽取式断言，语义支持平凡成立，故均为 1.0。该指标在本任务无法区分两臂——这是评测设计的真实局限，如实记录，不声称 M3「更准」。
2. **M3 的真实价值在覆盖与质量控制，而非抬高已触顶的 precision**：基线只取 3 条摘要首句；M3 精读全文产出 40 条候选，Reviewer 主动降级 12 条（双栏 PDF 跨列拼接的伪句），保留 28 条可定位结论，并附对比表/BibTeX/证据文件。即「以更高成本换取全文证据覆盖 + 主动剔除坏证据 + 结构化对比」。
3. **成本上升符合预期且手册允许**：手册 §7.6 明示可记录成本/延迟/步数变化，并允许结论「某些子任务不适合拆」。本实验中检索/合成是确定性的，拆分收益主要体现在 Reviewer 语义把关与多源融合，而非单步提速。

## 5. 真实发现与修复（本轮 TDD 闭环）

| 发现 | 修复 | 提交 |
|---|---|---|
| deepseek-flash 推理 token 挤占输出，13 claim 大批量返回空内容→误降级 13 条 | Reviewer 按 `reviewer_batch_size=6` 分批；LLM 异常/空内容/非法 JSON 降级机械-only（不误降级），合法 JSON 缺 id 才判证据不足 | af443b0 |
| 规则 claim 句长 300–400 时 text 超出截断 quote 覆盖→Reviewer 正确判证据不足 | 规则 claim `text=quote`（抽取式恒等，不断言超出 quote） | bba4371 |
| arXiv PDF 吞吐可降至 ~KB/s，重复下载主导耗时（850KB 耗时 8.5 分钟） | download_pdf 增加 URL 索引缓存命中，避免重复下载 | 24c46c6 |
| 双栏 PDF `sort=True` 产生跨列拼接伪句 | Reviewer 语义识别并降级（安全网生效）；列感知解析列入 M4 | 记录于偏离表 |
| GRAIL `2508.05498` abs 页 200 但 PDF 404 | 诚实报错留痕，不编造（M5 复盘素材） | — |

## 6. 复现

```bash
uv sync
cp .env.example .env   # 填入 DEEPSEEK_API_KEY（不进仓库）
uv run python scripts/experiment_m3.py
# 输出 outputs/acceptance/m3_experiment_<ts>/report.json，末行 PASS/FAIL
```

首次运行需真实下载 3 篇 PDF（arXiv 3s 间隔）；命中 `.cache/pdfs/` 后复跑显著加速。无 Key 时 Reviewer 降级 mechanical-only，实验仍可运行但语义判分缺失（precision 仅机械可定位）。