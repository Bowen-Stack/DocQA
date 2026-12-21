<div align="center">

# DocQA · 文档 RAG Agent 平台

**上传课件与文档，异步解析并建立向量索引，用带引用溯源的 RAG Agent 回答基于文档内容的问题。**

> **这个项目不是什么**：不是通用 Agent 平台，也不是扫描件 OCR 系统。核心是**文档解析 + 混合检索 +
> 引用溯源 + 可复现检索评测**；并在此之上实现了有同集对照证据的 Agentic RAG 闭环，但不宣称对任意开放域问题有效。

[![CI](https://github.com/Bowen-Stack/DocQA/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Bowen-Stack/DocQA/actions/workflows/ci.yml)
[![eval-nightly](https://github.com/Bowen-Stack/DocQA/actions/workflows/eval-nightly.yml/badge.svg)](https://github.com/Bowen-Stack/DocQA/actions/workflows/eval-nightly.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue?style=flat-square)](LICENSE)
[![Java](https://img.shields.io/badge/Java-17-orange?style=flat-square)](https://openjdk.org/projects/jdk/17/)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Vue](https://img.shields.io/badge/Vue-3-42b883?style=flat-square&logo=vuedotjs&logoColor=white)](https://vuejs.org/)

</div>

## 问题

上传课件和文档后，使用者想知道「答案在第几页、哪一段」，通用聊天模型给不出可核对的出处，企业内网也不允许把整库文档直接交给外部 API。DocQA 把「文档解析 → 混合检索 → 带引用作答 → 证据不足时拒答」做成一条可审计的链路。

## 界面

| 登录与注册入口（按服务端注册模式显示） | 文档架：上传、解析状态、索引版本与操作 |
|---|---|
| ![登录页](docs/00-infra/demo/readme-login.png) | ![文档架](docs/00-infra/demo/readme-documents.png) |
| **问答：引用溯源与治理徽章** | **总览厅：文档、会话与账户** |
| ![问答页](docs/00-infra/demo/readme-ask.png) | ![总览厅](docs/00-infra/demo/readme-home.png) |

## 做法

- **检索**：PDF / Word（`.docx`）/ PPTX / TXT 异步解析分块写入 pgvector；向量与词法两路**并行**召回，RRF 融合后 rerank，引用带 chunk 溯源。
- **作答与拒答**：LangGraph 决策循环（默认 `baseline` plan/tool 两节点；`agentic` 为 Agentic RAG 闭环 `understand → retrieve → evaluate → refine → answer / refuse / review`；`langchain` 复用同一编排、组件层换 `langchain-core`）；证据为空或置信度低于阈值时返回 `refused=true`、空引用与固定拒答文案，不让模型硬编。
- **治理**：Java 控制面（Spring Boot 多模块）+ Python 数据面（FastAPI）分离；MCP 与内置工具统一过白名单、PII 掩码、预算账本、限流、审计；租户隔离贯穿 JWT、业务表强过滤、pgvector 谓词与缓存键。
- **数据/指令边界**：检索片段与改写证据在提示词中包进 `<untrusted source="…">` 并做转义，历史与记忆分别在 `<history>` / `<memory>` 中隔离，系统提示声明区内是数据不是指令；进入模型前还会做确定性的提示注入规则扫描并按需返回 `contentWarnings`（作用与局限见产品指南「文档内容提示注入防护」与 `docs/02-design/prompt-injection-defense.md`）。MCP 工具参数校验：仅对服务端声明了有效 object 类型 `inputSchema` 的工具，在调用前用 JSON Schema 校验参数；HTTP 与 stdio 两种传输走同一校验路径，未声明 schema 的工具不做结构校验。

## 数字（2026-12-21 本机复测与历史记录，统一口径见 [VERIFY.md](VERIFY.md)，方法与环境见 [docs/perf.md](docs/perf.md)）

| 指标 | 数值 | 口径 |
|---|---|---|
| 检索两路并行 | 串行 61.8 ms → 并行 31.2 ms（p95 32.2 ms） | 两通道各 20 ms 桩延迟，30 次采样，`ai-python/benchmarks/bench_retrieval_parallel.py` |
| Python 测试 / 覆盖率 | 1363 passed / 17 skipped（共 1380 条）；覆盖率 87.51% | 离线跑（2026-12-21 复测）；需真 PG / Redis 的用例由 CI service container 跑；门槛 75% |
| Java 测试 | 1152 passed（2026-12-20 记录；离线跑，排除需 Docker 的真库迁移用例） | 各模块 JaCoCo 行覆盖率下限 0.50（`mq-support` 单列） |
| 前端测试 | 57 files / 653 tests passed（2026-12-21 复测）；typecheck / lint / build 通过 | `npm run typecheck && npm run lint && npm run test && npm run build` |
| 离线确定性基线 | retrieval 21 题 R@1 0.7857 / R@5 1.0 / MRR 0.8889；agent 9/9；injection 4/4 | `python -m docqa_ai.eval --suite all --check-baseline`（无网络无密钥） |
| 引用溯源与拒答 | 8/8 无答案题拒答、0 误拒答、citation_support_rate 0.9787 | 56 题人工核验集真实模型 run（2026-12-18 记录，DashScope，原始产物未入库） |
| 检索质量（同集） | R@1 0.8229、R@5 0.9792、MRR 0.9340、nDCG@5 0.9352 | 56 题 v2.1，2026-12-18 记录；执行口径见 `docs/02-design/eval-protocol.md` |
| 夜间真模型小样本 | R@1 0.929、MRR 0.976、faithfulness 均分 1.0 | 21 题小样本 + 3 负例，`.github/workflows/eval-nightly.yml`（与 56 题集用途不同，见下） |

**图臂说明**：`DOCQA_AI_AGENT_GRAPH_MODE=baseline|agentic|langchain`（默认 `baseline`；兼容旧变量名
`DOCQA_AI_AGENT_GRAPH`，两者同时设置时以 `DOCQA_AI_AGENT_GRAPH_MODE` 为准）。`baseline` 是
`plan → tool / END` 两节点循环，承担通用工具调用（内置工具 / MCP / 网页工具）、checkpoint 断点续跑与
高风险工具审批；`agentic` 是 Agentic RAG 闭环（understand → retrieve → evaluate → refine →
answer / refuse / review），`langchain` 是复用同一闭环编排、组件层换用 `langchain-core` 组件的对照臂，两臂**不执行通用工具调用**，
max_rounds 与请求超时同样生效。`agentic` / `langchain` 的生产装配固定使用证据不足时直接作答
（`on_insufficient=answer`）；`review` 策略的 `interrupt()` 人工复核只在直接构造图时可用（协议演示/测试），生产装配不启用。
PG checkpointer 由 `DOCQA_AI_CHECKPOINT_ENABLED` 单独开启，遗留检查点默认保留 72 小时后由周期任务清理。
`agentic` 与 `langchain` 两臂需真实 LLM provider（`DOCQA_AI_LLM_PROVIDER=openai` 并配齐 base_url /
api_key / model），缺配置启动即拒绝、不静默降级；模型连接优先使用管理页按租户配置的生效连接，
未配置时回退到环境变量。三臂同集对照协议见 [rag-three-arm-protocol.md](docs/02-design/rag-three-arm-protocol.md)。

## 评测口径

- **56 题 v2.1 人工核验集**（`human_verified` 56/56）+ 真实 PG 混合检索（向量 + 词法 + RRF）+ 真实 rerank
  是检索质量的主口径；协议、阈值与执行记录见 [eval-protocol.md](docs/02-design/eval-protocol.md)、
  [rag-closed-loop-protocol.md](docs/02-design/rag-closed-loop-protocol.md)、
  [rag-three-arm-protocol.md](docs/02-design/rag-three-arm-protocol.md)。真模型 run 的原始文件保存在
  运行者本机 `ai-python/src/docqa_ai/eval/runs/`（不入库），本仓库只保留题集、阈值、基线与执行记录。
- **夜间评测是另一套小样本**：`.github/workflows/eval-nightly.yml` 运行 `eval/corpus.py` 的
  12 文档 / 21 正例 + 3 负例小样本（R@1 0.929、MRR 0.976、faithfulness 均分 1.0，2026-11-25 记录），
  用于每日低成本真模型冒烟与回归门禁（R@1 ≥ 0.92、MRR ≥ 0.95、faithfulness ≥ 0.8）；它**不是**
  56 题集，两者的题量、用途和阈值不得混用。
- 闭环对照（两次独立 run，2026-12-16 记录）：multi-hop `full_evidence@5` 5/6 → 6/6；三臂对照
  （2026-12-16 记录）：baseline / agentic / langchain 的 multi-hop `full_evidence@5` = 3 / 5 / 5，
  agentic 与 langchain 逐指标一致。
- 离线确定性基线（无网络无密钥，CI 门禁）：`agent.json` 9 个治理用例 pass_rate=1.0；
  `injection.json` 4 个提示注入场景（规则覆盖 / 固定输出 / 角色改变 / 正常回答告警）全部通过；
  `retrieval.json` 21 题 R@1=0.7857、R@5=1.0、MRR=0.8889（特征哈希向量，与语义检索不同空间，
  只作链路回归基线）。
- 样本量限制：56 题仍不足以证明泛化能力；nightly judge 与生成模型不同源（评审记录使用 `qwen-max`，
  生成 `qwen-plus`），但仍是同一供应商，存在偏向风险，独立 judge 对照随黄金集扩充更新。
- **提示注入防护的边界**：检索片段进入模型前做确定性规则扫描（四类：规则覆盖 `rule_override`、
  角色改变 `role_change`、固定输出 `fixed_output`、系统标记伪装 `system_spoof`），结果只带类别、
  引用序号与告警级别（`WARN` / `STRONG`），不回显命中原文，也不直接拒答。规则是启发式的，改写、
  编码、跨片段拆分可能漏检，正常文本也可能误报；它用于提示用户核对来源，不是内容安全的完整替代。
  设计细节见 [docs/product-guide.md](docs/product-guide.md#文档内容提示注入防护)。

### 早期小样本结果（2026-11-25，DashScope，跨文档；仅作历史沿革，不是当前口径）

| 指标 | 数值 | 口径 |
|---|---|---|
| recall@1 | 0.929 | **自建 21 题标注集 + 2 份跨文档干扰文档 + 3 条负例**，`text-embedding-v3` + `gte-rerank-v2`；样本小，不代表泛化能力 |
| recall@3 / @5 | 1.0 / 1.0 | 同上 |
| MRR / nDCG@5 | 0.976 / 0.979 | 同上；跨文档 hard negative 下 `labor-q2`「经济补偿」被干扰块挤下 R@1（正确块落 top2） |
| faithfulness 均分 | 1.0（门禁 ≥ 0.8） | LLM judge，生成 + 引用核对（nightly 真模型） |
| recall@1（离线基线） | 0.786 | 特征哈希向量（[`ai-python/src/docqa_ai/eval/baselines/retrieval.json`](ai-python/src/docqa_ai/eval/baselines/retrieval.json)），与语义检索不同空间，仅作链路回归基线 |

复现：`python -m docqa_ai.eval --suite all`（真实 provider 环境变量见下）；
2026-11-25 本地真实复现与 nightly 同口径一致。
Nightly 的 R@1 下限已按这次小样本结果评审为 **0.92**（MRR 仍为 0.95）：它用于防止低于当前公开基线，
并不表示 0.929 已达到泛化质量目标；扩充黄金集后必须重新评审阈值。未据此声称远端 nightly 已通过。
**数据集仍是内置标注集、样本量不足以证明泛化能力**；评测已覆盖跨文档召回（候选池混入
干扰文档）与「文档无答案」负例（观察误召回率与 top_score 分布）。真实 PDF 课件黄金集已扩充至
56 题并完成人工核验（v2.1，`human_verified`），口径单一事实源见
[docs/02-design/eval-protocol.md](docs/02-design/eval-protocol.md)；offline/real 对照表见
[docs/02-design/retrieval-eval.md](docs/02-design/retrieval-eval.md)。

> 口径说明：recall 系列在全语料 scope（含跨文档干扰文档）下测得，未启用词法通道（纯向量 + rerank）；
> faithfulness 评审使用 `qwen-max`、生成使用 `qwen-plus`（两者不同模型、仍是同一供应商，存在同供应商
> 偏向风险），独立评审模型对照将随黄金集扩充一并更新。引用支持率用确定性片段覆盖计算兜底，不靠 LLM 自评。

> **开箱默认离线**：`offline` provider 为特征哈希向量 + 抽取式回答 + noop rerank，
> 零外呼、零成本，但**不是语义检索**。切真需设 `DOCQA_AI_EMBEDDING_PROVIDER` /
> `DOCQA_AI_LLM_PROVIDER` / `DOCQA_AI_RERANK_PROVIDER`（前缀是 `DOCQA_AI_`），切真或开启界面模型连接时
> 还需把 `DOCQA_AI_EXPERIMENT_BUDGET` 与 `DOCQA_AI_EXPERIMENT_TOKEN_BUDGET` 都设为正数；常用键见
> [`ops/env/local.env.example`](ops/env/local.env.example)，完整键集以
> [`ai-python/src/docqa_ai/config.py`](ai-python/src/docqa_ai/config.py) 为准；
> 生成模型也可只设机器环境的 `DASHSCOPE_API_KEY`，启动脚本会在进程作用域派生
> `DOCQA_AI_LLM_*`（容器模式同样生效），无需把 key 写进 local.env。
> 切真后对已有文档**重建索引**（哈希向量与语义向量不在同一空间）。
> 三套变量面（服务 `DOCQA_AI_*` / 评测 `DOCQA_EVAL_*` + 无前缀 / nightly secrets）不要混用。

## 架构

```mermaid
flowchart LR
    FE[frontend-vue] -->|/api/v1| GW[agent-gateway 8080]
    GW --> US[user-service 8081]
    GW --> DS[document-service 8082]
    GW --> AS[admin-service 8083]
    GW -->|/agent, /internal| AI[ai-python 18000]
    AS -->|/internal/memories| AI
    DS -->|parse-requested| MQ[(RocketMQ)]
    MQ --> PW[parse-worker / vector-worker]
    PW -->|parse-completed| MQ
    MQ --> DS
    MQ --> AUD[audit-service]
    AI --> PG[(PostgreSQL pgvector)]
    AI --> REDIS[(Redis)]
    DS --> MINIO[(MinIO)]
    FE -->|分片 PUT /docqa-documents| MINIO
    US --> MYSQL[(MySQL)]
    DS --> MYSQL
    AS --> MYSQL
    GW --> MQ
```

前端业务接口只访问 Java 网关（分片上传的预签名 PUT 走前端同源路径反代到 MinIO）；Python 数据面只由 `agent-gateway` 与 `admin-service`（仅记忆治理的
`/internal/memories` 查询/删除）通过内部凭据调用，解析链路走异步消息。
**Python 数据面端口不得对不可信网络可达**：身份结论以网关为准，生产必须配置内部凭据
（`DOCQA_AI_INTERNAL_TOKEN` 或 `DOCQA_AI_INTERNAL_HMAC_SECRET`），并通过网络层收敛可达面
（详见[产品指南](docs/product-guide.md)部署边界节）。

## 快速开始

前置：Docker Desktop（`docker info` 可用）；开发模式另需 JDK 17、Node 22.22+、Python 3.12。
当前 Python/Worker 镜像仅支持 **linux/amd64**（离线 librocketmq 包限制），非 amd64 目标会在构建时明确失败；ARM64 需先提供对应原生依赖，不能使用 amd64 包冒充多架构支持。

```powershell
# 仅首次：生成项目内配置（gitignored）
Copy-Item ops/env/local.env.example ops/env/local.env

# 全容器一条命令（中间件 + 5 个 Java 服务 + Python 数据面 + 解析/向量 worker + 前端）
.\scripts\start-dev.ps1 -Containers
# 网关 http://127.0.0.1:18080 / 前端 http://127.0.0.1:18090

# 开发模式（宿主机进程；worker 仍需容器承载）
.\scripts\start-dev.ps1
docker compose -f ops/docker-compose.infra.yml -f ops/docker-compose.app.yml up -d parse-worker vector-worker
```

> ⚠️ **Windows 开发机注意**：解析 / 向量 worker 依赖 librocketmq 的 Linux C 绑定，无法在 Windows 宿主机运行。
> 请使用 `-Containers` 模式（worker 容器化）跑通「上传 → 解析 → 向量 → 检索」全链路；否则文档向量不写入，检索命中恒为 0。

**获取账号**：全新库默认无账号（安全默认），按部署形态三选一，详见 [getting-started](docs/00-infra/getting-started.md)：

- **邀请码注册（面向公网推荐）**：设 `DOCQA_REGISTRATION_MODE=invite`。管理员登录后在管理页「邀请码」（`/admin/invite-codes`）生成邀请码（选择角色、最大使用次数 1–1000 与有效期，最长 365 天），明文只在生成响应中出现一次，服务端只存 SHA-256 摘要与打码前缀；用户在登录页填写邀请码完成注册。生成、吊销与成功使用均记入审计。
- **开放注册（仅本地演示建议）**：设 `DOCQA_REGISTRATION_MODE=open`，或沿用旧开关 `DOCQA_SELF_REGISTRATION_ENABLED=true`（未显式配置新模式时行为与旧开关完全一致：true=open、false=closed）。开放/邀请码注册都受租户 slug 白名单（`DOCQA_REGISTRATION_ALLOWED_SLUGS`，默认 `default`）与固定窗口限流约束。
- **种子演示账号**：打开 `DOCQA_DEMO_USER_ENABLED=true`（需要管理员账号再加 `DOCQA_DEMO_ADMIN=true`），并在 `ops/env/local.env` 提供 cost ≥ 12 的真实 BCrypt 摘要 `DOCQA_DEMO_PASSWORD_HASH`（模板占位符不算）。
- **第二租户（运维引导）**：全新库只有 `default` 租户。需要新租户时设置高熵值 `DOCQA_TENANT_BOOTSTRAP_TOKEN`（留空即禁用端点），经网关调用 `POST /api/v1/admin/tenants`，携带 `X-Bootstrap-Token` 头与 `{slug, name, tier, isolation}`（`tier` 为 `FREE|STANDARD|PRO|ENTERPRISE`，`isolation` 为 `SHARED|SCHEMA|DEDICATED`）；相同 `slug` 幂等返回既有租户，端点按客户端 IP 固定窗口限流；新租户需加入 `DOCQA_REGISTRATION_ALLOWED_SLUGS` 才允许自助注册。

注册模式公开只读接口为 `GET /api/v1/auth/registration-mode`，登录页据此决定是否显示注册入口以及是否需要邀请码。
管理页「模型」（`/admin/model-connections`）可在界面换模型（凭据 AES-256-GCM 密文落库、不回显、无需重启）；管理面另提供
治理、本租户、配额、审计、用量、记忆、用户、邀请码、重建与用户数据页面，以及面向管理员/被授权审批人的「审批」页（`/approvals`）。

## 核心能力

| 能力 | 说明 |
|---|---|
| 文档 RAG 问答 | PDF / Word（`.docx`）/ PPTX / TXT 异步解析 → 分块 → 向量索引 → 混合检索（向量 + 词法并行，RRF 融合）→ rerank → 带引用回答；同步 + SSE 流式；回答附带引用溯源与内容注入告警（`contentWarnings`） |
| Agent 工具链 | LangGraph plan/tool 循环 + Postgres checkpoint 断点续跑；json / native tool_calls 双通道；高风险工具 interrupt 人在回路审批（「审批」页批准/拒绝，批准后以同一问题续跑并复用已执行的工具结果）；MCP（HTTP/stdio）与内置工具统一治理 |
| 治理 | 每用户配额与工具限流（fail-closed）、预算账本（生成前失败退还未消耗配额）、Kill Switch、PII 掩码前置、提示注入规则扫描与不可信数据围栏、数据保留期清理 |
| 租户隔离 | JWT 租户声明 + 业务表强过滤 + pgvector 谓词纵深防御；跨租户 404；第二租户经 `POST /api/v1/admin/tenants` + `X-Bootstrap-Token` 引导供给 |
| 认证与 RBAC | JWT + refresh 轮换（复用已轮换令牌即吊销整个令牌族）、USER / ADMIN、邀请码／开放／关闭三种注册模式、注册 slug 白名单与限流、登录/改密失败限流、修改口令（吊销全部会话） |
| 文档管理 | 分片上传、断点续传、MD5 秒传、标签、软删除（同时异步清理对象存储与向量）、失败重试、重建索引、取消上传；管理面批量重建索引任务（`/admin/reindex`） |
| 会话与账户 | 删除会话、删除单条问答记录、注销账号（需再次输入当前口令，级联清理会话/执行记录/文档/记忆并吊销全部令牌）；后端不支持时界面隐藏入口或提示不可用 |
| 长期记忆 | 显式「记住：…」指令写入（默认关）、按 `(tenantId, userId)` 命名空间、每用户上限 50 条 / 保留 90 天、注入为不可信参考；用户端点 `/api/v1/memories` 与管理员页 `/admin/memories` |
| 模型连接 | 管理页 `/admin/model-connections` 选择厂商预设、填写 API Key、测试连通性后设为生效；凭据 AES-256-GCM 密文落库且不回显，切换无需重启；测试结果区分可连接 / 密钥无效 / 余额或额度不足 / 模型不存在 |
| 管理面 | 治理、本租户、配额、审计、用量、模型、记忆、用户、邀请码、重建、用户数据页面；审批页 `/approvals` |
| 可观测 | Prometheus 指标、OTel + LangFuse v3 自托管（可选 profile）、审计只追加 + 追踪外链；MQ 消息传播 W3C `traceparent` |

## 技术栈

Spring Boot 3.5 多模块 + Spring Cloud Gateway MVC / FastAPI + LangGraph 1.x（checkpoint-postgres）/
pgvector 混合检索 / DashScope 与 OpenAI 兼容 provider / MCP SDK / RocketMQ / MySQL + Flyway /
Redis / MinIO / Vue 3 + Pinia + TypeScript / OpenTelemetry + Prometheus + LangFuse /
Docker 多阶段 + GHCR / GitHub Actions 三端门禁 + 真库契约测试。

## 已知限制与取舍

- **向量维度固定为 1024**：当前表结构、HNSW 索引、写入与启动守卫是同一套 1024 维契约。更换维度不是改一个配置值，必须新建独立向量空间与迁移并全量重建索引，不能与原向量混写。
- **扫描件 / 图片型 PDF 暂不支持**：解析器覆盖文本型 PDF / Word（`.docx`）/ PPTX / TXT；代码保留了可插拔的 `OcrProvider` 接口，但默认是 `NoopOcrProvider` 且未随附 OCR 引擎，扫描件需先经 OCR 转文本再导入。
- **断点续传依赖分片会话有效期**：上传中断后重连可续传（复用未过期且分片参数一致的分片会话、只为未上传分片重新签名）；会话 TTL 45 分钟，过期后需重新发起；取消或删除未完成上传会中止分片并清理会话。
- **解析与文档大小上限**：单个文件 50MiB、解压后总量 100MiB、最多 500 页、最多 200 万字符；超过时返回
  `DOC-VALIDATION-001`（文件过大）而不是「文档损坏」。可通过 `DOCQA_AI_WORKER_MAX_FILE_BYTES`、
  `DOCQA_AI_PARSE_MAX_EXTRACTED_CHARS` / `_PAGES` / `_UNCOMPRESSED_BYTES` 与 `DOCQA_DOCUMENT_MAX_UPLOAD_BYTES` 调整。
- **批量重建索引与向量空间切换**：管理面 `POST /api/v1/admin/ai/reindex/jobs`（界面 `/admin/reindex`）代理数据面
  `/internal/reindex/jobs`，支持按租户/文档范围重建到目标向量表（进度、取消、重试），源表只读；启动时若向量表内记录的
  embedding 模型与当前配置不一致，或混入其它模型向量，默认拒绝启动；确认丢弃旧向量后可显式开启
  `DOCQA_AI_AUTO_CLEAN_MISMATCHED_VECTORS=true` 清理后启动。
- 默认离线占位、LangGraph 两节点循环的依赖取舍、RAG 正文纯文本渲染（零 XSS 面）等逐条说明见
[产品指南](docs/product-guide.md)与 [docs/02-design/](docs/02-design/)。
- **Embedding 通道故障是有意 fail-fast**：`_embed` 失败或向量查询超过请求截止时间时本次检索报错，不会静默退回纯词法（避免调用方在不知情下拿到仅 BM25 的答案）；词法/rerank 通道故障才会降级并在 span 标记 `fallback`。PostgreSQL 语句超时由 `DOCQA_AI_PG_STATEMENT_TIMEOUT_MS` 控制，默认 15 秒。若要改降级策略需作为显式配置与协议变更单独评审。
- **模型/端点 URL 协议**：公网地址必须使用 HTTPS，明文 HTTP 仅允许 loopback 或私网地址（`DOCQA_AI_*_BASE_URL`、模型连接与联网工具使用同一口径）；本地 Ollama 等回环端点还需显式开启 `DOCQA_LLM_ALLOW_PRIVATE=true`。
- **Redis nonce 降级开关**：默认 Redis 故障时退化到进程内去重并告警；多副本生产部署请设置 `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=true`，此时不可用返回 503 `AGT-AUTH-004` 而非放宽防重放窗口。
- **Embedding 维度/模型切换**：见 [docs/02-design/embedding-dimension-migration.md](docs/02-design/embedding-dimension-migration.md)。
迁移注释中的历史阶段代号见 [索引](docs/02-design/migration-comment-codes.md)。

## 生产部署注意事项

- **必填密钥**：网关与数据面之间的内部凭据 `DOCQA_AI_INTERNAL_TOKEN` 或 `DOCQA_AI_INTERNAL_HMAC_SECRET`（至少一项，多副本建议同时开启
  `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=true`）、`DOCQA_JWT_SECRET`、MySQL / PostgreSQL / Redis / MinIO 各自口令，
  以及 `DOCQA_CRED_MASTER_KEY`（base64 32 字节，网关与数据面同值）。Python 数据面与各 Java 服务使用同一生产判据
  （`DOCQA_ENV` / `DOCQA_AI_ENVIRONMENT` / `APP_ENV` / `SPRING_PROFILES_ACTIVE` 未显式声明 `dev`/`local`/`test` 时默认按生产处理）：
  生产环境下，内部凭据两项都为空、其余必填项为空，或任何已配置项以 `CHANGE_ME` 占位前缀开头时，对应服务会在启动时 fail-fast
  拒绝启动并在错误信息中指明配置项；只校验空值与占位前缀，不做强度评分，也不回显密钥值。显式声明 `dev`/`local`/`test` 的非生产环境
  不启用该校验。跨服务共享项必须配置同一值：`DOCQA_AI_INTERNAL_TOKEN` 在 `agent-gateway`、`admin-service`、`user-service` 与
  Python 数据面之间一致，`DOCQA_AI_INTERNAL_HMAC_SECRET` 在 `agent-gateway`、`admin-service` 与 Python 数据面之间一致，
  `DOCQA_CRED_MASTER_KEY` 在 `agent-gateway` 与 Python 数据面之间一致，`DOCQA_JWT_SECRET` 在 `user-service`、
  `document-service`、`admin-service`、`agent-gateway` 之间一致，数据库 / Redis / MinIO 口令须与中间件一致；不一致会导致内部调用 401 或密文无法解密。
- **注册与账号**：面向公网请设置 `DOCQA_REGISTRATION_MODE=invite`，由管理员生成邀请码；不要保持 `open`。
  种子演示账号默认关闭，开启时必须提供 cost ≥ 12 的 BCrypt 摘要。
- **使用真实向量化模型**：设置 `DOCQA_AI_EMBEDDING_PROVIDER=openai`、HTTPS 的 `DOCQA_AI_EMBEDDING_BASE_URL`
  （公网明文 HTTP 会在启动时被拒绝）、`DOCQA_AI_EMBEDDING_API_KEY`、`DOCQA_AI_EMBEDDING_MODEL`（维度固定 1024），并把 `DOCQA_AI_PG_TABLE` 指向
  独立向量表（默认 `chunk_embedding_1024` 是离线特征哈希空间，真实 provider 配它会被启动守卫拒绝）。
  切模型时新建目标表，用管理页「重建」（`/admin/reindex`，对应 `/api/v1/admin/ai/reindex/jobs`）批量重建，重建完成前旧表保持可读；同时把实验额度
  `DOCQA_AI_EXPERIMENT_BUDGET` / `DOCQA_AI_EXPERIMENT_TOKEN_BUDGET` 设为正数。图形界面配置模型连接时还需
  `DOCQA_CRED_MASTER_KEY`、`DOCQA_AI_MODEL_CONNECTIONS_ENABLED=true`、`DOCQA_LLM_ALLOWED_HOSTS`（如需白名单）与出网策略。
- **跨域与 Cookie**：`DOCQA_CORS_ALLOWED_ORIGINS` 只接受逗号分隔的精确 Origin（含 scheme 与端口，不允许 `*`）；
  前端与网关同源部署时不要放开跨域。生产环境 `DOCQA_COOKIE_SECURE=true`（HTTPS），网关和前端只经 TLS 反向代理暴露；
  `ops/docker-compose.app.yml` 中的 `DOCQA_COOKIE_SECURE=false` 与本地 Host 端口是开发默认值，生产请用独立覆盖文件。
- **网络边界**：Python 数据面（18000）与 metrics（开启 `DOCQA_AI_METRICS_EXPOSED=true` 后默认只监听 loopback 9090）不得暴露到不可信网络，只允许网关访问；
  MySQL / PostgreSQL / Redis / MinIO / RocketMQ 仅限内网。`/health/ready` 检查 Redis 与 PG，任一不可用返回 503。
- **备份与恢复**：需分别备份 MySQL（业务库与 Flyway 历史）、PostgreSQL（pgvector 向量表、checkpoint 与长期记忆表）、
  MinIO 文档桶、Redis（配额 / 额度 / 幂等键属于可变状态，可从冷备或接受重建，但不要与业务库混为一份备份）以及
  `ops/env` 中的密钥；恢复顺序为中间件 → 数据库与对象存储 → Python / worker → Java 服务 → 网关，恢复后验证
  `/health/ready`、登录、上传解析、问答引用与向量行数一致性。仓库提供 `ops/backup/backup.sh`、`restore.sh` 与
  `cleanup-incomplete-uploads.sh`，操作步骤、保留期清理任务与演练检查清单见
  [docs/00-infra/backup-restore.md](docs/00-infra/backup-restore.md)。
- **资源与编排**：生产参考 `ops/docker-compose.infra.yml` + `ops/docker-compose.app.yml` 叠加，并自行覆盖
  密钥、TLS、资源限制与重启策略；解析 / 向量 worker 镜像与 `ai-python` 相同且仅支持 linux/amd64（离线 librocketmq 包）。
- **高风险工具审批（面向公网或多人部署建议开启）**：独立审批人模式代码默认关闭，部署时按环境开启。建议同时设置
  `DOCQA_AI_TOOL_APPROVAL_ENABLED=true`、其依赖的持久化检查点开关 `DOCQA_AI_CHECKPOINT_ENABLED=true`（两者缺一数据面会拒绝启动；
  检查点使用 `DOCQA_AI_CHECKPOINT_DSN`，留空回退 `DOCQA_AI_PG_DSN`）、`DOCQA_AI_HIGH_RISK_TOOLS=<工具名或 mcp__* 前缀，逗号分隔>`，
  以及 `DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER=true`。审批人可指定为：① 租户 `ADMIN` 管理员账号；或
  ② `DOCQA_APPROVAL_APPROVER_IDS` 中列出的 userId（逗号分隔，可为非管理员）。**前置条件与风险**：开启独立审批人模式后，
  发起人不能批准自己触发的高风险操作；若部署只有一个用户且没有第二个管理员或被指定的审批人，高风险工具将一直等待审批而无法执行。
  批准后发起人在问答页点击「继续执行（审批通过后）」或以同一问题重新发起：网关会移除历史中挂起的审批轮次，并让模型复用已执行的工具结果而不再重复调用该高风险工具。

## 常见问题

- **首次启动后登录不了**：全新库默认没有账号且注册模式为 `closed`。按上文「获取账号」设置 `invite` 生成邀请码、
  本地演示用 `open`，或开启种子账号（需合法 BCrypt 摘要）。
- **模型未配置时能用吗**：可以。默认是离线占位模式（特征哈希向量 + 抽取式回答 + noop rerank），零外呼但**不是语义检索**；
  界面会在后端提供模型信息时显示「离线模式」。切真需配置 provider、HTTPS 端点和额度，详见上节。
- **文档一直「解析中」或解析失败**：确认 `parse-worker` / `vector-worker` 容器在运行（Windows 宿主机无法运行依赖
  librocketmq 的 worker），查看任务行的失败原因与错误码后点「重试」；上传任务支持取消（`DELETE /api/v1/documents/{id}/upload`）；超过大小/页数/字符上限会明确提示
  `DOC-VALIDATION-001`。扫描件 / 图片型 PDF 未随附 OCR 引擎，需先转文本。
- **浏览器报跨域或「无法连接服务」**：检查网关 `DOCQA_CORS_ALLOWED_ORIGINS` 是否包含当前页面的精确 Origin，
  以及反向代理是否把 `/api` 转发到网关；浏览器无响应体的网络/CORS 失败与后端 403 `COM-CORS-001` 都会显示可读提示。
- **问答失败后能重试吗**：可以。同一幂等键下失败的请求不会返回 409，会把失败记录清掉后按原问题重新执行；在生成内容前失败的请求会退还未消耗的配额（用户主动中断或已生成答案仍计入配额）。
- **切换模型后检索 0 命中或启动报模型不一致**：新旧 embedding 空间不可混用。新建向量表，用管理页「重建」（`/admin/reindex`）把新表灌满后切换
  `DOCQA_AI_PG_TABLE`；或在确认可丢弃旧向量时开启 `DOCQA_AI_AUTO_CLEAN_MISMATCHED_VECTORS=true`。
- **长期记忆怎么查看/删除**：默认关闭，需设置 `DOCQA_AI_MEMORY_ENABLED=true`。用户通过问答中的「记住：…」显式写入，
  在自己的账号下通过 `GET /api/v1/memories` 查看、`DELETE /api/v1/memories/{memoryKey}` 删除；管理员在 `/admin/memories`
  查看与删除。数据面内部提供 `/internal/memories`（供 Java 侧调用）。写入前会过 PII 与提示注入审查，召回支持
  `DOCQA_AI_MEMORY_MIN_RELEVANCE` 相关度阈值；每用户最多 50 条、保留 90 天。
- **高风险操作一直处于等待审批**：检查数据面 `DOCQA_AI_TOOL_APPROVAL_ENABLED=true` 与 `DOCQA_AI_CHECKPOINT_ENABLED=true`
  是否同时开启、目标工具是否在 `DOCQA_AI_HIGH_RISK_TOOLS` 内，以及网关 `DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER=true`；
  独立审批模式下发起人不能自批，需由另一名 `ADMIN` 账号或 `DOCQA_APPROVAL_APPROVER_IDS` 中的审批人在「审批」页处理。
  若部署只有单一用户且无第二名管理员/指定审批人，需先补充审批人，否则高风险操作无法执行；批准后发起人以同一问题继续执行即可续跑。
- **怎么删除文档、会话或账号**：文档页可删除文档（软删除后立即不可检索，向量与对象存储原始文件异步清理），问答页可删除会话或单条问答记录；
  账户页可修改口令（使全部登录凭据失效）或注销账号（需再次输入当前口令，清理会话、执行记录、文档与记忆并吊销全部令牌）。
  旧版后端未提供对应接口时，界面会提示不可用或隐藏入口。
- **数据保留与注销的口径**（DQ4-07 / DQ5-03）：
  - 消息保留期默认 365 天（`message-retention`），到期的问答消息按 `created_at` 物理删除——**不区分会话是否仍活跃**，持续使用超过一年的会话会丢失一年前的历史消息，界面不会逐条提示。如需长期归档，请自行在删除前导出。
  - 账号注销是跨服务编排（网关级联会话/执行记录/文档/记忆 → user-service 删除账号并吊销令牌），各步**幂等**但**无跨服务分布式事务**；中途失败不会产生半删除状态——账号在最后一步才被删除，此前任何一步失败都可重试。
- **怎么创建第二个租户**：设置 `DOCQA_TENANT_BOOTSTRAP_TOKEN` 后，经网关 `POST /api/v1/admin/tenants` 携带
  `X-Bootstrap-Token` 与 `{slug, name, tier, isolation}` 创建；新租户的 slug 还需加入 `DOCQA_REGISTRATION_ALLOWED_SLUGS` 才允许自助注册。

## 文档

- [本地启动指南](docs/00-infra/getting-started.md) / [产品与界面完整指南](docs/product-guide.md)
- [跨语言契约](docs/02-design/cross-language-protocol.md) / [检索评测](docs/02-design/retrieval-eval.md)
- [本地验证记录](VERIFY.md) / [回滚手册](docs/00-infra/rollback-runbook.md)
- [贡献指南](CONTRIBUTING.md) / [安全策略](SECURITY.md) / [变更日志](CHANGELOG.md)

## 本地一键验证

```powershell
cd ai-python
.venv\Scripts\python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider   # 预期：1363 passed, 17 skipped（2026-12-21 复测）
```

带覆盖率跑全量：`.venv\Scripts\python.exe -m pytest tests -q`（门槛 75%，当前复测 87.51%）。
离线评测：`python -m docqa_ai.eval --suite all --check-baseline`；真模型 56 题集回归需要配置 provider
后运行 `python -m docqa_ai.eval.live` 等命令（见 [VERIFY.md](VERIFY.md)）。

## 许可证

[Apache-2.0](LICENSE)
