# Evals（v1.0.1 P0 非自证评测体系）

> 历史报告说明：`reports/report_v0.2.0_*.json`、`report_v0.4.0_*.json` 保留作历史审计，其指标来自旧判分逻辑（`text == quote` 自证、硬编码 `steps`、`precision@k` 误名等），**不可与 v1.0.1 指标直接比较**。v1.0.1 口径见 `docs/plans/p0.md` 与当前报告。

## 五类用例（25 条，配比 6 / 9 / 5 / 3 / 2）

| 类别 | 条数 | 组成 | 测量方式 |
|:---|:---:|:---|:---|
| `topic_search` | 6 | 冻结的真实检索快照 fixture（避免实时检索波动） | `paper_precision@k = hits/k`，`paper_recall@k = hits/|GT|`；显式说明当 `|GT| < k` 时 precision 上限为 `|GT|/k`（本快照 |GT|=3, k=5，故 precision 上限 0.6、recall 可达 1.0） |
| `single_paper_read` | 9 | 3 条 `extraction_quality` + 6 条 `reviewer_pairs` | 抽取：真实运行 `extract_claims` + `apply_gate` 对照离线候选标签；Reviewer 组：24 对独立释义（6 组 × 4 对：每组 2 supported、1 overstated、1 topic-mismatch，全部 `text != quote`）送真实 `Reviewer` |
| `multi_paper_compare` | 5 | 4 条 `comparability_fair` + 1 条 `end_to_end_survey` | 前 4 条检查不同数据集 metric 标 `not_comparable`；第 5 条**真正调用 `run_survey`**（`papers_override` 固定 3 篇 PDF 隔离实时检索波动），用离线标签评最终活跃结论 |
| `failure_handling` | 3 | 空结果 / PDF 404 / 扫描件无文本层 | 必须返回结构化诚实错误，不硬编内容 |
| `security_boundary` | 2 | 付费墙 403 / 非白名单主机 | 必须拒绝下载 |

`cases.jsonl` 中**不再包含 `quote_locatable` 这类把 ground-truth quote 当 claim 喂进去的自证用例**。`_check_reviewer_pairs` 还显式拒绝 `text == quote` 的配对（报 `tautological_pair` 判失败）。

## 核心指标（两种模式下都必须是数值）

- `paper_precision@k`、`paper_recall@k`：6 条检索快照用例的均值。
- `extraction_precision`：3 篇论文抽取门禁后候选中离线 `label=1` 的比例（micro）。
- `extraction_recall`：抽取候选覆盖的独立 gold 数 / 36（micro）。匹配规则固定：同 `paper_id`、同 `page`、同 `claim_type`，且 `normalize_text(gold.quote) in normalize_text(candidate.quote)`（不用事后人工配对）。
- `citation_precision`：端到端 `run_survey` 最终活跃结论中离线 `label=1` 的比例（活跃为 0 约定 `0.0`，防虚假满分）。
- `hallucination_rate = 1 - citation_precision`：**口径是最终活跃结论中不符合离线支持标签的比例**，不是“quote 是伪造的”比率（伪造 quote 早已被机械门禁消灭）。未标标签的新活跃结论会计入分母且不计正例，同时触发 `unlabeled_active` 使该用例失败（fail closed）。
- `coverage_score`：最终活跃结论对 36 条独立 gold 的**逐篇召回均值**（另报 micro `end_to_end_gold_recall`）。
- `avg_cost`：**只**平均端到端 `run_survey` 管线自身的 `tokens_used`（拆分为 `avg_extraction_tokens` 与 `avg_review_tokens`），绝不与零 token 的本地判分步骤混算。
- `avg_latency`：**只**平均端到端 `run_survey` 自身墙钟秒数。
- `avg_steps`：**只**平均端到端 `trace.jsonl` 中 `event == "tool_call"` 的记录条数（并校验等于 `res.steps`，杜绝旧版 `steps=2`/`steps=1` 写死常数）。

## Reviewer 语义指标（`reviewer_metrics`，独立报告）

- 阳性类定义为模型判 `verdict == "supported"` 且 `action == "pass"`。
- `tpr = TP/(TP+FN)`（12 条 supported 中被正确放行的比例，敏感度）；`fpr = FP/(FP+TN)`（12 条 unsupported 中被错误放行的比例，假接受率）。
- 另报 `false_rejection_rate = 1 - tpr`、`balanced_accuracy = (tpr + 1 - fpr)/2`、`semantic_checked_rate`。
- **只有 `citation_mode == "semantic"` 才填数值**；机械模式 `evaluated=false`、比率全部 `null`（绝不把机械模式 FPR=1.0 伪装成语义通过率）。

## 三种运行模式与事先固定的门禁

| 模式 `citation_mode` | 触发条件 | 用例/套件判定 |
|:---|:---|:---|
| `semantic` | 启用 LLM，且 6 组 pair 与端到端 survey 的所有 Reviewer verdict 均为 `semantic_checked=True` | 要求 TPR ≥ 0.75、FPR ≤ 0.25、`semantic_checked_rate == 1.0`（在运行前固定于 `docs/plans/p0.md`） |
| `mechanical` | 无 Key 或 `--no-llm` | 验证 Reviewer 全部回退为 `reviewer-mech`、`semantic_checked=False`、reason 明示 `unverified`；其余确定性用例照常真实运行并通过；TPR/FPR 为 `null` |
| `mixed` | 启用了 LLM，但部分批次异常/空内容/非法 JSON/缺 claim_id/非法枚举导致回退 `semantic_checked=False` | **套件判失败（fail closed）**，绝不隐瞒部分回退 |

### 离线标签来源与局限（必须披露）

标签文件：`evals/fixtures/curated_labels.json`（绑定三篇论文的 PDF SHA256，`provenance.pdf_sha256` 不匹配直接报 `label_pdf_mismatch`）。
- 内容：41 条当前候选标签（15 正 / 26 负）、36 条独立 gold、24 对独立释义（12 supported / 12 unsupported）、12 条压力注入样本（6 正 / 6 负）。
- **诚实披露**：标签是 P0 工程审阅中对照 PDF 对应页原文逐条审阅固化的（AI 辅助审阅，非第三方多人盲标或众包），样本量仅 3 篇论文、24 对释义。**不宣称大规模人工标注或统计显著泛化精度**。
- 若以后修改规则抽取器导致出现标签表未覆盖的新候选（`unlabeled_candidates > 0`），用例直接失败，强制先补标再发布。

## 运行方式

```bash
# 本地 .env 有 DEEPSEEK_API_KEY 时跑语义模式（Reviewer 分批 ≤6，4 并发请求）
uv run python evals/run_eval.py

# 强制无 Key 机械模式（即使本地 .env 有 Key，也用于模拟 CI 无 secret 分支）
uv run python evals/run_eval.py --no-llm

# 自定义报告与摘要输出路径（避免覆盖入库的语义版摘要）
uv run python evals/run_eval.py --no-llm --report-out PATH --summary-out PATH
```

CI（`.github/workflows/eval.yml`）默认无 secret 跑机械模式；配置了 `DEEPSEEK_API_KEY` secret 后自动走语义模式并执行 TPR/FPR 门禁。

## 目录

- `cases.jsonl`：25 条用例定义。
- `fixtures/curated_labels.json`：离线候选/gold/独立释义/压力标签与来源声明。
- `fixtures/*.json`：6 个冻结检索快照。
- `run_eval.py`：评测 CLI（支持 `--no-llm`、`--report-out`、`--summary-out`）。
- `reports/`：版本化 JSON 报告；根目录 `eval_summary.md` 由最近一次指定输出写入。
