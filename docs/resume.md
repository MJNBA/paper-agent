# 简历表述与面试准备（v1.0.1 P0 校准版）

> 原则：**只写代码里真实跑过、产物里查得到的数字；每个指标都能说清分子分母与测试边界。**
> 本文已废弃 v1.0.0 的 `citation_precision=1.0`、`hallucination_rate=0.0`、`coverage_score=0.8`、`28 vs 3` 等自证或混淆结论。旧口径作废原因见 `docs/failures.md` 案例 6 与 `docs/experiments/p0_ablation.md`。

## 简历上的项目定位

**定位一句话**：证据可追溯的**文献研读多 Agent 工程项目**（LangGraph 代码编排 + 确定性工具流水线 + 独立语义 Reviewer + 离线判据评测），**不是**“企业级向量 RAG”项目，也不是已上线的生产微服务。

如果简历允许放两个项目，建议与 `local-rag-assistant`（本地知识库 RAG）**并列展示、分工互补**：用 `local-rag-assistant` 讲 RAG 检索深度（chunk、BGE、BM25+RRF+MMR、拒答阈值），用 `paper-agent` 讲多角色编排、证据可溯源、Reviewer 语义把关与**评测/实验诚实性**。两者不要生硬合成一个“什么都有”的大单体。

## 简历可直接替换的表述

### 版本 A：一段式（约 220 字）

> 构建证据可追溯的论文研读多 Agent 系统（Python / LangGraph / PyMuPDF / SQLite / DeepSeek），编排 Searcher、Reader、Synthesizer、Reviewer 四角色，实现 arXiv+OpenAlex 双源去重（部分源失败降级留痕）、双栏列感知 PDF 解析、URL→SHA 下载缓存与 20–300 字页内证据门禁；Reviewer 按 batch≤6 并发核验结论语义与类别一致性，不通过项降级为「证据不足」而非改写文本。主动审计并废弃早期 `text=quote` 自证评测与硬编码步数，基于离线审阅标签（41 候选/36 gold）与 24 对独立释义（全部 text≠quote）重建评测：小样本释义集 TPR=1.0、FPR=0.0，端到端结论不支持率由机械全放的 63.4% 降至 7.1%（13/14），并如实报告召回与 token/延迟代价；GitHub Actions CI 在无 Key 时校验机械降级契约、不虚报语义指标。

### 版本 B：分点式（推荐放项目栏 4 条）

- **多角色证据编排与可追溯产物**：基于 LangGraph 拆分 Searcher / Reader / Synthesizer / Reviewer 四阶段（代码编排 + 确定性工具调用，非模型自由调工具），输出 8 类产物（`review.md`、`comparison.csv`、`papers.bib`、`evidence.jsonl`、`review_report.jsonl`、`trace.jsonl`、`rejected.jsonl` 等），每条结论绑定 `paper_id / page / section / quote` 与唯一 `claim_id`。
- **证据解析、门禁与降级安全网**：实现双栏列感知 PDF 解析（全宽→左栏→右栏），消除跨列拼接乱句；接入 `URL→sha256` 缓存（暖缓存实测 3/3 命中、0 HTTP 请求）与页内 quote 子串门禁；Reviewer 输入为 `claim_type + claim + quote` 做严格语义审查，失败降级到 `mechanical-only` 并显式写 `semantic_checked=False`，绝不冒充已核验。
- **主动拆解自证评测并重建外部判据（核心差异化）**：审计发现旧评测 10/10 为 `text==quote`、步数硬编码、成本被零 token 用例稀释、M3 对照基线丢弃 40 条全文结论改用 3 条摘要句。重写评测为真实调用 `extract_claims` 与 `run_survey` + 离线标签复算，指标公式与门禁（TPR≥0.75、FPR≤0.25）先于代码提交固定，未标标签样本自动 fail-closed。
- **成本/延迟/质量权衡量化与公平消融**：在 Reviewer 层加入有界并发（默认 4 路批调用，按序归并 verdict）与分阶段 token 留痕（`extraction_tokens + review_tokens = tokens_used`），实测 41 条全量初审墙钟约 91.5s；设计只替换 Reviewer 策略（机械门禁全放 / 全量语义审查 / 选择性送审）的同候选池消融与 H1–H3 预注册假设检验，量化语义质量收益对应的 token、延迟与误杀成本。

- **同候选池公平消融（6 臂全部语义完整）与实验完整性护栏**：设计 `gate_only` / `full_reviewer` / `selective_reviewer` 在完全相同的输入候选池下对照（结构不变量与 `llm_complete` 校验全过，H1=通过、H2=通过、H3=通过）：全量审将压力注入坏断言压到 0/6（门禁对照 6/6），选择性送审节省 83.2% Reviewer tokens（57386→9657）但因跳过 `text=quote` 规则句而漏掉自然池全部类别误标（自然精确率仍 0.3659 vs 全量 0.9286），并给汇总器加上 `llm_complete` 门禁拒绝把降级结果计入策略对比。

**可单列的真实数字卡片**（v1.0.1 实测，`deepseek-v4-pro`）：
- 单元/契约测试：**133 项全绿**；25 条五类评测：语义模式与无 Key 机械模式均 **25/25 通过**。
- Reviewer 独立释义对（n=24，12 supported + 6 overstated + 6 topic-mismatch，全部 `text≠quote`）：**TPR=1.000（12/12），FPR=0.000（0/12）**，`semantic_checked_rate=1.0`（AI 辅助审阅小样本，面试主动交代非外部多人盲标）。
- 端到端固定 3 篇 PDF（41 条规则候选）：离线标签支持率由机械全放的 **15/41 = 36.59%** 提升至 Reviewer 过滤后的 **13/14 = 92.86%**，结论不支持率（报告内 `hallucination_rate` 口径）从 **63.41%** 降到 **7.14%**。
- 对应代价（如实说）：Reviewer 过滤共降级 27 条，其中误杀 2 条离线正例候选；独立 gold 覆盖从 11/36（30.56%）微降到 10/36（27.78%）；单次端到端 survey 消耗 **45,850 Reviewer tokens**（抽取阶段规则全覆盖、0 token）与 **204.0s** 墙钟，trace 实测 **27 步**工具调用（无 Reviewer 机械模式为 21 步、0 token、1.67s）。
- 规则抽取基线本身的真实水平：候选精确率 **0.3659**（15/41），独立 gold 召回 **0.3056**（11/36）——这也是当前项目最明确的下一步优化方向（抽取覆盖，而非加更多审查轮数）。

## 面试官按“企业四条标准”深挖时的标准回答

### 1. 完整 AI 工程能力：为什么用多角色 Agent，为什么不用传统流程/单 Agent？为什么 Tool 这样设计？

- **哪里用 LLM、哪里不用 LLM 是分得很清楚的**：检索、下载缓存、PDF 解析、正则候选抽取、页内 quote 门禁、综述/对比表渲染全部是**确定性 Python 代码**；只有两处用 LLM——`extract_claims` 对规则完全没抽到的 `claim_type` 做补盲（单篇最多 1 次调用），以及 `Reviewer` 做引用是否支持结论的语义蕴含判断（LLM 不可替代，因为正则判断不了“过强断言/跑题/类别不符”）。
- **为什么拆四个角色边界而不是一个上下文全塞**：四种输入上下文不同——检索只需标题/摘要/引用数，解析要整页块坐标，合成只需要已校验 claim，Reviewer 只需 `claim + quote + claim_type`。拆开让每段 token 预算可控、出错能通过 `trace.jsonl` 的 `role` 字段定位到具体阶段（例如 GRAIL `2508.05498` PDF 404 只记 `paper_errors`，不污染其他论文结论）。
- **诚实边界（加分项）**：当前图是**代码编排的确定性流水线**，工具由节点函数调用，不是模型 Function Calling 自主选工具；`planner` 只做状态初始化。工具输入输出统一走 Pydantic schema（`Paper`、`Claim`、`Verdict`、`SearchResult`），失败返回结构化 `ToolError`（类型 `http_error`/`paywall`/`parse_error`/`timeout`/`invalid_input` 等）而不是抛裸异常中断全链。`CitationExpander` 已写但未接入默认 `survey` 图，README 已明确声明。

### 2. RAG 深度怎么讲？（这个项目与 local-rag-assistant 怎么分工，绝不混淆）

- **主动承认 paper-agent 当前不是向量 RAG**：没有 chunk、Embedding、向量库、BM25 或 Rerank；证据定位是“PDF 页解析 + 正则候选 + quote 子串校验”。SQLite 只用于 claim/verdict 的持久化写入留痕，下游节点从内存 state 交接，不把 SQLite 吹成向量检索库。
- **paper-agent 能体现的证据工程细节**：
  - **文档解析深度**：双栏 `sort=True` 跨列拼接产生“quote 真在页上但语义是乱码”的伪证据（实测 12 条被 Reviewer 当乱码过滤），修复为按块 x 坐标分全宽/左栏/右栏后乱码归零。
  - **增量与缓存生效机制**：PDF 按 `URL→sha256` 落盘索引，新实例从磁盘重读索引，暖运行 0 网络下载。局限是没有 TTL/ETag 刷新策略（若 arXiv 同 URL 更新版本需清缓存或加版本号 URL，诚实说改进方案）。
  - **检索质量怎么报**：冻结检索快照 6 题，每题标 3 个相关项、k=5，所以 `Precision@5` 上限只有 0.6、`Recall@5` 达 1.0（纠正旧版把 0.6 当“相关性差”的误读）。部分检索源失败保留另一源结果并记录 `source_errors`。
- **真正的向量检索 RAG 能力展示在姊妹项目 `local-rag-assistant`**（已上线 GitHub，源码核实）：本地 BGE（`bge-small-zh-v1.5`，fastembed ONNX 推理）+ 自实现 BM25 → RRF 融合 → 稠密相似度阈值过滤 → MMR 多样性（候选池 20 取 top-4），带原生 Function Calling（AST 白名单安全计算、10 条消息历史上限）与拒答机制。它自身 README 也诚实写了局限（19 篇文档/46 chunks 小样本、NumPy O(N) 暴力扫描无 ANN、未接 Cross-Encoder Reranker、Agent 缺端到端 benchmark、LLM-as-Judge 上下文含答案导致 faithfulness 偏高）。

### 3. 工程化：超时、Tool 失败、上下文变长、成本、日志监控具体怎么做？

- **模型超时/空回复/格式错误**：Reviewer 异常、空 content、非法 JSON 都走 `mechanical-only pass`（保留机械可定位句但标 `semantic_checked=False`），**绝不把 LLM 工具故障当成结论错误而误杀好证据**；分批 ≤6 且 `max_tokens=8000` 防 reasoning 挤占输出；`reviewer_concurrency=4` 控制并发上限防打爆接口。
- **缺 id 或模型乱输出枚举怎么办**：该条判 `insufficient_evidence / revise` 且 `semantic_checked=False`；若模型给 `unsupported` 却写 `action=pass`，代码强制改 `revise`（安全兜底）。在评测层面，只要出现任何 `semantic_checked=False` 的回退，`citation_mode` 就是 `mixed` 并判套件失败（CI 如实报错，不把降级结果当语义成绩）。
- **Tool 失败降级与幂等留痕**：PDF 下载有请求间隔（默认 3s）、`max_retries=3` 重试、50MB 大小上限、host 白名单和付费墙拦截；缓存命中直接复用 sha 文件跳过下载。单源检索失败不拖垮全局（`source_errors` 留痕），单篇精读失败不拖垮整批（`paper_errors` 留痕）。
- **上下文与 Memory 怎么控**：角色间只传各自需要的结构化字段（Reader 不把 35 页全文塞给 Synthesizer，Reviewer 只看 claim+quote+type 而非全文）；抽取输入截断 `llm_input_max_chars=12000`、quote ≤300 字符、单篇候选上限 15 条；history 类长记忆在当前 survey 里靠有界 state（最多 2 轮过滤、精读 ≤8 篇）而不是无限追加。
- **Token 成本与预算护栏**：成本拆成 `extraction_tokens`（补盲，实测 0）与 `review_tokens`（实测 45,850）分别累加，`tokens_used` 恒等于二者之和；墙钟预算 `run_budget_s` 与 token 预算 `run_budget_tokens` 在 reader 每篇前和 reviewer 发请求前都检查，超预算记录 `budget_truncated` 并跳过超额 LLM 调用。
- **日志与 trace**：每次工具调用写 `trace.jsonl`（`event="tool_call"`，含角色、参数摘要、`duration_ms`、结果数、`error_type`），同时写 `llm_usage`（分阶段 token）与 `run_start`/`role_start`/`role_end`/`budget_truncated`/`run_end` 事件；`res.steps` 必须等于 trace 中 `tool_call` 条数（评测强制校验）。LangSmith 是 LangGraph 传递依赖，环境显式设 `LANGSMITH_TRACING=true` 可自动上报，但项目未做显式封装，**本地 JSONL 是权威复盘通道**。

### 4. 产品思维：为什么必须用 Agent？规则引擎能不能替代？效率/收益能覆盖成本吗？

- **哪里规则就够、哪里规则不够**：PDF 下载缓存、页内 quote 校验、去重、生成 BibTeX/CSV、综述模板排版**规则完全够用**，项目全部用确定性代码做，绝不用 LLM 烧 token 写格式化文本。规则解决不了的是**“原句确实存在，但它是否支持这条结论的语义与类型”**（例如 quote 说 3 个数据集达到 SOTA，释义却吹成 20 个基准全面超越基线——离线评测里这类过强断言 Reviewer 100% 拦下，机械门禁 100% 放行）。
- **Reviewer 到底提了多少效率？诚实回答：它不替代人工，目前也没有用户侧计时实验。** 它能证明的是**证据质量过滤率**与**审查成本**：在 3 篇真实论文上把机械假阳（类型/语义负例）从 26/41（63.4%）降到 1/14（7.1%），代价是 45,850 tokens、约 3.4 分钟和 2/15 的正例误杀。当前**规则抽取阶段漏抽严重**（36 条金标准只抽到 11 条），这意味着靠加 Reviewer 只能提纯已有的 41 条，补不了后文缺失信息。

**收益能不能覆盖成本？用自然池+压力池 6 臂完整对照回答**：纯门禁（`gate_only`）0 Reviewer token，但自然池离线精确率只有 **36.59%**、压力坏断言 6/6 全漏；全量语义 Reviewer 把自然精确率提到 **92.86%**、压力坏断言压到 **0/6**，代价是自然池约 4 万 tokens / 约 170–204 秒、压力池 57386 tokens，以及误杀 2 条自然正例候选；选择性送审在压力池把 Reviewer tokens 从 57386 降到 **9657（省 83.2%）**，注入池精确率达 **1.0000**，但因为跳过全部 `text=quote` 句而保留了 26 条自然类别误标，整体活跃精确率只有 **0.4468**（H1=通过、H2=通过、H3=通过）。所以产品结论是：**预算充足且要求高纯度时用全量审；要省成本必须改进选择性触发条件（引入规则弱命中/低置信特征），单纯看 `text != quote` 会放过正则误标**。

### 5. 如果面试官问：“你简历里怎么有个指标从 1.0 变成了 0.93，是不是退步了？”（最强叙事）

> 不是系统退步，而是尺子从橡皮筋换成了真尺子。早期 `citation_precision=1.0` 是因为测试样本全部满足 `text == quote`——把原句原封不动抄作结论，Reviewer 当然判 100% 支持；同时步数是代码写死的 `steps=1/2`。我后来对照源码审计发现了这个问题，先提交固定的评测计划（公式、rubric、TPR/FPR 门槛写死在跑模型之前），再建立 41 条独立标签和 24 对 `text≠quote` 的释义测试，重新测得：规则候选本身在离线标签下只有 36.6% 是符合类型与语义要求的；加上 Reviewer 后，最终保留结论的真实支持率达到了 92.9%，而独立释义对 TPR=1.0、FPR=0.0。我也把代价和误杀数字（2 条正例被误杀、45.8k tokens）一起放进 README。这个发现-证伪-重建的过程，比保留一个 1.0 更能代表我做工程的方式。

### 6. 工程化实战追问：“你项目里真的遇到过线上/外部服务故障吗？怎么处理的？”（讲 402 余额耗尽这件事）

> 有，而且是在跑预注册消融实验时真实撞上的，比任何编造的面试答案都实在。跑到压力池多轮实验时，DeepSeek API 突然开始返回 HTTP 402 Insufficient Balance（账户余额耗尽）。
> 第一层——**业务层容错是过关的**：我们的 Reviewer 在超时/非 200/空内容/非法 JSON 时都设计了回退路径——回退为本地机械可定位 pass，同时给每条 verdict 打上 `semantic_checked=False`、reason 明确写 `mechanical-only: ... LLM call failure`，trace 里写 `error_type=llm_error`，绝不谎报“已做语义核验”。所以主流程没有抛异常中断，照常产出了 8 个文件。
> 第二层——**我却发现实验汇总器差点把“容错”变成“假数据”**：选择性送审策略那晚本来把 12 条非抽取式压力样本都送进了 LLM（符合策略规则，没有漏送），但因为欠费 3 次 API 调用全部 402 失败，回退成了机械放行，于是落盘指标出现了 `review_tokens = 0`、`bad_kept = 6`——如果只看汇总数字，不看降级标记，就会误以为“0 token 是选择性送审策略本身省出来的”，得出完全错误的策略结论。
> 第三层——**修法是把“业务可用”与“实验有效”分开判**：我给消融汇总器加了 `llm_complete` 硬门禁：每次汇总重新读各臂的 `review_report.jsonl`，只要非“策略主动跳过”的条目里存在任何 `semantic_checked=False` 的降级记录，这一臂就标记 `llm_complete=False`——保留原始数字放在故障留痕表里供复盘，但**严禁进入 H1–H3 假设检验**，假设状态输出 `null`（未评估）而不是通过或失败，并给出一键断点重跑剩余 2 个臂的命令。此外我还借此审计出 fixture 里 2 条压力样本的 `claim_type` 标签写错了（Reviewer 明确指出“内容支持但类别不符”），我把标签修正写进了 `provenance` 审计记录，同时保留历史 trace 不篡改。充值恢复后已完成补跑并正式评估：我用 `--arm` 只重跑了受影响的 2 个臂，6 臂全部满足 `llm_complete=True` 后才输出 H1–H3 正式结论（首次 402 部分报告保留在 git 提交 `d006e6f` 供追溯）。
> 这件事让我对工程化的理解深了一层：**系统能扛住故障继续跑，不代表它的产出还能用来做质量结论；业务降级路径必须显式打标，下游消费者（尤其是评测器）必须消费这个标记**。

## 面试红线（绝对不要说的几句话）

- ❌ 不要说“引用准确率 100%、幻觉率 0%、覆盖率 80%”——那是 v1.0.0 的自证口径，已作废。
- ❌ 不要说“实验证明多 Agent 比单 Agent 结论多 28 vs 3、覆盖提升 9 倍”——旧基线丢弃了 40 条全文结论只用了 3 条摘要句，因果不成立。
- ❌ 不要说“Reviewer 把打回的结论用 LLM 重写到合格”——代码从不改写文本，只做 `demote` 降级过滤 + 确定性重渲染。
- ❌ 不要说“labels 是多人盲标人工标注的金标准”——是 AI 辅助逐条对照原文审阅的小样本（3 篇论文、24 对释义）。
- ❌ 不要说“接了 LangSmith 监控”或“接入了引用扩展”“做了向量数据库 RAG”——都按本文上方真实边界回答。
- ❌ 不要笼统吹“选择性送审全面优于全量审、任何场景都省 token 又零误杀”——实测三假设是 **H1=通过、H2=通过、H3=通过**；选择性送审省 token 的前提是跳过全部 `text=quote` 句，这在自然池漏掉了全部 26 条类别误标，必须同时讲它的适用边界。
