# 验收标准

## 六条完成标准 → 本项目量化门槛

采纳 AgentGuide `projects/README.md` 的六条项目完成标准，转成可判定门槛。

| 上游标准 | 本项目判定门槛 | 验证方式 |
|:---|:---|:---|
| 有明确场景和目标用户 | README 首段写清用户、输入、输出 | 人工核对 README |
| 有工具列表、权限分级和错误处理 | 七个工具均有 schema、失败路径测试、权限说明 | pytest 失败路径用例 + docs |
| 有 trace，失败后能复盘 | 任一 run 的 trace.jsonl 可还原全部工具调用 | 抽查 trace 与产物对应关系 |
| 有 20 条以上 eval case | v1.0.1 起为 25 条且五类齐全（**6/9/5/3/2**，单篇含真实抽取评测与独立释义 Reviewer 组，多篇含真实 `run_survey`） | run_eval.py 统计 |
| README 能让别人 clone 后跑通最小 demo | 干净环境实测通过一次 | M5 干净环境验证记录 |
| 简历表达能讲清架构、指标和 trade-off | 能口述四角色职责边界、离线评测口径与成本/精度 trade-off（不引用已作废的 28 vs 3 与 1.0 自证指标） | 当前 `docs/resume.md` + `docs/experiments/p0_ablation.md` |

## 里程碑验收表（M0–M5 为历史里程碑记录；v1.0.1 起口径见下行补充）

| 步 | 分支 | 通过条件 | tag |
|:---|:---|:---|:---|
| M0 | `chore/scaffold` | pytest 通过；README 有安装步骤；密钥与 PDF 已被忽略（check-ignore 实测）；最小 CLI 打印版本 | v0.0.1 |
| M1 | `feat/m1-search-review` | 同一 query 连续两次运行都返回 5 篇且链接可访问；空结果与限流路径有测试 | v0.1.0 |
| M2 | `feat/m2-pdf-evidence` | 随机抽 10 条 claim 每条可定位到 page 或 section；10 条固化为 eval case；trace 可还原工具调用 | v0.2.0 |
| M3 | `feat/m3-multiagent-compare` | 拆分后引用准确率不低于 M2 单 agent 基线；成本与步数变化有记录；不同任务指标不硬比较 | v0.3.0 |
| M4 | `feat/m4-eval-trace` | 五类 case 齐全；报告给出全部七项指标；失败类型有聚类统计 | v0.4.0 |
| M5 | `chore/m5-docs-resume` | 干净环境按 README 从零跑通最小 demo；≥3 个真实失败案例复盘 | v1.0.0 |
| P0（非里程碑重排） | `fix/p0-eval-and-ablation` | 废弃 `text=quote` 自证判分与硬编码步数；同候选池 Reviewer 消融；离线标签完整性 fail-closed；语义模式 TPR≥0.75/FPR≤0.25 且全 `semantic_checked`；无 Key 机械契约通过；全量 pytest 通过 | 不打新 tag（版本号 1.0.1） |

## 评测纪律

1. case 与判分标准先固定，再改实现；禁止边改实现边改标准。
2. 每次改动跑全集，不只跑刚修的那条。
3. 先聚类失败模式再打补丁，优先修最高频模式。
4. 保留版本化记录，说明哪个版本产出哪份结果。
5. 设预算与停止规则，避免反复跑全集烧掉额度。
6. 判分标准本身也可能错，发现 ground truth 有误要一并修正并记录。

## 通用合并流程

开分支 → 先写 `docs/plans/mX.md` → 先测试后实现 → 小粒度提交（一个工具/一个角色/一组测试一个 commit）→ 推分支开 PR → 按上表验收 → 合并 main（保留 merge commit）→ 打 tag 推送。