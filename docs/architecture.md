# 架构与交接契约

## 拆分原则与真实代码边界

按证据流水线划分关注点，不按角色扮演凑数。检索只要元数据，解析要整页原文，综述渲染只要证据条目，核对只要结论 + quote + 类别。混在一个 LLM 上下文里既浪费 token，又让错误来源难以定位。

但工程上必须区分**架构职责边界**与**模型自主行为**：

1. 默认 `survey` 图（`src/paper_agent/graph.py`）是**代码编排的多角色流水线**：节点由 Python 函数实现，调用确定性工具函数（`MultiSourceSearcher.search`、`download_pdf`、`parse_pdf`、`extract_claims`、`apply_gate`、`compare_papers`、`synthesize_review`），不是模型通过 Function Calling 自主决定调用哪些工具。
2. `planner` 节点只做状态初始化与 `run_start` 日志，不做 LLM 任务拆解或动态规划。
3. `ReaderRole` 与 `Reviewer` 在默认图中直接使用；`SearcherRole`（`agents/searcher.py`）与 `SynthesizerRole`（`agents/synthesizer.py`）作为独立角色封装接口存在，默认 `graph.py` 为直接调用 `MultiSourceSearcher` / `synthesize_review` + `compare_papers`，并未包一层这两个类。
4. `CitationExpander`（`tools/expand.py`）是独立工具函数（`tests/test_expand.py` 覆盖），**未接入默认 `survey` 图**。主链路检索就是 arXiv + OpenAlex 双源融合去重。

## 四个角色在默认图中的职责

| 角色/阶段 | 真实职责 | 输入上下文 | 输出/落盘 | 边界 |
|:---|:---|:---|:---|:---|
| `planner` 节点 | 初始化 state、写 `run_start` trace | query 与配置 | 初始 state | 不做 LLM 规划 |
| `searcher` 节点 | 调 `MultiSourceSearcher`（arXiv + OpenAlex）检索、去重、排序，或接受 `papers_override` | query 与论文元数据 | `papers.jsonl`、`source_errors` | 不读 PDF 全文；部分源失败记入 `source_errors` 与综述注记 |
| `reader` 节点 | 经 `ReaderRole` 执行下载（URL→sha 缓存）、列感知解析、规则+LLM 补盲抽取、门禁 | 单篇 PDF 文本与页码结构 | state 内 claims；SQLite 写入与 trace；累计 `rejected` | 不做跨论文综合；预算超限停止后续论文精读并标 `truncated` |
| `synthesizer` 节点 | 确定性 `synthesize_review` + `compare_papers`（仅活跃 `claims`） | state 中 `papers`、`claims`、`demoted` | `review.md`、`comparison.csv`、`papers.bib` | 不接 LLM 写作、不改写 claim 文本 |
| `reviewer` 节点 | 页内 quote 机械预检 + LLM 严格蕴含/类别/连贯性判断（≤6 条/批，默认 4 并发批调用） | `claim_id, claim_type, claim_text, quote, page, section` | verdict 列表、`review_tokens` 累加、SQLite verdict 写入 | 只判定不修改文本；超预算不再发 LLM 请求（`budget_truncated`） |
| `demote` 节点 | 把被 flag 的 claim 从活跃集移入 `demoted`，`filter_rounds += 1` | `last_verdicts` | 更新后的 `claims` / `demoted` | **过滤降级，不是文本改写**（`rewrite_rounds` 仅为兼容别名） |
| `finalize` 节点 | 达到过滤上限仍被 flag 的条目强制降级；统一用最终 `claims`/`demoted` 重渲染全部产物 | 最终 state | 全部输出文件（见下） | 保证 `review.md` 与活跃 `comparison.csv` 不陈旧 |

### SQLite 的位置（诚实说明）

`EvidenceStore`（`store.py`）把 `claims` 和 `verdicts` 写入 SQLite（`.cache/evidence.sqlite` 或指定 `db_path`），并把最终活跃结论写入 `evidence.jsonl`。**当前 `get_claims()` 在 `src` 主链路中没有调用方**：默认图下游的 synthesizer 与 reviewer 直接读取 LangGraph 内存 state，而不是查询 SQLite。因此本项目把 SQLite 定位为**持久化审计落盘**，不宣称“向量数据库检索复用”或“长期知识记忆”。

## 编排拓扑（代码编排主图）

```mermaid
flowchart TD
    Q[User Query] --> P[planner<br/>初始化 state + run_start 日志]
    P --> S[searcher<br/>MultiSourceSearcher arXiv + OpenAlex<br/>papers_override 可跳过检索]
    S --> R[reader: ReaderRole<br/>download_pdf URL缓存 / parse_pdf 列感知<br/>extract_claims 规则+LLM补盲 / apply_gate]
    R --> E[(EvidenceStore SQLite<br/>写入留痕；图内交接走 state)]
    R --> Y[synthesizer<br/>synthesize_review + compare_papers 仅活跃 claims]
    Y --> V[reviewer<br/>页内 quote 预检 + LLM 语义判定<br/>batch≤6, concurrency=4]
    V -->|有 flagged 且 filter_rounds < 2| D[demote<br/>移入 demoted + filter_rounds+1<br/>非文本改写]
    D --> Y
    V -->|无 flagged 或 filter_rounds 达上限| F[finalize<br/>仍 flagged 强制降级<br/>统一重渲染并落盘 JSONL]
    F --> O[8 个输出文件<br/>review / comparison / bib / evidence / papers<br/>review_report / trace / rejected]
    R -.->|预算超限停止后续精读| Y
    V -.->|预算超限不再发 LLM| F
```

## 交接契约

### Claim（证据条目）

```json
{
  "claim_id": "c-0ae918be4d",
  "paper_id": "arxiv:2502.01113",
  "claim_type": "contribution | method | dataset | metric | limitation",
  "text": "结论正文（规则抽取时 text == quote）",
  "evidence": {
    "url": "https://arxiv.org/abs/...",
    "page": 3,
    "section": "2 Method",
    "quote": "原文短引用（≤300 字符）"
  },
  "confidence": "high | medium | low",
  "extracted_by": "reader-rules@v0.2.0"
}
```

- `claim_id` = `"c-" + sha1(f"{paper_id}|{normalize_text(quote)}")[:10]`，只与 `paper_id + quote` 绑定，不因 `claim_type` 或 `text` 变化而改变。
- 门禁检查：quote 长度 ≥20 且 ≤300（非规则候选超 300 直接拒、规则候选截断到 300 内词边界）、quote 是所标页规范化文本子串、`claim_type` 合法、同篇内近重复合并（相似度 ≥0.9）。

### Verdict（Reviewer 判定）

```json
{
  "claim_id": "c-0ae918be4d",
  "verdict": "supported | unsupported | insufficient_evidence",
  "reason": "判定理由",
  "action": "pass | revise | drop",
  "reviewer": "reviewer-llm:deepseek-v4-pro@v1.0.1",
  "semantic_checked": true,
  "round": 0
}
```

`semantic_checked=True` **只**在 LLM 成功返回该 `claim_id` 且 `verdict`/`action` 均为合法枚举值时成立。LLM 异常/空回复/非法 JSON 回退为机械放行时 `semantic_checked=False`；JSON 缺少某 claim_id 或 verdict/action 非法时也置 `semantic_checked=False`；模型若对非 `supported` verdict 给出 `action="pass"`，代码强制改为 `revise`（非支持结论绝不放行）。

## 产物文件（survey 输出 8 个）

| 文件 | 口径 |
|:---|:---|
| `review.md` | 六节综述：活跃结论在前，被降级 claim 以「证据不足（Reviewer 打回降级）」列入局限节 |
| `comparison.csv` | **仅活跃 `claims`** 的对比长表（避免被降级 metric 参与数据集上下文计数，把不具可比性的指标“配”成 `comparable`） |
| `papers.bib` | 论文级 BibTeX（对应 `papers`，与单条 claim 是否降级无关） |
| `evidence.jsonl` | 最终活跃 claim |
| `papers.jsonl` | 论文元数据 |
| `review_report.jsonl` | 所有轮次累计的全部 verdict（含降级理由与 `semantic_checked`） |
| `trace.jsonl` | 工具调用 trace（`event="tool_call"` 条数即 `res.steps`）与 `llm_usage` / `budget_truncated` 事件 |
| `rejected.jsonl` | Reader 门禁阶段拒绝的候选与原因（与单篇 `read` 命令行为一致） |

## 预算与上限（全部落在 `config.py`）

| 规则 | 配置字段 | 默认值 | 真实生效方式 |
|:---|:---|:---|:---|
| 单次运行候选论文上限 | `max_candidates` | 20 | `searcher_node` 截断 |
| 进入 Reader 的精读上限 | `max_deep_read` | 8 | `reader_node` 循环上限 |
| 引用扩展深度上限 | `citation_expand_depth` | 2 | 仅 `CitationExpander` 独立工具使用，默认 survey 图未调用 |
| Reviewer 后过滤轮数上限（旧名） | `max_reviewer_rewrites` | 2 | 兼容字段名；控制 `filter_rounds` 上限，非文本改写 |
| M1 基础检索默认返回篇数 | `search_top_k` | 5 | 默认 `search` / `survey` 检索条数 |
| 单篇补盲调用上限（旧名） | `llm_max_calls_per_paper` | 2 | 兼容字段；当前 `extract_claims` 对缺失类别合计只发 1 次补盲调用 |
| Reviewer 批大小 | `reviewer_batch_size` | 6 | 每个 LLM 请求最多 6 条 claim |
| Reviewer 批并发数 | `reviewer_concurrency` | 4 | 线程池并发请求，按批顺序确定性归并 verdicts |
| 请求基础间隔 | `request_interval_s` | 3.0 | PDF / arXiv 下载间隔控制 |
| 单次运行时间预算（秒） | `run_budget_s` | 900 | reader 每篇前检查；reviewer 调用前也检查 |
| 单次运行 token 预算 | `run_budget_tokens` | 200000 | 基于累计 `tokens_used`（抽取 + Reviewer）检查；synthesizer 无 LLM |
| 单次 LLM HTTP 超时（秒） | `llm_timeout_s` | 120.0 | `call_chat_completion` 每次显式传给 `OpenAI` 客户端（SDK `max_retries=0`） |
| PDF 整条下载链总墙钟预算（秒） | `pdf_download_total_timeout_s` | 120.0 | 重定向前记 `monotonic` 起点，流式循环中超预算返回 `timeout`（`retryable=False`），防慢速滴流绕过 read 间隔超时 |
| PDF 最大重定向跳数 | `max_redirects` | 5 | 逐跳手动跟随并复查白名单/DNS 公网 IP，超限返回 `http_error` |
| PDF 缓存新鲜期 TTL（秒） | `pdf_cache_ttl_s` | 604800.0 | 过期后发 `If-None-Match` / `If-Modified-Since` 条件请求；显式 `ttl_s<=0` 强制刷新 |

- 环境变量 `PAPER_AGENT_<字段大写>` 可覆盖 `Limits` 数值上限，非数值或 ≤0 直接抛 `ValueError`。
- 允许为 `0` 或布尔值的服务/LLM 参数放在独立的 `ServiceOptions`（`load_service_options`）：`llm_max_retries=2`（额外重试次数，总尝试 ≤ `1 + llm_max_retries`）、`llm_cache_enabled=False`（**仅 `TaskRunner` 读取**，CLI/评测/消融永不自动开启）、`llm_cache_ttl_s=604800.0`、`service_workers=2`、`task_poll_interval_s=0.2`、`task_heartbeat_interval_s=5.0`、`task_stale_after_s=120.0`、`task_max_attempts=2`、`sse_keepalive_s=15.0`、`sse_poll_interval_s=0.1`。`TaskRunner` 启动时强校验 `task_stale_after_s > 2 * task_heartbeat_interval_s`，防正常 worker 被误判租约过期。

## 服务层拓扑与持久化分工（`paper-agent serve`）

CLI 的 `survey` 与服务的 `serve` 调用**同一个 `graph.run_survey`**，图内角色与产物契约完全不变；服务层只是在外面包了一层异步任务生命周期管理：

```mermaid
flowchart TD
    HTTP[FastAPI 路由 api.py] -->|POST /api/v1/surveys| Q[(TaskQueue<br/>.cache/tasks.sqlite)]
    HTTP -->|GET 状态 / SSE events_since / cancel| Q
    Q -->|worker 循环 claim BEGIN IMMEDIATE| TR[TaskRunner<br/>service_workers 个守护线程]
    TR -->|启动/停止+每 5s| HB[心跳线程<br/>queue.heartbeat]
    TR -->|运行 run_survey| G[LangGraph 四角色流水线]
    TR -->|TraceLogger listener 回调| Q
    G --> EV[(EvidenceStore<br/>.cache/evidence.sqlite)]
    G --> PDF[(".cache/pdfs/<br/>url_index.json + &lt;sha&gt;.pdf")]
    G --> LC[(".cache/llm_cache.sqlite<br/>仅开启时存在/写入")]
    G --> OUT[("outputs/paper-agent/&lt;task_id&gt;/<br/>8 个产物文件")]
    TR -->|complete 校验 worker_id| Q
```

### 四类持久化存储的职责隔离（不要混为一谈）

| 存储 | 默认路径 | 读写方与频率 | 为什么独立 |
|:---|:---|:---|:---|
| **任务队列库 `TaskQueue`**（`service/queue.py`） | `.cache/tasks.sqlite`（表 `tasks`、`task_events`） | HTTP 提交/轮询/取消、worker 领取/心跳/阶段/事件写入、`reap_stale` 租约回收；高频短事务，全部 WAL + `busy_timeout` | 承载任务状态机与 SSE 事件流，需要被外部 HTTP 路由**实时查询** |
| **证据审计库 `EvidenceStore`**（`store.py`） | `.cache/evidence.sqlite` | 图内 Reader 与 Reviewer 写入 `claims` / `verdicts`；图内下游不读它 | 审计留痕与任务调度解耦，避免高频心跳/租约写与证据批量插入争抢同一文件写锁；与队列库各自设 `WAL` 与 `timeout=15.0` |
| **PDF 文件与索引缓存**（`tools/download.py`） | `.cache/pdfs/` | 下载与 Reader 复用；URL→元数据（`sha256, fetched_at, etag, last_modified`）JSON 索引原子合并写 | 跨任务、跨进程重启共享大文件，按内容 sha 寻址；旧 sha 不自动删除防并发误引用 |
| **LLM 结果缓存**（`LLMResultCache`） | `.cache/llm_cache.sqlite`（表 `llm_cache`） | 仅当 `llm_cache_enabled=True` 时由 `TaskRunner` 注入 Reviewer 与抽取补盲；带 `expires_at` TTL | 只缓存非空响应；实验路径（CLI/评测/消融）不接入，保证基线测量不被缓存掩盖 |

### 服务层与图层的交接边界

1. **合作式取消**：`TaskRunner` 把 `cancel_check=lambda: queue.is_cancel_requested(task_id) or self._stop_event.is_set()` 传入 `run_survey`。`reader_node` 在每篇论文开始前、`reviewer_node` 在每轮开始前调用该回调；一旦为真，置 `state["cancelled"]=True` 并走正常条件边直接进入 `finalize`，写出 8 个产物并记录 `run_end(status="cancelled")`，`SurveyResult.cancelled=True`。`TaskRunner` 看到 `res.cancelled` 后调用 `queue.complete(..., status="cancelled", ...)`；若该任务因超时重排已被新 `worker_id` 接管，旧 worker 的 `complete` 会被 SQL `WHERE worker_id=?` 拒绝（fencing），只记 warning 日志不抛错中断服务。
2. **实时进度桥接**：`run_survey` 每次写 `trace.jsonl` 时调用 `TraceLogger` 的 `listener(event_dict)`；`TaskRunner` 的 listener 把工具调用/阶段事件精简后写入 `task_events`（同时用 `queue.set_stage` 更新粗粒度阶段名）。SSE 流不依赖内存队列广播，而是直接按自增 `id` 从 SQLite `task_events` 读取，因此浏览器断线后用 `Last-Event-ID` 重连或事后重放都能拿到完整历史（包括进程重启前的事件）。
3. **共享熔断器作用域**：未显式传入 `circuit_breaker` 时，`TaskRunner` 为整个 runner 创建一个共享 `CircuitBreaker`（同一服务实例内所有 worker 线程与 Reader/Reviewer 共享）——一个下游账号欠费或连续超时事件触发熔断后，同实例其他并发任务也能立即停止打向故障 LLM 的请求。独立 CLI 单次 `run_survey` 未传 breaker 时为该次运行自建一个，由本次 Reader 与 Reviewer 共享。
