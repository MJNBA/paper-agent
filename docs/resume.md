# 简历表述与面试准备（v1.1.0 服务化与工程韧性校准版）

> 原则：**只写代码里真实跑过、产物或 CI 里查得到的数字；每个指标都能说清分子分母与测试边界。**
> 本文已废弃早期 v1.0.0 的 `citation_precision=1.0`、`hallucination_rate=0.0`、`coverage_score=0.8`、`28 vs 3` 等自证或混淆结论（作废原因见 `docs/failures.md` 案例 6 与 `docs/experiments/p0_ablation.md`）。v1.1.0 新增的服务化与可靠性描述均来自本地实测与 GitHub Actions CI，**不包含本机未做的 Docker Desktop 验证、公网部署或人工效率对照实验**。

## 简历上的项目定位

**定位一句话**：证据可追溯的**文献研读多 Agent 系统**（LangGraph 代码编排 + 确定性工具流水线 + 独立语义 Reviewer + FastAPI/SSE/SQLite 任务队列服务化 + 熔断与下载安全加固 + 离线判据评测）。它不是“企业级向量 RAG”项目，也不宣称是多机高可用生产集群，但具备**完整后端服务形态、容器交付物与可量化的质量—成本权衡**。

如果简历放两个项目，推荐与 `local-rag-assistant`（本地知识库混合检索 RAG）**并列展示、分工互补**：
- 用 `local-rag-assistant` 讲 **RAG 检索深度与评测调优**（BGE 向量 + 自实现 BM25 + RRF + 可选 Cross-Encoder Rerank + MMR、按源文件 SHA256 增量索引、dev 阈值标定与拒答、FAISS ANN 延迟-召回曲线、原生 Function Calling）。
- 用 `paper-agent` 讲**多角色 Agent 编排与证据可信**（为什么只在必要处用 LLM、Reviewer 语义把关与降级边界、主动拆解自证评测）以及**后端工程化与上线韧性**（FastAPI、纯 SQLite 持久队列与租约取消、SSE 断线续传、LLM 超时/重试/三态熔断、SSRF 与慢速滴流防护、TTL/ETag 缓存、Prometheus、Docker 多阶段镜像与 CI 容器冒烟）。
- 两者**不要生硬合并成一个“什么都有”的大单体**（面试时主动说明这个取舍，本身就是架构判断力的体现）。

---

## 简历可直接使用的表述

### 版本 A：一段式（约 300 字，适合项目描述段落）

> 设计并实现证据可追溯的论文研读多 Agent 系统（Python / LangGraph / FastAPI / PyMuPDF / SQLite / DeepSeek）。代码编排 Searcher、Reader、Synthesizer、Reviewer 四角色，输出 8 类可溯源产物；Reviewer 对证据蕴含与类别做语义审查，不合格结论降级到「证据不足」而非改写文本，故障降级显式标记 `semantic_checked=False`。主动废弃早期 `text=quote` 自证评测，基于离线审阅标签（41 候选 / 36 gold）与 24 对独立释义重建评测：小样本释义集 TPR=1.0、FPR=0.0，端到端结论离线支持率从机械全放的 36.59% 提升至 92.86%（不支持率 63.41%→7.14%），并量化召回微损与 token 成本；同候选池预注册消融中选择性送审在压力池节省 83.2% Reviewer tokens。服务端基于 FastAPI + 纯 SQLite 持久队列（原子领取、心跳租约、超时重排与 fencing、合作式取消）实现 REST + SSE 断线续传与原生 HTML 演示台，落地 LLM 超时/有限重试/三态熔断（含 HTTP 402 欠费熔断防重试风暴）、可选版本化 LLM 结果缓存、PDF 逐跳重定向白名单与 DNS 公网 IP 复查（防 SSRF）、流式大小与整条链总墙钟预算、TTL/ETag 条件刷新缓存及 Prometheus 指标；提供非 root 多阶段 Docker 镜像与 Compose（可选 Prometheus profile），197 项离线单测与容器端到端冒烟在 GitHub Actions 自动验证。

### 版本 B：分点式（项目栏推荐 5–6 条，按 JD 侧重删减）

- **多角色证据编排与可追溯产物**：基于 LangGraph 代码编排（非模型自由 Function Calling）拆分 `planner → searcher → reader → synthesizer → reviewer` 与降级循环，整合 arXiv+OpenAlex 双源去重（部分源失败保留另一源并记录 `source_errors`）、双栏列感知 PDF 解析（全宽→左栏→右栏，消除跨列伪句）与 20–300 字页内 quote 门禁，固定输出 `review.md`、`comparison.csv`（仅活跃结论且约束可比性）、`papers.bib`、`evidence.jsonl`、`trace.jsonl` 等 8 个产物。
- **语义 Reviewer、降级安全网与非自证评测重建**：Reviewer 按批 ≤6 条、4 路并发核验证据蕴含/类别/连贯性，只做降级过滤不改写文本；LLM 异常/空内容/非法 JSON 或熔断触发时降级 `mechanical-only` 并显式写 `semantic_checked=False`，评测层遇到降级即判 `citation_mode="mixed"` 失败。主动审计废弃早期 `text==quote` 自证测试与硬编码步数，指标公式与阈值（TPR≥0.75、FPR≤0.25）先于代码固定，未标标签样本 fail-closed。
- **同候选池公平消融与成本/质量权衡**：设计 `gate_only / full_reviewer / selective_reviewer` 三策略在完全相同候选池对照 + `llm_complete` 实验完整性门禁（拒绝把降级结果算进策略收益）。全量审把端到端离线结论支持率从 **36.59%（15/41）提至 92.86%（13/14）**、压力池 6 条注入坏断言从 **6/6 压到 0/6**（H1 通过）；选择性送审在压力池 Reviewer tokens 从 **57,386 降至 9,657（省 83.2%，H2 通过）**、坏断言残留 0/6（H3 通过），同时如实报告其在自然池漏掉 26 条类别误标（整体精确率 0.4468 vs 0.9500）的边界。
- **FastAPI 异步任务服务、纯 SQLite 持久队列与 SSE**：实现 Q1 纯 SQLite（WAL + `BEGIN IMMEDIATE`）任务队列，`claim` 原子领取与 `worker_id` fencing（心跳/完成写入强制校验持有者）防止僵尸 worker 覆写；租约超时按 `max_attempts` 重排或判 `worker_lost`；排队取消立即生效且幂等（不执行），运行中取消通过 `cancel_check` 合作式检查点安全收尾并照常落盘 8 个产物。SSE 流持久化事件 + `Last-Event-ID`/`?since=` 断点重放 + keepalive，修复「先查事件后查状态」的双查询 TOCTOU 竞态（改为先状态后事件，附确定性回归单测）；同端口直出零外部依赖纯 HTML/JS 演示台（非 Streamlit）。
- **LLM 与外部依赖韧性（超时/重试/熔断/缓存/限速）**：关闭 SDK 隐式重试（`max_retries=0`）改由自研循环控制显式 `timeout`、指数退避抖动与 `Retry-After`（≤60s）；线程安全三态熔断器（CLOSED/OPEN/HALF_OPEN 单试探）跨 Reader/Reviewer 共享，**HTTP 402 欠费与 401 立即失败不重试但计入熔断**（避免重试风暴），429/5xx/超时重试且计熔断，400/403/404 不误开熔断；提供默认关闭、仅服务层开启的版本化 LLM SQLite 结果缓存（canonical JSON SHA256 键 + TTL，不污染评测/消融）；`HostRateLimiter` 执行 arXiv 3s 礼貌间隔。
- **下载安全、缓存新鲜度、可观测与容器交付**：PDF 下载 `follow_redirects=False` 逐跳复查白名单/scheme/端口/DNS 解析公网 IP（拦截内网与 `169.254.169.254` 元数据地址，拒绝跳零 HTTP 发出），`Content-Length` 预检 + 50MB 流式上限 + **整条链 120s 总墙钟预算**（防慢速滴流绕过 read 间隔超时），缓存支持 7 天 TTL 与 ETag/Last-Modified 条件刷新（304 复用本地文件、原子合并索引不丢键）；暴露 9 类 Prometheus 指标（队列深度、任务终态与延迟直方图、真实 token、熔断状态、缓存命中/复验、工具错误分类）；提供非 root（uid 10001）多阶段 Dockerfile、Compose（默认无 Redis，Prometheus 放 `monitoring` profile）与 GitHub Actions `eval`（离线 pytest + 机械评测）和 `docker`（真实构建镜像 + 非 root 校验 + 容器内端到端冒烟）工作流。

### 可单列的真实数字卡片（全部实测）

- **测试与评测**：`pytest` **197 项全绿**（在封禁非回环 socket 连接与外部 DNS 环境下通过，零外网依赖、禁未注入时钟的真实等待）；25 条五类非自证评测在无 Key 机械模式与 `deepseek-v4-pro` 语义模式（基线实测）下均 **25/25 通过**。
- **语义质量与代价（v1.0.1 基线语义报告，固定 3 篇 PDF）**：24 对独立释义（全部 `text≠quote`）Reviewer **TPR=1.000（12/12）、FPR=0.000（0/12）**；最终活跃结论离线支持率 **13/14 = 92.86%**（机械全放为 15/41 = 36.59%），报告口径不支持率（`hallucination_rate`）从 **63.41% 降至 7.14%**；代价是 gold 覆盖从 11/36 微降至 10/36、Reviewer 消耗 **45,850 tokens** 与 **204.0s** 墙钟（机械模式 0 token、约 2s）。
- **H1–H3 预注册消融（6 臂全部 `llm_complete=True`）**：H1 / H2 / H3 **全部通过**；选择性送审压力池省 **83.2%** Reviewer tokens（9657 vs 57386）。
- **缓存与下载实测（家庭宽带环境，单样本观测非 SLA）**：URL→SHA 基准冷 1 次 **10.42s**（3 次 HTTP），暖 3 次中位 **1.67s**（命中 3/3、0 次 HTTP，中位倍率 **6.24x**）；arXiv 真实大 PDF（4.38MB）首下 **29.34s**，过期后带条件请求获真实 **HTTP 304** 复用本地文件仅 **1.22s**；ACL Anthology PDF（702,939B）慢速滴流实测耗时 **97.41s**（约 7.2KB/s），驱动引入 120s 总墙钟预算。
- **真实非 editable 服务冒烟（干净 venv + 非仓库工作目录）**：`1.1.0` wheel 安装后运行 `paper-agent serve`，提交 `no_llm=true` 真实任务在慢速下载下 `succeeded`（约 108s，产出 14 条带页码与原文引用的活跃证据，`tokens_used=0`）；并发提交的第二任务排队取消 `attempts=0` 不执行；运行中取消在检查点转 `cancelled`（`result.cancelled=True`）；`/metrics` 准确计数 1 succeeded + 2 cancelled；SSE 重放恰好 1 个 `task_end` 干净收尾。

---

## 面试官按“企业四条标准”深挖时的标准回答

### 1. 完整 AI 工程能力：为什么用多角色 Agent，为什么不用传统流程/单 Agent？Tool 为什么这么设计？

- **哪里用 LLM、哪里不用 LLM 分得很清楚**：检索、下载缓存、PDF 解析、正则候选抽取、页内 quote 门禁、综述与对比表渲染全是确定性 Python；只有两处用 LLM——`extract_claims` 对规则没抽到的 `claim_type` 补盲（单篇最多 1 次），以及 `Reviewer` 判断“原句是否真支持结论语义与类别”（正则判断不了过强断言、跑题或类别误标）。
- **为什么拆四个角色边界而不是一个上下文全塞**：四种输入上下文完全不同（检索看标题/摘要，解析看页块坐标，合成看已校验 claim，Reviewer 只看 `claim+quote+type`），拆开让每个环节 token 预算可控、故障能按 `trace.jsonl` 的 `role` 字段精确定位；同时把 Reviewer 与 Reader 隔离，Reviewer 只能打标签和降级，不能自己改文本掩盖错误。
- **为什么工具不是模型自由 Function Calling**：证据流水线顺序固定（先下载解析抽取，再合成，再审查），不需要模型动态决定跳步；代码拓扑调用 + Pydantic 输入输出 schema + 结构化 `ToolError`（`http_error`/`paywall`/`parse_error`/`timeout`/`too_large`/`invalid_input` 等封闭枚举）保证可复盘性与可测试性。诚实边界：`planner` 只是状态初始化；`CitationExpander` 独立实现未接入默认图；**`local-rag-assistant` 里的轻量 Agent 才使用原生 Function Calling 自主选择工具，两个项目技术路线不同，正好说明我按场景选型**。
- **Prompt / Memory 怎么设计与管理**：Prompt 只在 Reviewer（判定 rubric：supported / overstated / topic-mismatch / insufficient_evidence 与类别约束）和抽取补盲使用；Memory 不做无限聊天历史拼接，而是**有界结构化 LangGraph state**（精读 ≤8 篇、过滤 ≤2 轮、Reviewer 输入只传必要字段，抽取 LLM 输入截断 12,000 字符，quote ≤300 字符）。服务层多次调用共享的是熔断器与显式开启的结果缓存，不跨任务混用用户 query 的会话上下文。

### 2. RAG 深度怎么讲？（paper-agent 与 local-rag-assistant 怎么分工，绝不混淆）

- **主动承认 paper-agent 不是向量 RAG**：没有 chunk、Embedding、向量库、BM25 或 Rerank，证据定位是“PDF 页解析 + 正则候选 + quote 子串校验”，`EvidenceStore` SQLite 只做审计写入留痕。
- **paper-agent 能展示的证据工程与外部数据新鲜度**：
  - 双栏版面按块坐标分列消除跨栏伪句（早期伪句实测 12 条被 Reviewer 当乱码过滤，修复后归零）；
  - **缓存不是一刀切永久有效**：早期 `URL→sha` 只有命中复用没有失效策略，现在升级为 **TTL（默认 7 天）+ `ETag`/`Last-Modified` 条件刷新**——新鲜命中 0 HTTP 0 DNS，过期发 `If-None-Match`/`If-Modified-Since`：304 复用本地 sha 并刷新 `fetched_at`，200 写新 sha 文件且**保留旧 sha 文件**、索引原子合并防并发丢键；旧格式索引向后兼容。
  - 检索快照口径：每题标 3 个相关项、k=5，所以 `Precision@5` 上限 0.6、`Recall@5` 为 1.0，不把 0.6 误读成“检索差”。
- **真正的向量 RAG 深度在姊妹项目 `local-rag-assistant`（讲最新真实数字，不要再用旧版小库口径）**：
  - **规模与混合检索**：59 篇文档（19 篇教程 + 40 篇原版论文）、**6,330 个 chunk**，本地 `bge-small-zh-v1.5`（fastembed ONNX，不依赖 PyTorch）+ 自实现 BM25 倒排（与朴素公式误差 `<1e-5` 有单测）+ RRF 融合 + 相似度阈值 + MMR；120 题冻结集（dev 71 / test 49，各含 10 道库外拒答题），新论文按文档级 20/20 隔离防泄漏。基础 hybrid 相比纯 dense 的 Hit@4 提升 **+18.03pp（dev）/ +12.82pp（test）**。
  - **为什么需要 Rerank 以及为什么不默认开**：可选 Cross-Encoder `bge-reranker-base`（ONNX CPU），固定放在「候选召回 → 精排全部候选 → MMR」位置。实测把冻结 test 库内 Hit@4 从 **0.795 提升到 0.974（+17.95pp）**，库内误拒率从 **23.08% 降到 2.56%** 且 OOD 拒答率保持 **100%**；代价是 CPU 精排 P50 延迟从约 **27ms 升到约 5.6s**，所以 `RERANK_ENABLED` **默认 false**，由用户按精度/延迟需求开启——这是典型的产品级 trade-off 回答。
  - **知识更新怎么实时生效（P1-3）**：按源文档原始字节 **SHA256 manifest** 做增量更新（无变更时 no-op 0 嵌入 0.256s；修改 1 篇增量 33.38s，其中真正嵌入新块仅 0.07s），并硬校验与独立全量重建结果**严格等价**（多重集合相等、有序序列相等、向量逐元素差 `0.0`）；嵌入/切块配置指纹变化自动拒绝增量回退全量；落盘走原子写 + 前后 SHA 校验。剩余 33s 瓶颈在跨文档全局去重等价所需的 `load→clean→split`（含 PDF 重提取），如实讲瓶颈比吹“毫秒级更新”更可信。
  - **ANN 与阈值标定**：在 **11,137 个真实块**上对比 NumPy 暴力与 FAISS `FlatIP` / `IVFFlat` 的 Recall@10–延迟曲线；拒答阈值只在 `dev` 上扫描标定（`tuning_allowed_split="dev"`），test 只做冻结评估防数据窥视。
  - **生成与裁判防泄漏**：编号引用映射回 `source + chunk_index + quote` 并校验越界；LLM-as-Judge 拆成两次独立调用（`relevance` 只看问题+回答、`faithfulness` 只看参考资料+回答逐条列 supported/unsupported claim 由代码算分），修掉了旧版把参考资料塞进相关性判定的答案泄漏；Agent 用原生 Tool Calling + AST 白名单安全计算（替代 `eval`），36 题端到端评测中 `deepseek-chat` 工具选择准确率 **36/36（1.000）**、`deepseek-flash` **35/36（0.972）**。

### 3. 工程化：模型超时、Tool 失败、Memory/上下文变长、Token 成本、日志监控、队列与取消怎么做？

- **模型超时与重试**：`OpenAI` SDK 客户端显式 `max_retries=0` 关掉不可控隐式重试，每次请求显式 `timeout=llm_timeout_s`（默认 120s）。自研 `call_chat_completion` 循环只对 **超时/连接异常、HTTP 408/409/429/5xx** 做最多 `llm_max_retries=2` 次额外重试（总尝试 ≤3 次），退避带随机抖动并尊重 `Retry-After`（封顶 60s）；单测注入假 `sleep`/`clock`，零真实等待。
- **为什么 402/401 不重试但要熔断？（直接对应真实踩坑）**：账户欠费（402）或密钥失效（401）在分钟级内重试几乎不可能自愈，当场重试 3 次只会放大延迟、制造重试风暴；但它们是**服务端/账号持续性不可用信号**，所以不重试、**计入熔断器连续失败计数**（默认连续 5 次 OPEN，冷却 60s 后 HALF_OPEN 放 1 个试探，试探失败立即重开并重计冷却）。反过来 400/403/404/422 是请求格式、策略或资源问题，**既不重试也不计入熔断**，避免一条坏 prompt 误伤全局其他任务。
- **402 事故完整复盘（比背八股有说服力得多）**：跑预注册消融时真实遭遇 DeepSeek HTTP 402。业务层 Reviewer 正确兜底 `mechanical-only pass` 并标 `semantic_checked=False` 主流程未崩；但选择性送审臂把 12 条非抽取样本送审后全部 402 降级成机械放行，落盘出现 `review_tokens=0` 且 `bad_kept=6`——若只看汇总数字会误以为“0 token 是策略省出来的”。修法是加 `llm_complete` 硬门禁：凡非策略主动跳过却 `semantic_checked=False` 的臂一律 `llm_complete=False`，不进 H1–H3 判定（假设输出 `null`），保留故障原始报告在 git commit `d006e6f` 供追溯；充值恢复后只补跑受影响 2 臂，6 臂全过后才出 H1–H3 正式结论。这也直接启发我在 P2 把 402 设计进熔断器（**线上用熔断快速失败止损，实验层用完整性门禁拒绝假结论，两条防线配合**）。
- **Tool 失败与队列可靠性**：
  - 单源检索失败记 `source_errors` 保留另一源；单篇 PDF 下载/解析失败记 `paper_errors` 不拖垮整批（综述注记明示）；ToolError 封闭枚举分类。
  - Q1 队列 `claim` 用 `BEGIN IMMEDIATE` 保证多 worker 线程原子领取；8 线程抢 40 任务测试验证零重复领取。
  - **Worker 猝死/假死怎么办**：心跳线程每 5s 更新 `heartbeat_at`（更新 SQL 强制 `worker_id` 匹配）；reaper 扫描超过 `task_stale_after_s=120s` 未心跳的 `running` 任务——`attempts < max_attempts(2)` 重排回 `queued`，否则判 `failed`（`error_type=worker_lost`），全程同事务写 `task_end` 事件保证 SSE 一定收到结束信号。旧 worker 若“复活”，因其 `worker_id` 已不匹配，心跳与 `complete` 均被 SQL `WHERE` 拒绝（fencing），不会污染新 worker 的任务。
- **为什么取消分“排队取消”和“运行合作式取消”？** Python 线程不能安全强杀（可能持锁或正在写文件时中断造成状态损坏）。排队任务没人持有，直接在单个事务里改 `cancelled` + 写 `task_end`，幂等且 `attempts=0`；运行中任务设置 `cancel_requested=1` 标志，LangGraph 在 `reader` 每篇前和 `reviewer` 每轮开头检查，触发后沿正常边进入 `finalize` 写出 8 个产物并记 `run_end(status="cancelled")`。诚实的延迟上界：如果 worker 正在等一次慢 PDF 下载，取消在下载超时/墙钟预算返回后的下一个检查点生效——所以我也给 PDF 加了 120s 整链墙钟上限，把最坏取消延迟框住。
- **上下文与 Token 成本**：分阶段统计 `extraction_tokens` 与 `review_tokens`（和恒等于 `tokens_used`，缓存命中贡献 0）；预算 `run_budget_tokens` 与 `run_budget_s` 在 Reader 下一篇前和 Reviewer 发请求前检查，超预算记录 `budget_truncated` 并拦截超额 LLM 调用；Reviewer `max_tokens=8000` 防止推理模型 reasoning token 吃满输出导致空 content（另一个项目里也实测过 `deepseek-flash` 推理把 `max_tokens=1600` 全部吃成 reasoning 导致 content 为空，换非推理模型后 60/60 题约 2 秒完成——可作为补充细节）。
- **日志、监控与 SSE 稳定性**：本地权威 `trace.jsonl`（`steps` 强制等于 `tool_call` 条数，评测断言）；`TraceLogger` 加 `listener` 回调把工具事件实时写进 `task_events` 表供 SSE 推送；Prometheus `/metrics` 提供 9 类指标，抓取前同步队列深度与熔断状态。LangSmith 仅在显式设环境变量时由 LangGraph 透传，没做显式封装就老实说没做封装。
- **两个靠压测/竞态复现抓出来的真实 Bug（面试非常加分）**：
  1. **SSE 偶发丢最后一个 `task_end` 提前断流**：全量测试偶发失败（连跑 20 次复现 5 次），事件表里明明 11 条全齐。根因是循环里先 `events_since(after_id)` 查到空、后 `queue.get()` 读到 `succeeded`——恰在两步之间 worker 提交了终态事务，程序误判“已终态且无新事件”直接 return。修法：**顺序反转成先 `get()` 读状态、再 `events_since()` 读事件**，利用事务提交顺序保证“若 T0 已读到终态，则之后 T1 的事件快照必能看到同事务写入的 `task_end`”，并写了精确在两步之间注入提交的确定性回归单测，连续多次全量测试无复现。
  2. **慢速滴流绕过 `httpx` read 超时**：ACL Anthology 一篇 702KB PDF 在用户家网络以约 7.2KB/s 下载了 **97.41s** 且最终成功——字节持续到达使“两块数据间隔超时”永不触发。若直接在服务里跑且不设上限，单篇慢源可拖垮整个 worker。修法：增加独立于 read 间隔的**整条下载链 `monotonic` 总墙钟预算**（默认 120s），超预算返回 `retryable=False` 的 `timeout`（防外层 3 次重试放大到 360s）且不写残缺缓存，单测用自定义 `SyncByteStream` 验证超预算恰好尝试 1 次、0 sleep。
  3. （测试基建教训，可讲可不讲）Windows 本地用子进程 `Popen(stdout=PIPE)` 跑 uvicorn 冒烟时，父进程一直没消费 stdout，uvicorn access log 写到第 ~36 行（约 4KB，Windows 匿名管道默认缓冲上限）把子进程事件循环写阻塞——表现为 TCP 能连上但 30s 无响应头；把 stdout 重定向到磁盘日志文件后全链路一次通过，且用进程内 watchdog 证实服务端本身从未阻塞。**这提醒我容器/后台子进程验证必须正确接管日志流**（Docker 下由 daemon 日志驱动接管，无此问题）。

### 4. 产品思维：为什么必须用 Agent？规则引擎能不能替代？提效与收益能覆盖成本吗？

- **为什么不是纯规则引擎，也不是全自动 LLM Agent**：下载、缓存、去重、quote 定位、BibTeX/CSV 渲染规则完全够，全部用确定性代码；但“原文说 3 个数据集 SOTA，结论吹成 20 个基准全面碾压”这类语义过强断言规则判断不了，必须上 LLM 语义 Reviewer。同时 Reviewer 只负责判、不直接改写正文，避免引入幻觉二次加工。
- **提了多少效率？诚实回答**：**没做人工对照计时实验，不编“节省 X% 人工时间”**。我能量化的是机器侧的**结论纯度提升与过滤成本**：把离线标签下的结论不支持率从 63.41%（15/41 支持）降到 7.14%（13/14 支持），Reviewer TPR 12/12、FPR 0/12；代价是每次全量审约 45.8k Reviewer tokens、约 204s 墙钟（DeepSeek 推理模型 token 单价按当期官方价可折算几角钱人民币量级，但不要用未查实时牌价硬报具体金额），以及误杀 2 条正例。瓶颈在**抽取召回只有 30.56%**——Reviewer 只能提纯已有候选，不能创造没抽到的结论。
- **收益能不能覆盖成本？用消融给出有条件结论**：预算充足、面向“宁缺毋滥”的精读引用场景用全量审（精确率 0.3659→0.9286）；想省成本不能简单用 `text != quote` 触发选择性送审——它虽然省了 83.2% 压力池 token，但把自然池所有规则抽取句都放行了，26 条正则类别误标原封不动留下。产品上的正确迭代方向是：**先提升抽取召回与弱命中置信度特征（比如正则弱关键词、句子位置、claim 类型冲突信号），再做有依据的选择性送审**，而不是盲目堆 Reviewer 轮数。
- **服务端化解决了什么真实痛点**：论文 PDF 下载与多轮审阅动辄几十秒到几分钟，同步 HTTP 长请求容易超时、浏览器一关任务状态就丢。改成 `POST` 立即 202 拿 `task_id` + SQLite 持久队列 + SSE 进度/重连 + 产物按需下载后，慢任务与连接生命周期解耦；无 Key 机械模式默认开启保证演示零成本、离线可复现，用户明确勾选 `no_llm=false` 才产生真实计费，页面明确提示。

### 5. “你简历里怎么有个指标从 1.0 变成了 0.93，是不是退步了？”（最强叙事）

> 不是系统退步，而是尺子从橡皮筋换成了真尺子。早期 `citation_precision=1.0` 是因为测试样本全部满足 `text == quote`——把原句原封不动抄作结论，Reviewer 当然判 100% 支持；同时步数是代码写死的 `steps=1/2`。我后来对照源码审计发现了这个问题，先提交固定的评测计划（公式、rubric、TPR/FPR 门槛写死在跑模型之前），再建立 41 条独立标签和 24 对 `text≠quote` 的释义测试，重新测得：规则候选本身在离线标签下只有 36.59% 符合类型与语义要求；加上 Reviewer 后，最终保留结论的真实支持率达到 92.86%，独立释义对 TPR=1.0、FPR=0.0。我也把误杀 2 条正例、45,850 tokens 与 204 秒成本的代价一起放进 README。这个发现—证伪—重建的过程，比保留一个 1.0 更能代表我做工程的方式。

### 6. 部署与容器相关追问（如实回答边界）

- **“Docker 是你本机跑通的吗？”** → 实话实说：我本地开发机没装 Docker Desktop，本地用干净虚拟环境**非 editable 安装 wheel**、在非仓库目录直接跑 `paper-agent serve` 做了全链路真实验收；`Dockerfile` / `docker-compose.yml` 的正确性、非 root 用户运行、健康检查与容器内端到端任务冒烟是在 **GitHub Actions `ubuntu-latest` runner** 的 `docker` workflow 里真实构建镜像并跑通的（同时 CI 用静态测试校验 Dockerfile 非 root `USER`、`HEALTHCHECK`、`.dockerignore` 排除 `.env`、Compose 默认无 Redis 等约束）。这样既不依赖本地装重型 Docker，又保证每次 PR 容器交付物都被 Linux 环境真实验证。
- **“为什么队列选纯 SQLite 不上 Redis / Celery？”** → 这是主动的范围取舍（Q1 方案）：项目当前定位是单机可一键跑起来的文献研读服务，目标用户拉下仓库不用额外起 Redis 容器就能 `paper-agent serve` 跑起来。单机多 worker 线程下 SQLite WAL + `BEGIN IMMEDIATE` 足以保证原子领取与持久化，崩进程后任务仍在库内可按租约恢复；Redis 引入跨网络序列化、额外运维组件和 AOF/RDB 持久化取舍，对单机轻中度负载是过度设计。但我不吹它能横向扩多机：如果将来要多副本共享队列，边界就在把 `TaskQueue` 接口换成 Postgres `SKIP LOCKED` 或 Redis/RQ，REST/SSE/Runner 上层契约不变。

---

## 面试红线（绝对不要说的几句话）

- ❌ 不要说“引用准确率 100%、幻觉率 0%、覆盖率 80%”——那是早期 `text==quote` 自证口径，已作废。
- ❌ 不要说“实验证明多 Agent 比单 Agent 结论多 28 vs 3、覆盖提升 9 倍”——旧基线丢弃了 40 条全文结论只用 3 条摘要句，因果不成立。
- ❌ 不要说“Reviewer 把打回的结论用 LLM 重写到合格”——代码从不改写文本，只做 `demote` 降级过滤 + 确定性重渲染。
- ❌ 不要说“labels 是多人盲标人工标注的金标准”——是 AI 辅助逐条对照原文审阅的小样本（3 篇论文、24 对释义）。
- ❌ 不要说 paper-agent “用了向量数据库 / LangSmith 深度定制 / 引用扩展已接入默认图 / Redis 队列 / Streamlit 页面”——paper-agent 演示页是 FastAPI 直出的纯 HTML/CSS/原生 JS（`static/index.html`），队列是纯 SQLite，Streamlit 是姊妹项目 `local-rag-assistant` 用的。
- ❌ 不要说“选择性送审全面优于全量审、任何场景都省 token 又零误杀”——实测 H1/H2/H3 通过的是预注册判据；选择性送审省 token 以跳过规则句为代价，漏掉了自然池 26 条类别误标。
- ❌ 不要说“本机用 Docker Desktop 构建验证过”“已部署公网长期运行”“多副本高并发高可用已验证”或“人工实测效率提升 X%”——本机未装 Docker，Docker 验证在 GitHub Actions Linux runner；无公网部署与多副本验证；未做人工效率对照实验。
- ❌ 不要说“运行中的任务点取消会立刻杀死当前线程/当前网络请求”——是合作式取消，当前步骤受自身超时与墙钟预算约束退出后在图检查点生效，并照常写出产物。
- ❌ 不要说姊妹项目 `local-rag-assistant` 还是“19 篇小库、未接 Reranker、无增量索引”——它已完成 P1 扩展（59 篇 / 6,330 chunks / 120 题、可选 Cross-Encoder Rerank、SHA256 增量索引、FAISS ANN 压测与去泄漏 Judge），讲 RAG 时按上面第 2 节的最新数字说。
