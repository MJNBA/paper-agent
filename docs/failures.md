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

## 补充案例 4：arXiv PDF 吞吐骤降，重复下载主导耗时

- **现象**：对照实验中 850KB PDF 下载耗时 8.5 分钟（~1.7KB/s），重复下载同一 PDF 主导总耗时。
- **根因**：下载器无下载前缓存查询，每次真下载；arXiv PDF 吞吐在高频请求后可降至 KB/s。
- **修复**（提交 `24c46c6`）：URL 索引缓存命中（`.cache/pdfs/url_index.json`），相同 URL 直接返回已缓存 sha 文件，跳过网络。
- **验证**：缓存命中跳过网络/跨实例持久化测试；复跑实验显著加速。

## 补充案例 5：LLM 释义 ground truth 超出证据覆盖

- **现象**：M4 语义评测中 LLM 释义 case（m2-007/008）被 Reviewer 判 unsupported——claim_text 断言了 quote 片段未包含的主语/内容。
- **根因**：释义超出其 fragment quote 的覆盖范围（与 M3 规则 claim text>quote 同类问题）。
- **修复**（提交 `bba4371` + M4）：规则 claim `text=quote` 抽取式恒等；eval ground truth 按 §8.3.6 对齐为抽取式并记录。
- **教训**：结论不得断言超出其证据；判分标准本身也可能错，发现 ground truth 有误要修正并记录，而非调判分去迎合。

## 复盘方法论

先聚类失败模式再打补丁（§8.3.3），优先修最高频模式；每次改动跑全集；保留版本化记录；判分标准先固定再改实现。失败案例同时转化为 evals 的失败处理/安全边界用例，使回归可被自动捕捉。