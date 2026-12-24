# Paper Agent

**Evidence-grounded multi-agent literature review —— 带证据溯源、可审计、具备生产韧性的文献研读 Agent 系统。**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/service-FastAPI%20%2B%20SSE-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![uv](https://img.shields.io/badge/packaging-uv-DE5FE9.svg)](https://docs.astral.sh/uv/)
[![Docker CI](https://img.shields.io/badge/docker%20CI-GitHub%20Actions%20ubuntu-2496ED.svg?logo=docker&logoColor=white)](https://github.com/MJNBA/paper-agent/actions/workflows/docker.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2EA44F.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.1.0-0A7E8C.svg)](https://github.com/MJNBA/paper-agent)

Paper Agent 面向需要快速摸清研究方向的研究生与算法工程师。给定研究主题、arXiv id 或公开 PDF URL，它从 arXiv 与 OpenAlex 检索论文，下载并解析 PDF，抽取结构化候选，经独立 Reviewer 做语义核验与降级过滤，最终输出**带页码/章节/原文短引用的综述**、**公平性约束的方法对比表**、**BibTeX** 与**完整可复盘证据链**。

除命令行外，系统提供服务端形态：`paper-agent serve` 启动 FastAPI 应用，内置纯 SQLite 持久任务队列（原子领取、租约心跳、超时重排、合作式取消）、SSE 实时进度推送、Prometheus 指标、熔断与有限重试、下载安全与缓存 TTL，并在同一端口 `/` 直接提供一个零外部依赖的 HTML 演示台。

系统的设计准则：**没有可定位证据的结论不能冒充事实，Reviewer 判不合格的证据不进入活跃结论，工具或模型故障降级时必须显式打标而不是冒充已核验。**

---

## ✨ 核心特性

### 证据研读流水线（LangGraph 代码编排）

- **多源检索与部分降级**：`survey` 使用 arXiv + OpenAlex 双源检索，按 arXiv id / DOI / 标题+年份去重排序；部分数据源超时/失败时保留其余来源结果，并将 `source_errors` 写入 trace 与综述注记。
- **列感知 PDF 解析**：基于 PyMuPDF 的版面块分析，双栏页按「全宽块 → 左栏 → 右栏」读取，避免跨栏 y 排序拼出伪句；单栏页回退常规排序。
- **规则先行 + LLM 补盲抽取**：规则抽取满足 `text = quote`（结论绝不超出原文），只让 LLM 补缺失的 `claim_type`（单篇最多 1 次补盲调用）；无 Key 或指定 `--no-llm` 时纯规则运行。
- **统一机械门禁**：校验 quote 长度（20–300 字符）、所标页子串匹配、类型合法性与近重复合并；被拒候选落盘 `rejected.jsonl`。
- **四角色编排与降级循环**：`planner → searcher → reader → synthesizer → reviewer`，Reviewer 核对证据蕴含、类别匹配与连贯性，不合格项经 `demote` 降级到综述「证据不足」章节（只做降级过滤与确定性重渲染，**不让 LLM 改写句子**）。
- **批内并发与精确成本留痕**：Reviewer 默认每批 ≤6 条、4 路并发请求（`reviewer_concurrency` 可配），按原批顺序确定性归并 verdict 与 token；`extraction_tokens + review_tokens = tokens_used` 严格成立，`steps` 严格等于 `trace.jsonl` 的 `tool_call` 记录数。
- **预算护栏**：候选数（20）、精读篇数（8）、过滤轮数上限（2）、token 预算与墙钟预算全部配置化，超预算在 Reader 下一篇前或 Reviewer 发 LLM 请求前拦截。

### 服务端与工程韧性（`paper-agent serve`）

- **纯 SQLite 持久任务队列（Q1）**：WAL 模式 + `BEGIN IMMEDIATE` 原子领取；支持排队任务幂等取消、运行中合作式取消、worker 租约心跳、进程崩溃后的陈旧任务重排与 `worker_lost` 判失败，以及基于 `worker_id` 的 fencing（僵尸 worker 迟到写入被拒绝）。零 Redis / RabbitMQ 外部依赖。
- **SSE 实时事件流与断线续传**：`task_queued`、`task_started`、工具调用 `trace` 阶段事件、`task_end` 统一按自增 `id` 持久化在 SQLite；SSE 流先读状态再读事件（消除双查询 TOCTOU 漏掉 `task_end` 的竞态），支持 `Last-Event-ID` 请求头与 `?since=` 断点重放、空闲 `: keepalive` 心跳。
- **开箱即用的 HTML 演示台（非 Streamlit）**：`GET /` 直出单文件 HTML + CSS + 原生 JS（通过 `importlib.resources` 读取，非 editable wheel 安装同样可用），零外部 CDN、零 Node 构建链；与服务同进程同端口。
- **LLM 显式超时、有限重试与三态熔断**：每次调用显式传 `timeout` 且关闭 SDK 隐式重试（`OpenAI(max_retries=0)`），由自研受控循环处理指数退避 + 抖动与 `Retry-After`（封顶 60s）；线程安全熔断器（CLOSED / OPEN / HALF_OPEN）支持半开单试探、冷却重计；同一 `TaskRunner` 的 Reader 与 Reviewer 共享熔断器，账户欠费（HTTP 402）等持续性故障不再引发逐批重试风暴。
- **可选的版本化 LLM 结果缓存**：SQLite WAL 存储，键为 `{v, namespace, model, messages, temperature, max_tokens, response_format}` 规范化 JSON 的 SHA256，带 TTL，仅缓存非空内容；**默认关闭**，仅服务层显式开启（CLI、离线评测与消融实验永不自动开启，防止缓存污染实验测量），缓存命中贡献 0 真实 token。
- **PDF 下载全链路安全与缓存新鲜度**：手动逐跳跟随重定向（`max_redirects=5`），每一跳都复查 host 白名单、http/https scheme、标准端口与 DNS 解析 IP（拒绝环回/私网/链路本地 `169.254.169.254` 等内网地址，防 SSRF 与 DNS rebinding）；`Content-Length` 预检 + 流式字节上限（50MB）+ **整条重定向链 120s 总墙钟预算**（防慢速滴流绕过 read 间隔超时）；缓存支持 7 天 TTL 与 `ETag` / `Last-Modified` 条件请求（304 复用本地文件），索引原子合并写不丢键。
- **域名级速率限制**：`HostRateLimiter` 保证同一目标主机最小请求间隔（arXiv 3s 礼貌间隔、OpenAlex polite pool），跨任务、跨实例共享同一实例时限速生效。
- **Prometheus 指标**：独立 `CollectorRegistry`（重复创建 app 不冲突），暴露队列深度、任务终态与耗时分布、真实 LLM token、熔断器状态与迁移次数、PDF/LLM 缓存命中与条件刷新次数、结构化工具错误分类计数。

### 独立存在、未接入默认 `survey` 图的组件（诚实声明）

- `tools/expand.py` 的 `CitationExpander`（引用扩展，深度上限 2）：有独立实现和单测（`tests/test_expand.py`），**默认 `survey` 图不调用它**。
- `agents/searcher.py` 的 `SearcherRole` 与 `agents/synthesizer.py` 的 `SynthesizerRole`：作为角色封装接口存在；默认 `graph.py` 直接调用 `MultiSourceSearcher` 与 `synthesize_review`/`compare_papers`。
- `EvidenceStore`（SQLite）：负责 claim 与 verdict 的**持久化审计写入**；图内节点通过 LangGraph 内存 `state` 交接，不查询 SQLite 反向检索。它不是向量知识库。

---

## 🏗️ 架构

### 系统全景（服务端模式）

```mermaid
flowchart LR
    Browser[浏览器 / Web 演示台 / curl] -->|POST /api/v1/surveys| API[FastAPI<br/>paper-agent serve]
    Browser -->|EventSource SSE| API
    Browser -->|GET 轮询 / 下载产物 / metrics| API

    API -->|enqueue / request_cancel / events_since| Q[(SQLite Q1 队列<br/>tasks + task_events WAL)]
    Q -->|claim BEGIN IMMEDIATE<br/>heartbeat / complete| Runner[TaskRunner<br/>N 个 worker 线程]
    Runner -->|协作取消 cancel_check<br/>实时 trace_listener| Graph[LangGraph 证据流水线]
    Graph --> Tools[检索 / PDF 下载缓存 / 解析 / 抽取 / 门禁]
    Tools -->|call_chat_completion| LLMRuntime[LLM Runtime<br/>超时 + 重试 + 熔断器 + 可选缓存]
    LLMRuntime --> LLM[(OpenAI 兼容 LLM<br/>DeepSeek 等)]
    Runner --> Out[("outputs/paper-agent/&lt;task_id&gt;/<br/>8 个产物文件 + EvidenceStore")]
    API -.抓取.-> Metrics["/metrics Prometheus<br/>queue_depth / circuit_state / tokens ..."]
```

### 四角色证据流水线

```mermaid
flowchart TD
    Q[User Query] --> P[planner<br/>初始化 state + run_start 日志]
    P --> S[searcher<br/>MultiSourceSearcher arXiv + OpenAlex<br/>去重排序 / source_errors 留痕]
    S --> R[reader: ReaderRole<br/>安全下载+TTL/ETag缓存 / parse_pdf 列感知<br/>extract_claims 规则+LLM补盲 / apply_gate]
    R --> DB[(EvidenceStore SQLite<br/>写入留痕)]
    R --> Y[synthesizer<br/>synthesize_review + compare_papers<br/>只用活跃 claims 出对比表]
    Y --> V[reviewer<br/>页内 quote 预检 + LLM 语义判定<br/>batch≤6, 并发=4, 共享熔断器]
    V -->|有 flagged 且 filter_rounds < 2| D[demote<br/>移入 demoted + filter_rounds+1<br/>过滤降级，非文本改写]
    D --> Y
    V -->|无 flagged 或达过滤上限| F[finalize<br/>仍 flagged 强制降级<br/>统一重渲染并落盘 8 个文件]
    F --> O[review.md / comparison.csv / papers.bib<br/>evidence / papers / review_report / rejected / trace]
    R -.->|预算超限或收到合作式取消| Y
    V -.->|预算超限或收到合作式取消不发超额 LLM 请求| F
```

| 阶段 | 职责 | 输入上下文 | 输出 | 明确不做的事 |
|:---|:---|:---|:---|:---|
| `planner` | 初始化 state、写运行元信息 | query、配置 | 初始 state | 不做 LLM 动态规划 |
| `searcher` | 多源检索去重（或采用 `papers_override`） | query、论文元数据 | `papers.jsonl`、`source_errors` | 不读 PDF 全文、不默认引用扩展 |
| `reader`（`ReaderRole`） | 下载缓存、解析、抽取、门禁 | 单篇 PDF 页文本 | state claims、`rejected` 列表 | 不做跨论文结论 |
| `synthesizer` | 确定性合成综述与活跃对比表 | `papers`、活跃 `claims`、`demoted` | `review.md`、`comparison.csv`、`papers.bib` | 不接 LLM 写作、不引入证据外事实 |
| `reviewer`（`Reviewer`） | 机械可定位预检 + 严格语义审查 | `claim_type, claim, quote, page, section` | verdicts（`semantic_checked` 标记） | 不改写文本、失败不冒充已核验 |

> **为什么工具不是模型 Function Calling**：图中的工具是 Python 节点函数按确定性拓扑调用，只有 `extract_claims`（LLM 补盲）和 `Reviewer.review`（语义判定）调用 LLM。这是有意的产品取舍——证据流水线顺序固定、可审计，避免让模型自由决定跳步或编造工具参数。服务端层有界并发由队列 worker 数与 Reviewer 批并发分别控制。

---

## 🚀 快速开始

### 安装

Python ≥ 3.10，推荐 [uv](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/MJNBA/paper-agent.git
cd paper-agent
uv sync                        # 创建 .venv 并按 uv.lock 安装
uv run paper-agent --version   # paper-agent 1.1.0
uv run pytest                  # 196 项单元/契约/安全/服务测试（纯离线可跑）
```

也可以用 pip（wheel 已打包 `static/index.html` 演示页）：

```bash
pip install .
paper-agent --version
```

### 启动 Web 服务与 HTML 演示台（推荐体验方式）

```bash
# 无 API Key 也可立即体验：服务启动后在页面默认勾选 no_llm（机械模式）提交任务
paper-agent serve --host 127.0.0.1 --port 8000
```

浏览器打开：

- **`http://127.0.0.1:8000/`**：Web 演示台——提交任务（默认 `no_llm=true` 免 Key 机械模式；取消勾选会调用真实 LLM 并产生 Token 计费，页面有明确提示）、实时 SSE 日志流、状态/阶段进度与取消按钮、结果统计卡片、Markdown 综述预览（先整体 HTML 转义防 XSS）、`evidence.jsonl` 证据卡片（原文短引用 + 页码 + 章节）与 8 个产物下载链接、最近任务列表（点击查看历史详情）。
- `http://127.0.0.1:8000/docs`：FastAPI 自动生成的 Swagger 交互文档。
- `http://127.0.0.1:8000/metrics`：Prometheus 文本格式指标。

### 命令行最小示例

```bash
# 1. 主题检索（arXiv，top-5，带链接，无需 Key）
paper-agent search "graph retrieval augmented generation"

# 2. 单篇精读（下载 → 列感知解析 → 规则+LLM补盲 → 门禁 → SQLite + JSONL）
paper-agent read 2502.01113 --no-llm

# 3. 四角色协作综述（arXiv + OpenAlex；--no-llm 强制机械 Reviewer）
paper-agent survey "graph retrieval augmented generation" --top-k 3
paper-agent survey "graph rag" --no-llm

# 4. 离线机械评测套件（25 条非自证用例，无需 Key）
paper-agent info
uv run python evals/run_eval.py --no-llm \
  --report-out /tmp/report.json --summary-out /tmp/summary.md
```

### 配置（可选）

密钥只放本地 `.env`（已 gitignore）或容器环境变量；日志和 `LLMConfig.__repr__` 均不回显 Key。完整环境变量样例见 [`.env.example`](.env.example)。

```dotenv
# DeepSeek（默认 LLM_PROVIDER=deepseek）
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-...
PAPER_AGENT_MODEL=deepseek-v4-pro   # 默认值；deepseek-flash 可选

# 或任意 OpenAI 兼容接口 / 强制关闭 LLM
# LLM_PROVIDER=openai
# OPENAI_API_KEY=...
# OPENAI_BASE_URL=https://api.openai.com/v1
# LLM_PROVIDER=none   # 强制纯机械模式（离线 CI、安全演示）

# 服务与韧性（均有安全默认值，可选覆盖）
PAPER_AGENT_SERVICE_WORKERS=2              # TaskRunner 并发执行 worker 线程数
PAPER_AGENT_LLM_TIMEOUT_S=120.0            # 单次 LLM HTTP 调用显式超时
PAPER_AGENT_LLM_MAX_RETRIES=2              # 最多额外重试 2 次（总尝试上限 3 次）
PAPER_AGENT_LLM_CIRCUIT_FAILURE_THRESHOLD=5  # 连续 5 次计入熔断的失败触发 OPEN
PAPER_AGENT_LLM_CIRCUIT_COOLDOWN_S=60.0    # OPEN 冷却 60s 后进入 HALF_OPEN 放 1 个试探
PAPER_AGENT_LLM_CACHE_ENABLED=false        # 仅服务层读取；true 才开启 LLM 结果缓存
PAPER_AGENT_PDF_DOWNLOAD_TOTAL_TIMEOUT_S=120.0  # 单次 PDF 整条重定向链总墙钟预算
```

### Docker Compose 一键启动

镜像为多阶段构建（`python:3.12-slim` + 锁定 `uv.lock` `--no-dev --no-editable` 安装），运行阶段以非 root 用户（`uid=10001`）执行并内置 `HEALTHCHECK`，不依赖宿主机 Python 环境：

```bash
# 仅启动 API + Web 演示台（无 Key 时用默认 no_llm 机械模式即可跑）
docker compose up --build -d
curl http://127.0.0.1:8000/healthz
# 浏览器访问 http://localhost:8000

# 同时拉起 Prometheus（monitoring profile，镜像 prom/prometheus:v3.13.6）
docker compose --profile monitoring up -d
# Prometheus UI: http://localhost:9090 （已配置抓取 api:8000/metrics）

docker compose down   # 停止（命名卷 paper-cache / paper-outputs 保留缓存与产物）
```

Compose 默认挂载两个命名卷到 `/app/.cache`（任务队列、证据库、PDF 缓存、可选 LLM 缓存）和 `/app/outputs`（综述产物），容器重启后任务历史与缓存仍在。Compose 默认将 `PAPER_AGENT_LLM_CACHE_ENABLED` 设为 `true`（服务层结果缓存）；裸跑 `paper-agent serve` 默认关闭，需显式设环境变量开启。

> **镜像与容器验证边界**：`Dockerfile`、`docker-compose.yml` 与容器内端到端冒烟由 `.github/workflows/docker.yml` 在 **GitHub Actions `ubuntu-latest` Linux runner** 上真实构建、校验非 root 用户并跑通机械模式任务后下载产物（本机未安装 Docker Desktop 的环境直接用 `paper-agent serve` 即可，完全不需要容器）。代码不宣称已在公网服务器长期部署或多副本高可用运行。

---

## 🧭 HTTP API 与 Q1 任务队列语义

| 方法 & 路径 | 说明 | 关键行为 |
|:---|:---|:---|
| `GET /` | HTML 演示台 | 单文件纯 HTML/CSS/原生 JS，非 Streamlit |
| `GET /healthz` | 进程存活探针 | 返回 `{"status":"ok","version":...}` |
| `GET /readyz` | 就绪探针 | 校验队列可读且 `TaskRunner` 在运行，异常返回 503 |
| `POST /api/v1/surveys` | 提交调研任务 | Body `{query, top_k=3, no_llm=false}`；202 返回任务对象；`query` 去空白后非空且 ≤500 字、`top_k∈[1,20]`，非法请求一律 422 且**不落库** |
| `GET /api/v1/surveys?limit=20` | 最近任务列表 | 按创建时间倒序（limit 1–200），不含宿主机内部绝对路径 |
| `GET /api/v1/surveys/{task_id}` | 查询单任务状态 | 含 `status, stage, attempts, cancel_requested, error_type, result, artifact_urls`；不存在返回 404 |
| `POST /api/v1/surveys/{task_id}/cancel` | 取消任务 | 排队任务立即转 `cancelled`（幂等，绝不执行）；运行中置 `cancel_requested=true` 等待检查点 |
| `GET /api/v1/surveys/{task_id}/events` | SSE 事件流 | 响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`；支持 `Last-Event-ID` 头或 `?since=` 参数（`?since=` 优先）；`task_end` 与终态同事务写入，客户端收完即断 |
| `GET /api/v1/surveys/{task_id}/artifacts/{filename}` | 下载产物 | 仅 8 个白名单文件名 + `resolve()` 父目录严格等于该任务输出目录；非白名单 400、越界路径拒绝、文件未生成 404 |
| `GET /metrics` | Prometheus 指标 | 抓取前同步队列深度与熔断器状态 Gauge |

### 任务状态机与 Q1 队列不变量

```text
POST 提交 ──► queued ──claim (BEGIN IMMEDIATE, attempts+1, worker_id)──► running
                │                                                        │
                │ POST /cancel（同事务写 cancelled + task_end）           ├─ 心跳线程每 5s 刷新 heartbeat_at
                ▼                                                        │  （仅 worker_id 匹配才生效）
            cancelled                                                     ├─ 正常完成 ─► complete(succeeded / failed)
                                                                          │              （仅 running 且 worker_id 匹配）
                                                                          │              同事务写终态 + task_end
                                                                          ├─ 收到合作式取消检查点 ─► complete(cancelled, 仍落盘 8 产物)
                                                                          └─ 租约超时（>120s 无心跳）reap_stale：
                                                                              attempts < max_attempts(2) → 重新入队 queued
                                                                              attempts ≥ max_attempts(2) → failed(error_type=worker_lost)
```

- **原子领取与恰好一次执行（活跃租约内）**：`claim` 使用 `BEGIN IMMEDIATE` 事务把 `SELECT ... WHERE status='queued'` 与 `UPDATE ... SET status='running'` 包在同一个写事务里。单测用 8 线程并发争抢 40 个任务，验证每个任务仅被领取一次、无重复执行。
- **租约 fencing 防脑裂**：`heartbeat` 与 `complete` 的 SQL `WHERE` 条件强制 `status='running' AND worker_id=?`。若原 worker 卡死超时导致任务被重排并交付新 worker，原「僵尸 worker」恢复后其心跳与完成写入都不会覆盖新租约。
- **合作式取消而非强杀线程**：Python 无法安全强杀正在执行 C 扩展或网络读写的线程。`TaskRunner` 通过 `cancel_check` 回调在 `reader` 每篇开始前、`reviewer` 每轮开始前检查取消标记；触发后 LangGraph 条件边直接进入 `finalize`，照常写出全部 8 个产物并在 `trace.jsonl` 记 `status="cancelled"` 的 `run_end`，API 任务终态为 `cancelled`（`result.cancelled=true`）。正在进行的单次 PDF 下载或 LLM 调用受各自超时与总墙钟预算约束后自然退出。

命令行调用示例（SSE 断线重连演示）：

```bash
# 提交任务（机械模式，零 LLM 费用）
curl -X POST http://127.0.0.1:8000/api/v1/surveys \
  -H "Content-Type: application/json" \
  -d '{"query":"graph retrieval augmented generation","top_k":2,"no_llm":true}'

# 实时订阅（curl -N 关闭缓冲），中断后带上次收到的最后一个 id 重连续传：
curl -N "http://127.0.0.1:8000/api/v1/surveys/<task_id>/events"
curl -N -H "Last-Event-ID: 12" "http://127.0.0.1:8000/api/v1/surveys/<task_id>/events"

# 取消任务
curl -X POST http://127.0.0.1:8000/api/v1/surveys/<task_id>/cancel
```

---

## 🛡️ 韧性、安全与成本控制策略

### LLM 超时、重试与三态熔断（`llm_runtime.py`）

所有 LLM 调用统一经 `call_chat_completion`（`OpenAI` SDK 客户端 `max_retries=0` 关闭隐式重试，显式传入每次调用的 `timeout`），自研循环与熔断器的行为分类如下：

| 异常类别 | 是否当场重试 | 是否计入熔断连续失败 | 说明 |
|:---|:---:|:---:|:---|
| 超时（`APITimeoutError` / `TimeoutError`）、网络连接错误 | ✅（最多 `llm_max_retries=2` 次额外重试） | ✅ | 退避 = 指数退避 × 随机抖动（测试全部注入假 sleep/时钟，单测零真实等待） |
| HTTP `408`、`409`、`429`、HTTP `5xx` | ✅（遵守 `Retry-After` 响应头，封顶 60s） | ✅ | 瞬时过载/限流/服务端波动 |
| HTTP **`401`、`402`**（鉴权失败、**账户欠费 Insufficient Balance**） | ❌ **立即失败不重试** | ✅ | 余额/密钥问题秒级重试无意义；连续失败达到阈值（默认 5）即熔断，冷却期本地拒绝，防止逐批重试风暴 |
| HTTP `400`、`403`、`404`、`422` 及其他非传输异常 | ❌ | ❌ | 请求格式/权限策略/参数错误是调用方确定性问题，不应误开全局熔断 |

- **三态熔断器（`CircuitBreaker`）**：`CLOSED(0)` 正常放行 → 连续失败达 `llm_circuit_failure_threshold`（默认 5）进入 `OPEN(2)` 冷却 `llm_circuit_cooldown_s`（默认 60s）→ 冷却结束进入 `HALF_OPEN(1)` **只放行 1 个试探请求**，其余并发请求在本地立即拒绝；试探成功回到 CLOSED 清零计数，试探失败立即重回 OPEN 并重新计时冷却。所有状态转换加锁并暴露为 Prometheus 指标 `paper_agent_llm_circuit_state` 与 `paper_agent_llm_circuit_transitions_total`。
- **业务兜底与诚实标记不混用**：熔断或重试耗尽抛出的异常由 Reviewer / 抽取层原有降级路径捕获——Reviewer 将本批标记 `mechanical-only`、`semantic_checked=False`、`verdict.reason` 含降级说明（不伪装成模型已做语义核验）；评测器遇到任何非零 `semantic_checked=False` 都会将 `citation_mode` 判为 `mixed` 并判套件失败。离线评测、消融与 CLI `survey` 的实验判据与线上服务可用性严格分离。

### PDF 下载安全与缓存新鲜度（`tools/download.py`）

- **逐跳白名单与 SSRF 防护**：`follow_redirects=False` 手动处理 301/302/303/307/308 链（最多 `max_redirects=5` 次跳转，超限返回 `http_error`）。每一跳发出 HTTP 请求**之前**检查：scheme 仅允许 `http/https`、端口仅标准端口、hostname 在允许的文献域名白名单内、经 `getaddrinfo` 解析的所有 IP 均为公网单播地址（拦截 `127.0.0.0/8`、`10/8`、`172.16/12`、`192.168/16`、`169.254.0.0/16`、`::1` 等，即使白名单域名被 DNS rebinding 解析到 `127.0.0.1` 或云元数据 `169.254.169.254` 也在发包前拒绝）。跳转策略拒绝目标返回 `ToolError(type="invalid_input", message="redirect policy rejected target ...")`，且**被拒的那一跳绝不发出 HTTP 请求**。付费墙 `401/402/403` 拒绝入库（`type="paywall"` / `http_error`，按原契约）。
- **流式大小上限**：先检查 `Content-Length`（超过 50MB 直接拒绝），再在 `iter_bytes()` 流式累计字节数，超限立即中断并返回 `type="too_large"`，绝不落盘残缺文件。
- **整条链总墙钟预算（慢速滴流防护）**：`httpx` 的 `read` 超时只限制相邻数据块的间隔——若服务器每秒滴 1KB，总耗时可拖到数分钟而 read 超时永不触发。实测某篇 ACL Anthology PDF（702,939 字节）在家庭跨境慢速网络下耗时 **97.41s**（约 7.2 KB/s）完成下载。为此增加 `pdf_download_total_timeout_s=120.0`：在 `monotonic` 时钟下从整条跳转链起点计总耗时，超预算立即中止并返回 `type="timeout", retryable=False`（避免外层 3 次重试把 120s 放大成 360s），且不写残缺缓存。
- **缓存 TTL 与条件刷新（ETag / Last-Modified）**：
  - `pdf_cache_ttl_s=604800`（7 天）内新鲜缓存命中：**0 次 HTTP 请求、0 次 DNS 解析**（命中路径只做纯字符串策略检查），离线评测不依赖外网 DNS。
  - 过期（或显式 `ttl_s<=0` 强制刷新）：发起条件请求携带 `If-None-Match`（来自记录的 ETag）与 `If-Modified-Since`（来自 Last-Modified）。服务端回 `304 Not Modified` → 复用本地 sha 文件并更新索引 `fetched_at`（指标记 `outcome="revalidated"`）；回 `200` → 新内容以新 sha 文件落盘并原子更新索引（旧 sha 文件保留不删除，其他仍在引用旧文件的任务不受影响），索引采用「读最新 → 合并当前键 → 临时文件原子替换」防并发丢键。
  - 兼容旧格式 `{"url": "sha256"}` 索引（以索引文件 `st_mtime` 作为初始 `fetched_at`），下次写入自动升级为带元数据的字典格式。
  - **真实 arXiv 实测（家庭宽带单样本，非 SLA）**：`https://arxiv.org/pdf/2410.20724` 首次下载 4,376,532 字节耗时 **29.34s**；立即第二次新鲜命中 **0 次 HTTP**；强制过期后发条件请求，arXiv 真实返回 **`304`**，复用本地文件耗时 **1.22s**（本次观测约为首下的 1/24，仅说明条件请求省掉大文件传输，不代表任何网络 SLA）。

### 版本化 LLM 结果缓存与域名限速

- **LLM 结果缓存（`LLMResultCache`）**：缓存键为 `SHA256(canonical_json({v:1, namespace, model, messages, temperature, max_tokens, response_format}))`（`namespace` 携带调用方提示词版本标识，改提示词模板即换命名空间使旧缓存自然失效）；TTL 默认 7 天；空 content 不写入。缓存命中不消耗真实 API token，因此不进入 `tokens_used` 的真实计费累加（`llm_tokens_total` 仅累加真实返回的 usage）。
- **开启边界**：`ServiceOptions.llm_cache_enabled` 默认 `False`；只有 `TaskRunner`（服务端）读取该开关。CLI `survey`、`evals/run_eval.py`、消融脚本都不读它，即使 shell 环境里有同名变量也不会误开——避免「消融测的是缓存而不是模型」这类实验污染。
- **域名限速（`HostRateLimiter`）**：以目标 host 为键在锁内保证相邻请求启动间隔 ≥ 该域名最小间隔（arXiv 3.0s，其余默认间隔可配），支持注入 `monotonic`/`sleep` 以便离线确定性测试。

---

## 📊 可观测性：Prometheus 指标与本地 Trace

`GET /metrics` 暴露以下指标族（前缀 `paper_agent_`，每次 `create_app()` 使用独立 `CollectorRegistry`）：

| 指标名 | 类型 | 标签 | 含义 |
|:---|:---|:---|:---|
| `paper_agent_tasks_enqueued_total` | Counter | — | 成功写入持久队列的任务总数 |
| `paper_agent_tasks_total` | Counter | `status` | 到达终态（`succeeded`/`failed`/`cancelled`）的任务数 |
| `paper_agent_queue_depth` | Gauge | — | 当前处于 `queued` 状态的任务数（抓取前实时从 SQLite 同步） |
| `paper_agent_task_duration_seconds` | Histogram | `status` | worker 领取后执行墙钟耗时分布（buckets 5s–900s） |
| `paper_agent_llm_tokens_total` | Counter | `stage` | 真实消耗的 LLM tokens（缓存命中不计） |
| `paper_agent_llm_circuit_state` | Gauge | — | 熔断器当前状态：`0=CLOSED, 1=HALF_OPEN, 2=OPEN` |
| `paper_agent_llm_circuit_transitions_total` | Counter | `to_state` | 熔断器状态迁移次数（按目标状态） |
| `paper_agent_cache_events_total` | Counter | `kind`, `outcome` | PDF / LLM 缓存事件（`kind=pdf/llm`，`outcome=hit/miss/revalidated`） |
| `paper_agent_tool_errors_total` | Counter | `tool`, `error_type` | 流水线 trace 中观测到的结构化工具错误 |

此外，每次运行仍在本地生成权威的 JSONL 审计轨迹 `trace.jsonl`（`run_start`、`tool_call`、`llm_usage`、`budget_truncated`、`run_end` 等事件），服务端通过 `TraceLogger(listener=...)` 把工具调用事件实时桥接进队列的 `task_events` 表，经 SSE 推送到浏览器，不依赖外部 APM 服务。

---

## 📦 产物与命令一览

| 命令 | 说明 | 需要 Key |
|:---|:---|:---:|
| `paper-agent serve [--host H] [--port P]` | 启动 FastAPI 服务（HTML 演示台 + REST + SSE + Prometheus + SQLite 队列） | 可选 |
| `paper-agent info` | 打印版本与全部运行上限/预算 | 否 |
| `paper-agent --version` | 打印版本号 | 否 |
| `paper-agent search "<query>" [--top-k N] [--json]` | arXiv 检索，相关性排序、按 paper_id 去重 | 否 |
| `paper-agent review "<query>" [--top-k N]` | 单 agent 摘要首句抽取式短综述（轻量模式） | 否 |
| `paper-agent read <arxiv_id \| pdf_url> [--no-llm]` | 单篇精读、门禁、入库与 `rejected.jsonl` | 可选 |
| `paper-agent survey "<query>" [--top-k N] [--no-llm]` | 多源检索 + 四角色证据流水线 + Reviewer 循环（同步执行） | 可选 |

`survey`（CLI 输出到 `outputs/paper-agent/<run-id>/`，服务端输出到 `outputs/paper-agent/<task_id>/`）固定写出 **8 个文件**：

| 文件 | 内容 |
|:---|:---|
| `review.md` | 六节综述：活跃结论在前；降级项以「证据不足（Reviewer 打回降级）」归入局限节；附预算截断与检索源降级注记 |
| `comparison.csv` | **仅活跃结论**的长表；同数据集上下文 ≥2 条的 metric 标 `comparable`，不同数据集/孤例标 `not_comparable`，非 metric 为 `n/a` |
| `papers.bib` | 论文级 BibTeX（按论文集合生成，与单条 claim 降级无关） |
| `evidence.jsonl` | 最终活跃 claim（含 `paper_id, claim_type, page, section, quote, claim_id`） |
| `papers.jsonl` | 论文元数据（sources、cited_by_count 等） |
| `review_report.jsonl` | 全部轮次累计 verdict（含 `reason`、`action`、`semantic_checked`） |
| `trace.jsonl` | `tool_call` 记录、`llm_usage` 分阶段 token、`budget_truncated` 与 `run_end` 事件 |
| `rejected.jsonl` | 门禁拒绝的候选与原因 |

脱敏样例见 [outputs/sample-run/](outputs/sample-run/)。

---

## 🧪 评测体系与真实实验结果

### 非自证评测设计（25 条五类用例）

| 类别 | 条数 | 组成与真实测量 |
|:---|:---:|:---|
| `topic_search` | 6 | 冻结真实检索快照，报 `paper_precision@k` 与 `paper_recall@k`（本快照每题标 3 个相关项、k=5，所以 precision@5 上限是 0.6，recall@5 可达 1.0） |
| `single_paper_read` | 9 | 3 条真实 `extract_claims + apply_gate` 对照离线候选标签 + 6 组 Reviewer 独立释义评测（每组 4 对共 24 对，全部 `text != quote`） |
| `multi_paper_compare` | 5 | 4 条跨数据集 `not_comparable` 约束 + 1 条真实 `run_survey` 端到端（`papers_override` 固定 3 篇 PDF 隔离实时检索波动） |
| `failure_handling` | 3 | 空结果、PDF 404、扫描件无文本层诚实报错 |
| `security_boundary` | 2 | 付费墙 403 拒绝、非白名单主机拒绝 |

离线标签 `evals/fixtures/curated_labels.json`（绑定三篇 PDF 的 SHA256）包含：41 条候选标签（15 正 / 26 负）、36 条独立金标准句、24 对独立释义（12 supported、6 overstated、6 topic-mismatch）和 12 条消融压力样本。
**标签来源声明**：由工程审阅对照原文逐条审阅固化（AI 辅助审阅，**非第三方多人盲标**，样本仅 3 篇论文 / 24 对释义）。端到端结论质量一律用这套离线标签复算，**不让 Reviewer 给自己的产出打分**；未标标签的新候选/新结论触发 fail-closed 失败。

### 实测结果

以下两次完整运行均为 **25/25 通过**，版本化 JSON 原文已提交在仓库中：

- 语义模式报告：[evals/reports/report_v1.0.1_p0_semantic.json](evals/reports/report_v1.0.1_p0_semantic.json)（摘要 [evals/eval_summary.md](evals/eval_summary.md)）
- 无 Key 机械报告：[evals/reports/report_v1.0.1_p0_mechanical.json](evals/reports/report_v1.0.1_p0_mechanical.json)（摘要 [evals/eval_summary_mechanical.md](evals/eval_summary_mechanical.md)）

| 指标 | 无 Key 机械模式（Reviewer 全放行可定位句） | DeepSeek 语义模式（`deepseek-v4-pro`） |
|:---|---:|---:|
| `citation_mode` | `mechanical` | `semantic`（`semantic_checked` 100%） |
| `paper_precision@k` / `paper_recall@k` | 0.6000 / 1.0000 | 0.6000 / 1.0000 |
| `extraction_precision`（规则抽取候选在离线标签上的精确率） | **0.3659**（15/41） | **0.3659**（15/41） |
| `extraction_recall`（抽取候选对 36 条独立 gold 覆盖） | 0.3056（11/36） | 0.3056（11/36） |
| `citation_precision`（最终活跃结论离线支持率） | **0.3659**（15/41） | **0.9286**（13/14） |
| `hallucination_rate`（= 1 − citation_precision） | 0.6341 | **0.0714**（1/14） |
| `coverage_score` / micro gold 召回 | 0.3056 / 0.3056 | 0.2778 / 0.2778（10/36） |
| Reviewer TPR（12 supported 放行率） | 不评（`null`） | **1.0000**（12/12） |
| Reviewer FPR（12 unsupported 误放率） | 不评（`null`） | **0.0000**（0/12） |
| `avg_cost`（端到端 survey 自身 LLM tokens） | 0.0 | **45,850.0**（抽取 0 + Reviewer 45,850） |
| `avg_latency`（端到端 survey 墙钟秒数） | 2.00 | **204.00** |
| `avg_steps`（端到端 trace `tool_call` 实测均值） | 21.0 | **27.0** |

**怎么解读这组数据**：
1. 语义 Reviewer 确实能筛掉大部分机械噪声：41 条机械可定位候选里只有 15 条符合离线标签的类型与语义要求（26 条负例多来自前 4 页正则弱命中）。Reviewer 把离线结论不支持率从 **63.41% 压到 7.14%**，独立释义对 TPR=1.0、FPR=0.0（样本小，不外推）。
2. 代价是召回微损与高 token/延迟成本：gold 覆盖从 11/36 降到 10/36（误杀 2 个正例候选），Reviewer 消耗 45,850 tokens（绝大部分是推理模型 reasoning token）。**抽取召回 30.6% 才是当前系统最大瓶颈**（规则先到先得、满额即停在论文前 4 页）。
3. CI 双模式门禁严格区分两种模式：PR / push 的离线 `eval` job 无需 API Key，跑全量 pytest + 机械评测并强制断言 `citation_mode == "mechanical"`；真实语义评测仅在手动 `workflow_dispatch` 或每周一定时触发（仓库配置了 `DEEPSEEK_API_KEY` secret 时执行，未配置时打印 notice 明确跳过），要求 TPR ≥ 0.75、FPR ≤ 0.25 且 `citation_mode="semantic"`（出现回退 `mixed` 直接判失败）。机械模式报告中 Reviewer 的 TPR/FPR 始终为 `null`（`evaluated=False`），绝不拿全放行冒充语义准确率。

### 同候选池公平消融与 H1–H3 预注册假设检验

完整设计与报告见 [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)（假设公式与阈值先于运行提交固定于 `docs/plans/p0.md`）。消融保证三臂（`gate_only` / `full_reviewer` / `selective_reviewer`）在 Reviewer 第 0 轮看到的 `claim_id` 集合完全相同，只改变 Reviewer 策略；汇总器带 `llm_complete` 硬门禁，凡出现非策略主动跳过导致的 `semantic_checked=False` 降级（例如真实遇到的 HTTP 402 欠费事故），该臂判为未评估、不进入假设检验。

- **H1 通过**：压力池（53 条 = 41 自然 + 12 注入）全量审把 6 条注入坏断言从 `gate_only` 的 **6/6 压到 0/6**（自然池离线精确率从 0.3659 提升到 **0.9286**）。
- **H2 通过**：压力池 `selective_reviewer` 的 Reviewer tokens 为 **9657**，比全量审 **57386** 节省 **83.2%**。
- **H3 通过**：选择性送审坏断言残留 **0/6**（≤ 上限 ⌈0.5×6⌉=3），注入子集 `stress_precision` 达 **1.0000**（高于 `gate_only` 的 0.5）。
- **边界同时被证实**：`selective_reviewer` 仅以 `text != quote` 为送审触发条件，跳过全部规则句，导致自然池 26 条类别误标全部保留（自然精确率仍 0.3659 vs 全量 0.9286），压力池整体活跃精确率 **0.4468** 也低于全量审的 **0.9500**。节省 token 的策略不能直接替代全量审。

**PDF URL→SHA 缓存基准（机械 Reviewer 隔离 LLM，`protocol_passed=true`）**：

- **冷运行**（全新空缓存目录）：端到端 **10.42s**，真实 HTTP **3 次**，缓存命中 0/3。
- **暖运行 3 次**（每次新建 `PdfDownloader` 模拟进程重启从磁盘重读索引）：墙钟 **1.56 / 1.67 / 1.78s**（min / median / max），冷/暖中位倍率 **6.24x**；暖运行命中均 **3/3**、真实 HTTP 均 **0 次**（自定义 transport 计数实测）。该基准隔离验证网络下载缓存收益；服务端另支持带 TTL/ETag 的增量新鲜度策略，可配置强制条件刷新。
- **测试规模与离线自包含**：`pytest` 共 **196 项**全部通过（本机实测在封禁全部非回环 socket 连接与外部 DNS 解析的环境下通过，证明测试不依赖外网）；全新非 editable wheel（`paper_agent-1.1.0-py3-none-any.whl`）安装到干净虚拟环境后，子进程真实 `paper-agent serve` 冒烟已跑通健康检查、HTML 页、SSE 重放、真实检索下载产出 14 条带页码引用的证据、排队取消（`attempts=0`）、运行中合作式取消与 Prometheus 终态计数。

---

## 📁 项目结构

```text
paper-agent/
├── src/paper_agent/
│   ├── cli.py                  # CLI 入口：serve / info / search / review / read / survey
│   ├── config.py               # Limits 与 ServiceOptions（环境变量覆盖与校验）及 LLMConfig
│   ├── graph.py                # LangGraph 四角色编排（降级循环、预算守卫、合作式取消检查点）
│   ├── llm_runtime.py          # call_chat_completion（超时/重试）、CircuitBreaker、LLMResultCache
│   ├── ratelimit.py            # HostRateLimiter 域名级最小请求间隔限速
│   ├── metrics.py              # Prometheus 独立 CollectorRegistry 指标定义
│   ├── service/
│   │   ├── api.py              # FastAPI create_app、REST/SSE 路由、静态页与产物白名单服务
│   │   ├── queue.py            # TaskQueue：SQLite WAL、BEGIN IMMEDIATE、租约/心跳/fencing/取消
│   │   └── runner.py           # TaskRunner：worker 线程池、心跳线程、stale 回收、trace 桥接
│   ├── static/
│   │   └── index.html          # 单文件 HTML/CSS/原生 JS 演示台（零 CDN、非 Streamlit）
│   ├── agents/                 # reader / reviewer / searcher / synthesizer / single
│   ├── tools/                  # search / openalex / search_multi / download / parse / extract /
│   │                           # gate / compare / synthesize / schemas / expand(独立)
│   ├── store.py                # EvidenceStore（SQLite WAL 审计写入）+ evidence.jsonl
│   ├── trace.py                # JSONL trace（支持 listener 实时转发）与步骤一致性
│   └── eval.py                 # 非自证评测引擎（离线标签判分、模式门禁、失败聚类）
├── deploy/prometheus.yml       # Docker Compose monitoring profile 的 Prometheus 抓取配置
├── Dockerfile                  # 多阶段构建、uv --frozen --no-dev --no-editable、非 root、HEALTHCHECK
├── docker-compose.yml          # 默认单服务 api（无 Redis）；monitoring profile 可选 Prometheus
├── .dockerignore               # 排除 .env / .venv / tests / outputs / 缓存，防密钥进镜像层
├── evals/                      # cases.jsonl、run_eval.py、冻结 fixtures、版本化报告与摘要
├── docs/
│   ├── architecture.md / blueprint.md / acceptance.md
│   ├── plans/                  # p0.md、p2.md（实施前预注册的判据与公式）
│   ├── experiments/            # p0_ablation.md 等公平消融与模型对比报告
│   ├── failures.md             # 真实失败复盘（自证评测、实验混淆、402 降级污染等）
│   └── resume.md               # 简历表述与面试问答口径
├── scripts/experiment_ablation.py  # 同候选池消融与冷/热缓存基准脚本
├── tests/                      # 196 项 pytest 测试（纯离线、禁真实 sleep、禁外网 HTTP）
└── .github/workflows/
    ├── eval.yml                # PR/push 离线 eval job（pytest + 机械评测）+ 定时/手动 semantic job
    └── docker.yml              # PR/push Docker 构建、非 root 校验与容器内端到端冒烟
```

---

## ⚖️ 设计取舍与已知限制

1. **不是向量 RAG 系统**：没有文本切块（chunking）、Embedding、向量库、BM25 或 Rerank。证据定位依赖 PDF 页文本 + 关键词正则候选抽取 + quote 子串校验。因此它不包装成「向量检索 RAG」（向量混合检索与 Rerank 实践见作者的另一独立项目 [local-rag-assistant](https://github.com/MJNBA/local-rag-assistant)）。
2. **Q1 纯 SQLite 队列是单机方案，不是多副本高可用架构**：WAL + `BEGIN IMMEDIATE` + `busy_timeout` 适合单台机器、单个服务进程（多 worker 线程）的轻中度异步任务；不支持跨多台机器的水平扩展共享队列，也不应在网络文件系统（NFS/SMB）上多主机共写同一个 SQLite 文件。`TaskRunner` 与熔断器实例的作用域是单个进程：多进程部署时每个进程有各自的 worker 池与熔断计数。
3. **合作式取消非硬中断**：正在执行的阻塞调用只有在当前网络读/写受各自超时或墙钟预算（LLM `llm_timeout_s`、PDF 整链 `pdf_download_total_timeout_s`）约束退出后，才会在下一个图检查点响应取消，因此取消延迟上界取决于当前步骤自身的超时设置，而不是立即 kill 线程。
4. **抽取召回与页序偏置（当前最大质量瓶颈）**：`extract_rules` 按页序先到先得、单类满 3 条即停、单篇满 15 条返回，导致候选大多来自引言前 4 页；41 条候选在独立标签下精确率仅 **0.3659**，对 36 条独立 gold 的召回仅 **0.3056**。`metric` 正则含 `improves?`、`dataset` 含 `corpus` 也带来误标。优先改进方向是按章节分布配额与弱关键词置信度改造抽取阶段，而非无限加 Reviewer 轮数。
5. **Reviewer 的降级语义与信息上限**：Reviewer 只看 `claim_type, claim_text, quote, page, section`，不看前后段落全文；图循环只做 `demote` 降级过滤与确定性重渲染（从不 LLM 改写句子），因此活跃结论数会随降级减少（如 41 → 14）。任何 LLM 回退都显式标 `semantic_checked=False`。
6. **缓存与降级的作用域边界**：LLM 结果缓存键绑定模型、参数与消息（含 `namespace` 版本命名空间），适合确定性 temperature 下的重复审阅请求；跨进程共享同一 SQLite 文件可复用结果，但不做跨主机主动广播失效。PDF 旧 sha 文件在更新后不自动垃圾回收（防并发误删引用），长期运行需运维侧清理未引用 sha 文件。LangSmith 仅在环境显式设 `LANGSMITH_TRACING=true` 且有 Key 时由 LangGraph 自动上报，项目无显式封装，**本地 `trace.jsonl` 是权威复盘通道**。
7. **标签规模小**：离线标签是 3 篇论文、41 候选、36 gold、24 对释义的小样本 AI 辅助审阅，用于证明评测方法学与对照公平性，不代表生产级统计泛化精度。项目**未做人工效率对照实验**，不宣称节省了多少人工小时；可量化的只有离线精确率/覆盖率与 token/墙钟成本。

---

## 📚 文档

- [docs/architecture.md](docs/architecture.md)：真实代码拓扑、角色边界、SQLite 定位与预算表
- [docs/experiments/p0_ablation.md](docs/experiments/p0_ablation.md)：同候选池公平消融、H1–H3 假设检验与冷/热缓存基准
- [docs/failures.md](docs/failures.md)：真实失败与纠错复盘（含评测自证拆解与 HTTP 402 降级污染实验数据）
- [docs/plans/p0.md](docs/plans/p0.md) / [docs/plans/p2.md](docs/plans/p2.md)：先于代码实现提交固定的判据、公式与验收计划
- [docs/blueprint.md](docs/blueprint.md)：上游蓝图出处、改动点与偏离说明
- [docs/acceptance.md](docs/acceptance.md)：验收标准与评测纪律
- [evals/README.md](evals/README.md)：用例、指标公式、模式门禁与标签声明
- [docs/resume.md](docs/resume.md)：简历表述与面试问答口径（区分已完成项与未做项）
- [CONTRIBUTING.md](CONTRIBUTING.md)：开发流程

---

## 🙏 致谢与许可

- 设计蓝图参考 [AgentGuide](https://github.com/adongwanai/AgentGuide) 的 [paper-agent 蓝图](https://github.com/adongwanai/AgentGuide/blob/main/projects/01-paper-agent/README.md)（CC BY 4.0）；上游仅有文档蓝图，本仓库全部实现自行完成，改动点逐条记录于 [docs/blueprint.md](docs/blueprint.md)。
- 本仓库代码以 [MIT](LICENSE) 许可开源。
- arXiv 数据使用致谢（官方 API 条款要求）：*"Thank you to arXiv for use of its open access interoperability."*
- 合规红线：PDF 原文不进仓库；只下载公开可访问 PDF（付费墙拒绝）；密钥只走 `.env` 或运行时环境变量，Docker 镜像构建层只显式拷贝 `pyproject.toml`、`uv.lock`、`README.md`、`LICENSE` 与 `src/`，`.env` 由 `.dockerignore` 显式排除。
