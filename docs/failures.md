# 失败复盘（真实案例）

本项目把失败当作工程证据而非污点。以下均为真实运行中暴露的问题，含根因、修复与验证。每个案例对应可追溯的提交。

## 案例 1：arXiv 元数据存在但 PDF 缺失（GRAIL）

- **现象**：检索「graph retrieval augmented generation」时 GRAIL（`2508.05498`）常居 arXiv 相关性前列，abs 页 HTTP 200，但 `https://arxiv.org/pdf/2508.05498`（裸 id 与 v2）均返回 **404**。
- **根因**：arXiv 元数据与 PDF 文件并非强一致——论文条目存在不代表 PDF 已托管/可下载。
- **修复**：下载工具对非 200 返回结构化 `http_error`，**不编造内容**；`survey` 把失败论文记入 `paper_errors` 并在综述中诚实说明，其余论文正常精读。
- **验证**：真实 survey 中 GRAIL 进入 top-3 时 `paper_errors` 留痕、综述不出现 GRAIL 的伪造结论；失败处理类 eval case（`fail-002` pdf_404）固化此路径。
- **教训**：检索命中 ≠ 可精读。流水线必须把「下载失败」当作一等公民，诚实降级而非硬抽。

## 案例 2：推理模型空回复导致批量误降级（deepseek-flash）

- **现象**：M3 首次真实 survey 中，Reviewer 对某篇 13 条 claim 的批量调用返回**空内容**，13 条好 claim 被误判「no verdict returned」并降级。
- **根因**：`deepseek-flash` 是混合推理模型，completion tokens 先被内部 reasoning 消耗；`max_tokens=2000` 被 reasoning 耗尽，留给可见输出的额度为 0 → 空回复。大批量（13 条）加剧挤占。
- **修复**（提交 `af443b0`）：① Reviewer 按 `reviewer_batch_size=6` 分批；② `max_tokens` 升至 8000；③ LLM 异常/空内容/非法 JSON → 该批降级 **mechanical-only pass**（机械可定位即放行，显式标注语义未核验），**不再误降级**；合法 JSON 缺 id 才判 insufficient_evidence。
- **验证**：新增专项测试（空内容降级、分批 chunking）；修复后真实 survey 误降级消失。M4 隔离探针实测 v4-pro 单次 reasoning 130 vs flash 224，更省但仍推理——故根除靠分批+降级而非换模型。
- **教训**：推理模型的「输出预算」必须为 reasoning 留余量；LLM 失败要降级到确定性下界，绝不能把工具故障转嫁成对证据的否定。

## 案例 3：双栏 PDF 跨列拼接伪句（sort=True）

- **现象**：M3 对照实验中 12 条 claim 被 Reviewer 降级，理由多为「two-column OCR interleaving」「quote interleaves unrelated fragments」——quote 确实是页面子串（骗过机械门），但语义是左右栏交叉拼接的乱句。
- **根因**：`parse_pdf` 用 `page.get_text("text", sort=True)`，对双栏版面按 y 排序会把左栏行与右栏行交叉拼接，产生不连贯伪句。机械门只查「quote 是否真实子串」，查不出「是否支持结论」。
- **修复**（提交 `944bdc4`）：列感知解析——按 block x 坐标区分全宽/左栏/右栏，双栏页按「全宽块→左栏整列→右栏整列」读取，单栏页回退 sort=True。
- **验证**：新增双栏不交叉测试；M3 协议复测**降级 12→0**，候选 40/40 全部可定位且语义支持。既有 10 条 ground truth 的 quote 仍可定位，section 映射按 §8.3.6 刷新（abstract 更准确）。
- **教训**：机械校验消灭伪造证据，语义校验消灭断章取义/拼接，二者分工不可替代；版面解析质量直接决定证据质量。

## 案例 4：arXiv PDF 吞吐骤降，重复下载主导耗时

- **现象**：对照实验中 850KB PDF 下载耗时 8.5 分钟（~1.7KB/s），重复下载同一 PDF 主导总耗时。
- **根因**：下载器无下载前缓存查询，每次真下载；arXiv PDF 吞吐在高频请求后可降至 KB/s。
- **修复**（提交 `24c46c6`）：URL 索引缓存命中（`.cache/pdfs/url_index.json`），相同 URL 直接返回已缓存 sha 文件，跳过网络。
- **验证**：缓存命中跳过网络/跨实例持久化测试；复跑实验显著加速。

## 案例 5：LLM 释义 ground truth 超出证据覆盖（以及它的副作用）

- **现象**：M4 语义评测中 LLM 释义 case（m2-007/008）被 Reviewer 判 unsupported——claim_text 断言了 quote 片段未包含的主语/内容。
- **根因**：释义超出其 fragment quote 的覆盖范围（与 M3 规则 claim text>quote 同类问题）。
- **当时修复**（提交 `bba4371` + M4）：规则 claim `text=quote` 抽取式恒等；eval ground truth 按 §8.3.6 对齐为 `text=quote`。
- **P0 事后复盘（重要副作用）**：对齐消除了「断言超出证据」，却同时把测试集里全部 10 条用例变成了 **`text == quote` 逐字自证**（Reviewer 回复「quote 与 claim 逐字相同」），导致语义指标退化为必然 1.0 的天花板。当时属于在“消除超证据断言”时过度修正了测试分布。教训：ground truth 应当由**独立忠实释义**构成，而不是让答案抄题干（见案例 6）。

## 案例 6：评测自证循环与对照实验基线混淆（v1.0.1 P0 核心复盘）

- **现象**：v1.0.0 README 与 `docs/resume.md` 报告了异常漂亮的指标：`citation_precision = 1.0`、`hallucination_rate = 0.0`、`coverage_score = 0.8`、`avg_cost = 181.28`、`avg_steps = 1.4`、`avg_latency = 1.29s`；M3/M4 对照实验宣称“单 Agent vs 多 Agent 28 vs 3 条结论、Reviewer 降级 12→0”。
- **根因（逐项代码审计）**：
  1. **自证循环**：`eval.py` 的 `_check_quote` 只拿预写的 `evidence.quote` 和 `claim_text` 判分，从未调用 `extract_claims` 或 `run_survey`；10 条 `m2-001..010` 的 `claim_text == quote` 为 10/10 完全相等，Reviewer 必然判支持。
  2. **指标名不副实**：`hallucination_rate` 实际是 `1 - 可定位quote占比`（不可定位率）而非语义不支持率；`coverage_score=0.8` 是 claim_type 种类覆盖比例而非真实召回；`paper_relevance@k=0.6` 实际是 `hits/k`（已知相关 3 项全命中时 recall=1.0，precision@5 上限本来就是 0.6）。
  3. **硬编码步骤与成本稀释**：handler 里写死 `steps=2`/`steps=1` 算得 `avg_steps=1.4`；`avg_latency` 是判分函数自身耗时均值而非 survey 端到端；`avg_cost` 把仅 10 条判分用例的 4532 判分 token 除以全部 25 条用例得到 181.28。
  4. **对照基线张冠李戴**：`scripts/experiment_m3.py` 基线先用 `SingleAgent.read_paper` 抽了 40 条全文 claim，随后**丢弃这 40 条**，改调 M1 `write_review` 用摘要首句生成 **3 条结论**送审；`steps=17` 是硬编码常数。M3 臂最初被降级的 12 条其实是双栏跨列拼接乱句，Reviewer 实质当了乱码过滤器。
  5. **抽取规则本身的结构偏差被 1.0 掩盖**：`extract_rules` 按页序先到先得、单类满 3 条即停、总候选满 15 即整体返回，导致候选几乎全部挤在论文前 4 页（引言动机句/前人背景），真正的方法/指标/局限章节大量在后文；`metric` 正则含 `improves?`、`dataset` 含 `corpus` 使动机句与索引构建句被误标类型。
  6. **图语义与留痕偏差**：Reviewer 循环实际是 `demote` 移出活跃集 + 确定性重渲染，**没有改写文本**；`finalize` 强制降级时手拼覆盖 `review.md` 且 `comparison.csv` 一直把 `claims + demoted` 一起传入对比与数据集上下文计数，导致被降级 metric 会把活跃 metric“配”成 `comparable`；`source_errors` 与 `outcome.rejected` 在图中被丢弃；Reviewer 收到 `text=quote` 且 prompt 不看 `claim_type`，把错误类型、代词残句一概放行。
- **修复（v1.0.1，全部先写计划再改代码）**：
  - 先写并提交 `docs/plans/p0.md` 固定指标公式、标注 rubric、H1–H3 假设和门禁（TPR ≥ 0.75、FPR ≤ 0.25），先于代码实现（commit `58c6b46`）。
  - 构建 `curated_labels.json`：41 条真实候选独立标签（15 正/26 负，真实规则候选精确率仅 **0.3659** 而非 1.0）、36 条独立 gold、24 对独立释义（12 supported + 6 overstated + 6 topic-mismatch，全部 `text != quote`）与 12 条压力注入样本。诚实披露为 AI 辅助逐条审阅小样本，不伪称外部多人盲标。
  - 重写 `eval.py`：真实调用 `extract_claims` + `apply_gate` 与 `run_survey`，最终结论质量用离线标签评（不由 Reviewer 自评），步数从 `trace.jsonl` 的 `tool_call` 实测并与 `res.steps` 校验一致，成本/延迟只统计端到端 survey 并拆分抽取/审查 token。
  - Reviewer prompt 加入严格蕴含（允许忠实释义）+ `claim_type` 类别匹配 + 连贯性/代词检查 + 非支持 verdict 禁止 pass；缺 id/非法枚举标 `semantic_checked=False`；批内默认 4 并发请求并按序归并。
  - 图层补齐 `filter_rounds` 与 `extraction_tokens`/`review_tokens` 拆分、`source_errors` 与 `rejected.jsonl` 落盘、reviewer 预算前置守卫；`comparison.csv` 只统计活跃结论；finalize 统一走同一渲染函数。
  - 无 Key CI 不再虚报语义准确率，而是验证机械降级契约（TPR/FPR 为 `null`）；LLM 开启若部分回退则判 `mixed` 直接套件失败。
  - 公平消融改为同候选流只换三种 Reviewer 策略（`gate_only` / `full_reviewer` / `selective_reviewer`），并在 Reviewer 第 0 轮入口核验输入 `claim_id` 集合严格相等（见 `docs/experiments/p0_ablation.md`）。
- **验证**：`pytest` 全量通过（含非自证、强制降级后产物一致、降级项不污染可比性判定、无 Key 机械契约、部分回退 `mixed` 失败等专项测试）；无 Key 机械模式与本地真实 DeepSeek 语义模式均产出可复算报告（语义实测数据见 `evals/reports/report_v1.0.1_p0_semantic.json` 与 `evals/eval_summary.md`）。
- **教训**：**一个分数高到不真实的指标，第一嫌疑不是系统太强，而是测试集在抄答案。** 主动拆掉自己的自证指标、承认规则抽取精确率只有 0.37，比保留一个经不起追问的 1.0 更能说明工程能力。

## 案例 7：API 欠费（HTTP 402）触发安全降级，险些污染消融假设结论（v1.0.1 P0 实测）

- **现象**：P0 公平消融跑到压力池 `stress__full_reviewer` 第 0 轮结束时，53 条输入全部正常完成语义核验（`semantic_checked=True`，38,114 tokens）；但从第 1 轮（2026-12-24 16:56:30 左右）起，所有 DeepSeek API 请求在约 1 秒内全部失败，随后的 `stress__selective_reviewer` 也是 3 次 API 尝试全部失败。
- **业务层表现（符合设计预期）**：`Reviewer` 按鲁棒性设计对失败批次回退 `mechanical-only pass`，并在 verdict 中显式写 `semantic_checked=False`、reason 标 `LLM call failure`、trace 写 `error_type="llm_error"`。整个 `run_survey` 不抛异常、照常产出 8 个文件——**业务容错机制完全正常工作**。
- **实验层暴露的真 bug**：
  1. 查原始响应确认为 **HTTP 402 `insufficient_balance_error`（账户余额耗尽）**，不是 429 限流或瞬时抖动，重试不会自行恢复。
  2. 汇总器最初只校验了结构公平不变量（第 0 轮输入集合一致、trace 步数一致、token 加总恒等——这三项在降级臂上也全是 True！），没有把“非策略跳过的语义降级”算进去。
  3. 结果 `stress__selective_reviewer` 报出了 **`review_tokens=0`、`injected_bad_kept=6`**：0 token 根本不是选择性策略省出来的，而是**3 次 API 尝试全部 402、0 次成功调用**；`stress__full_reviewer` 也因为有 22 条第 1 轮未核验项被机械放行而自然精确率失真（0.833 vs 干净自然臂的 0.929）。如果直接跑 `--summarize`，会把 H2（省 token）判成“通过”、H3 判成“未通过”——两个结论都建立在欠费假象上。
- **顺手挖出的标签真错误**：`stress__full_reviewer` 干净的第 0 轮把 6/6 条注入坏断言全部拦下，却 `revise` 了 2 条预期为 `supported_paraphrase` 的样本；读 reason 发现模型写的都是“quote 支持这句话，但你给的 `claim_type` 是 `method`，它表达的是实验结果/局限性”。核对 fixture 发现 `stress-sub-04` 和 `stress-igm-04` 的 `claim_type` 确实标错了。这同时证明了两件事：Reviewer 的类别检查真的在工作；离线标签自己也可能是错的。
- **修复**：
  1. 实验汇总器新增 `llm_complete` 硬前提：每次从各臂 `review_report.jsonl` 重算**非 `ablation:selective-skip` 的 `semantic_checked=False` 数量**，非 0 即标 `llm_complete=False`。降级臂单独放进“故障留痕表”展示，**H1–H3 在臂不完整时输出 `evaluated=false, passed=null`（未评估，不判过也不判不过）**，并给出只重跑受污染 2 臂的 `--arm ... --arm ... --summarize` 命令（`tests/test_ablation.py` 固化契约测试）。
  2. 修正这 2 条压力样本的 `claim_type`（`method` → `metric` / `limitation`），`claim_id` 因只哈希 `paper_id|quote` 保持不变；12 条重新跑真实 `apply_gate` 全部 0 拒绝通过；修正记录写入 `provenance.stress_claim_type_corrections_20261224` 与 `docs/plans/p0.md` §7，历史 run 的 verdict 文件不做任何篡改。
  3. 在确认 402 后立即停止所有非必要 LLM 请求（不再盲目重试消耗账户/时间）。
- **核心教训（可直接用于面试回答）**：**“系统降级跑通”不等于“产出可用于质量评估”。** 生产系统靠降级保证可用性是对的，但任何消费这些结果的下游系统（评测器、A/B 实验平台、监控看板）都必须读取并强制处理降级标记（如 `semantic_checked=False`），否则故障期间的兜底输出会被误读为业务策略本身的效果。
  - **后续闭环**：充值恢复后补跑了受影响的 2 个臂，6 臂全部通过 `llm_complete` 硬门禁后才完成 H1–H3 正式评估（结果：H1=通过、H2=通过、H3=通过），首次降级报告留存在 git 提交 `d006e6f`。

## 复盘方法论

先聚类失败模式再打补丁（§8.3.3），优先修最高频模式；每次改动跑全集；保留版本化记录；判分标准先固定再改实现。失败案例同时转化为 evals 的失败处理/安全边界用例，使回归可被自动捕捉。