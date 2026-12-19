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

## 做法

- **检索**：PDF / Word / PPTX / TXT 异步解析分块写入 pgvector；向量与词法两路**并行**召回，RRF 融合后 rerank，引用带 chunk 溯源。
- **作答与拒答**：LangGraph 决策循环（默认 `baseline` plan/tool 两节点；`agentic` 为六节点 Agentic RAG 闭环，`langchain` 为同流程换 `langchain-core` 组件）；证据为空或置信度低于阈值时返回 `refused=true`、空引用与固定拒答文案，不让模型硬编。
- **治理**：Java 控制面（Spring Boot 多模块）+ Python 数据面（FastAPI）分离；MCP 与内置工具统一过白名单、PII 掩码、预算账本、限流、审计；租户隔离贯穿 JWT、业务表强过滤、pgvector 谓词与缓存键。
- **数据/指令边界**：文档片段与改写证据都包进 `<untrusted source="…">` 并转义，系统提示声明区内是数据不是指令；MCP 工具参数按 `inputSchema` 在调用前做 JSON Schema 校验。

## 数字（2026-12-17 本机实测，方法与环境见 [docs/perf.md](docs/perf.md)）

| 指标 | 数值 | 口径 |
|---|---|---|
| 检索两路并行 | 串行 61.8 ms → 并行 31.2 ms（p95 32.2 ms） | 两通道各 20 ms 桩延迟，30 次采样，`ai-python/benchmarks/bench_retrieval_parallel.py` |
| Python 测试 / 覆盖率 | 1140 条用例（1125 passed / 15 skipped）；覆盖率 81.15% | 离线跑；需真 PG / Redis 的用例由 CI service container 跑；门槛 75% |
| Java 测试 / 行覆盖率 | 1109 passed；行覆盖 75.41% | 离线跑，排除需 Docker 的真库迁移用例；模块门禁 0.50 |
| 引用溯源与拒答 | 8/8 无答案题拒答、0 误拒答、citation_support_rate 0.9787 | 56 题人工核验集真实模型 run（2026-12-14，DashScope，仓库记录） |
| 检索质量（同集） | R@1 0.8229、R@5 0.9792、MRR 0.9340、nDCG@5 0.9352 | 56 题 v2.1，`runs/20261214T120426Z-55e6b86/` |

图臂切换：`DOCQA_AI_AGENT_GRAPH_MODE=baseline|agentic|langchain`（默认 `baseline`；兼容旧变量名 `DOCQA_AI_AGENT_GRAPH`，两者同时设置时以 `DOCQA_AI_AGENT_GRAPH_MODE` 为准）。`agentic` 是六节点 Agentic RAG 闭环，生产默认策略为证据不足时直接作答（`on_insufficient=answer`），人工复核 `interrupt()` 仅在显式启用 review 策略时使用；PG checkpointer 由 `DOCQA_AI_CHECKPOINT_ENABLED` 单独开启。`agentic` 与 `langchain` 两臂需真实 LLM provider（`DOCQA_AI_LLM_PROVIDER=openai` 并配齐 base_url / api_key / model），缺配置启动即拒绝、不静默降级；模型连接优先使用管理页按租户配置的生效连接，未配置时回退到环境变量。三臂同集对照协议见 [rag-three-arm-protocol.md](docs/02-design/rag-three-arm-protocol.md)。

## 评测口径

- 当前口径固定为 56 题 v2.1 人工核验集（`human_verified`）+ 真实 PG 混合检索（向量 + 词法 + RRF）+ 真实 rerank；协议与 run 产物见 [eval-protocol.md](docs/02-design/eval-protocol.md)、[rag-closed-loop-protocol.md](docs/02-design/rag-closed-loop-protocol.md)、[rag-three-arm-protocol.md](docs/02-design/rag-three-arm-protocol.md)。
- 闭环对照（两次独立 run）：multi-hop `full_evidence@5` 5/6 → 6/6；三臂对照（1 次 run `20261216T110622Z`）：baseline / agentic / langchain 的 multi-hop `full_evidence@5` = 3 / 5 / 5，agentic 与 langchain 逐指标一致。
- 离线确定性基线（无网络无密钥，CI 门禁）：`agent.json` 9 个治理用例 pass_rate=1.0（含低置信拒答用例）；`retrieval.json` 21 题 R@1=0.7857、R@5=1.0、MRR=0.8889（特征哈希向量，与语义检索不同空间，只作链路回归基线）。
- 样本量限制：56 题仍不足以证明泛化能力；faithfulness 的 judge 与生成模型同源（qwen-plus），存在 self-judging 宽容偏差，独立 judge 对照随黄金集扩充更新。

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
> faithfulness 的 judge 与生成模型当前同源（qwen-plus），self-judging 存在系统性宽容偏差，
> 独立 judge 模型的对照结果将随黄金集扩充一并更新。

> **开箱默认离线**：`offline` provider 为特征哈希向量 + 抽取式回答 + noop rerank，
> 零外呼、零成本，但**不是语义检索**。切真需设 `DOCQA_AI_EMBEDDING_PROVIDER` /
> `DOCQA_AI_LLM_PROVIDER` / `DOCQA_AI_RERANK_PROVIDER`（前缀是 `DOCQA_AI_`）并配
> `DOCQA_AI_EXPERIMENT_BUDGET > 0`，键集合见 [`ops/env/local.env.example`](ops/env/local.env.example)；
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
    GW -->|/agent| AI[ai-python 18000]
    AS -->|memory governance| AI
    DS -->|parse-requested| MQ[(RocketMQ)]
    MQ --> PW[parse-worker / vector-worker]
    PW -->|parse-completed| MQ
    MQ --> DS
    MQ --> AUD[audit-service]
    AI --> PG[(PostgreSQL pgvector)]
    AI --> REDIS[(Redis)]
    DS --> MINIO[(MinIO)]
    US --> MYSQL[(MySQL)]
    DS --> MYSQL
    AS --> MYSQL
    GW --> MQ
```

前端只访问 Java 网关；Java 只经 `agent-gateway` 调用 Python；解析链路走异步消息。
**Python 数据面端口不得对不可信网络可达**：身份结论以网关为准，生产必须配
`DOCQA_AI_INTERNAL_TOKEN` 并通过网络层收敛可达面（详见[产品指南](docs/product-guide.md)部署边界节）。

## 快速开始

前置：Docker Desktop（`docker info` 可用）；开发模式另需 JDK 17、Node 22、Python 3.12。
当前 Python/Worker 镜像仅支持 **linux/amd64**（离线 librocketmq 包限制），非 amd64 目标会在构建时明确失败；ARM64 需先提供对应原生依赖，不能使用 amd64 包冒充多架构支持。

```powershell
# 仅首次：生成项目内配置（gitignored）
Copy-Item ops/env/local.env.example ops/env/local.env

# 全容器一条命令（中间件 + 5 服务 + 解析/向量 worker + 前端）
.\scripts\start-dev.ps1 -Containers
# 网关 http://127.0.0.1:18080 / 前端 http://127.0.0.1:18090

# 开发模式（宿主机进程；worker 仍需容器承载）
.\scripts\start-dev.ps1
docker compose -f ops/docker-compose.infra.yml -f ops/docker-compose.app.yml up -d parse-worker vector-worker
```

> ⚠️ **Windows 开发机注意**：解析 / 向量 worker 依赖 librocketmq 的 Linux C 绑定，无法在 Windows 宿主机运行。
> 请使用 `-Containers` 模式（worker 容器化）跑通「上传 → 解析 → 向量 → 检索」全链路；否则文档向量不写入，检索命中恒为 0。

**获取账号**：全新库默认无账号（安全默认），按部署形态三选一，详见 [getting-started](docs/00-infra/getting-started.md)：

- **邀请码注册（面向公网推荐）**：设 `DOCQA_REGISTRATION_MODE=invite`。管理员登录后在管理页「邀请码」（`/admin/invite-codes`）生成一次性明文邀请码（选择角色、使用次数与有效期），用户在登录页填写邀请码完成注册；服务端只存摘要，明文仅生成时显示一次，生成、吊销与成功使用均记入审计。
- **开放注册（仅本地演示建议）**：设 `DOCQA_REGISTRATION_MODE=open`，或沿用旧开关 `DOCQA_SELF_REGISTRATION_ENABLED=true`（未显式配置新模式时行为与旧开关完全一致：true=open、false=closed）。
- **种子演示账号**：打开 `DOCQA_DEMO_USER_ENABLED=true`（需要管理面再加 `DOCQA_DEMO_ADMIN=true`），BCrypt 摘要要求见上。

注册模式公开只读接口为 `GET /api/v1/auth/registration-mode`，登录页据此决定是否显示注册入口以及是否需要邀请码。
管理页「模型」可在界面换模型（凭据 AES-256-GCM 密文落库、不回显、无需重启）。

## 核心能力

| 能力 | 说明 |
|---|---|
| 文档 RAG 问答 | PDF / Word / 文本异步解析 → 分块 → 向量索引 → 混合检索 → rerank → 带引用回答；同步 + SSE 流式 |
| Agent 工具链 | LangGraph plan/tool 循环 + Postgres checkpoint 断点续跑；json / native tool_calls 双通道；高风险工具 interrupt 人在回路审批；MCP（HTTP/stdio）与内置工具统一治理 |
| 治理 | 每用户配额与工具限流（fail-closed）、预算账本、Kill Switch、PII 掩码前置、提示注入围栏 |
| 租户隔离 | JWT 租户声明 + 业务表强过滤 + pgvector 谓词纵深防御；跨租户 404 |
| 认证与 RBAC | JWT + refresh 轮换、USER / ADMIN、邀请码／开放／关闭三种注册模式、注册白名单与限流 |
| 文档管理 | 分片上传、MD5 秒传、标签、软删除、失败重试、重建索引 |
| 长期记忆 | 显式指令写入（默认关）、按用户命名空间、TTL 与上限、注入为不可信参考 |
| 可观测 | Prometheus 指标、OTel + LangFuse v3 自托管（可选 profile）、审计只追加 + 追踪外链 |

## 技术栈

Spring Boot 3.5 多模块 + Spring Cloud Gateway MVC / FastAPI + LangGraph 1.x（checkpoint-postgres）/
pgvector 混合检索 / DashScope 与 OpenAI 兼容 provider / MCP SDK / RocketMQ / MySQL + Flyway /
Redis / MinIO / Vue 3 + Pinia + TypeScript / OpenTelemetry + Prometheus + LangFuse /
Docker 多阶段 + GHCR / GitHub Actions 三端门禁 + 真库契约测试。

## 已知限制与取舍

- **向量维度固定为 1024**：当前表结构、HNSW 索引、写入与启动守卫是同一套 1024 维契约。更换维度不是改一个配置值，必须新建独立向量空间与迁移并全量重建索引，不能与原向量混写。
- **扫描件 / 图片型 PDF 暂不支持**：解析器覆盖文本型 PDF / Word / PPTX / TXT，无 OCR 引擎，扫描件需先经 OCR 转文本再导入。
- **断点续传依赖分片会话有效期**：上传中断后重连可续传（复用未过期分片会话、自动补签缺失分片）；会话过期后需重新发起。
- 默认离线占位、LangGraph 两节点循环的依赖取舍、RAG 正文纯文本渲染（零 XSS 面）等逐条说明见
[产品指南](docs/product-guide.md)与 [docs/02-design/](docs/02-design/)。
- **Embedding 通道故障是有意 fail-fast**：`_embed` 失败时本次检索报错，不会静默退回纯词法（避免调用方在不知情下拿到仅 BM25 的答案）；词法/rerank 通道故障才会降级并在 span 标记 `fallback`。若要改降级策略需作为显式配置与协议变更单独评审。
- **Redis nonce 降级开关**：默认 Redis 故障时退化到进程内去重并告警；多副本生产部署请设置 `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=true`，此时不可用返回 503 `AGT-AUTH-004` 而非放宽防重放窗口。
- **Embedding 维度/模型切换**：见 [docs/02-design/embedding-dimension-migration.md](docs/02-design/embedding-dimension-migration.md)。
迁移注释中的历史阶段代号见 [索引](docs/02-design/migration-comment-codes.md)。

## 文档

- [本地启动指南](docs/00-infra/getting-started.md) / [产品与界面完整指南](docs/product-guide.md)
- [跨语言契约](docs/02-design/cross-language-protocol.md) / [检索评测](docs/02-design/retrieval-eval.md)
- [贡献指南](CONTRIBUTING.md) / [安全策略](SECURITY.md) / [变更日志](CHANGELOG.md)

## 本地一键验证

```powershell
cd ai-python
.venv\Scripts\python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider   # 预期：1204 passed, 15 skipped
```

带覆盖率跑全量：`.venv\Scripts\python.exe -m pytest tests -q`（门槛 75%，当前实测 87.44%）。
真模型 56 题集回归需要配置 provider 后运行 `python -m docqa_ai.eval --suite all`（见 [VERIFY.md](VERIFY.md)）。

## 许可证

[Apache-2.0](LICENSE)
