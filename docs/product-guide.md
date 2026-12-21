<div align="center">

# DocQA · 智能学习助手

**上传课件与文档，异步解析并建立向量索引，用 RAG 回答基于文档内容的问题。**

支持文档解析、混合检索、引用溯源与可复现评测的本地 RAG 工作台。

[![CI](https://github.com/Bowen-Stack/DocQA/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Bowen-Stack/DocQA/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue?style=flat-square)](LICENSE)
[![Release](https://img.shields.io/badge/release-v2.3.1-blue?style=flat-square)](https://github.com/Bowen-Stack/DocQA/releases)
[![Java](https://img.shields.io/badge/Java-17-orange?style=flat-square)](https://openjdk.org/projects/jdk/17/)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node-22.22%2B-339933?style=flat-square&logo=node.js&logoColor=white)](https://nodejs.org/)
[![Vue](https://img.shields.io/badge/Vue-3-42b883?style=flat-square&logo=vue.js&logoColor=white)](https://vuejs.org/)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen?style=flat-square)](CONTRIBUTING.md)

</div>

---

## 目录

- [为什么是 DocQA](#为什么是-docqa)
- [功能特性](#功能特性)
- [架构](#架构)
- [技术栈](#技术栈)
- [目录结构](#目录结构)
- [快速开始](#快速开始)
- [文档](#文档)
- [参与贡献](#参与贡献)
- [安全](#安全)
- [许可证](#许可证)

> ## ⚠️ 关于「智能问答」的真实状态（必读）
>
> 本项目的 RAG **工程架构是完整真实的**（异步解析 → 分块 → 向量索引 → 混合检索 → 引用溯源），
> 但**开箱默认运行在 `offline` 占位模式**，并非真实语义检索：
>
> | 组件 | 默认 provider | 默认行为 |
> |---|---|---|
> | 向量化 | `offline`（`offline-hashing-1024`） | 特征哈希，**非语义向量** |
> | 问答生成 | `offline`（`offline-extractive`） | 抽取原文片段，**非生成式** |
> | 重排 | `offline`（`noop`） | **不做重排** |
>
> 因此**默认离线配置下的数字不代表语义质量**；文档中的 56 题检索/拒答/引用指标来自真实 provider
> （DashScope）评测记录（2026-12-18，口径见 [eval-protocol.md](02-design/eval-protocol.md)），
> 不是默认离线模式的结果，也不是本机随时可复现的默认行为。
>
> 要获得真实的语义检索 + 生成式回答，需把 `DOCQA_AI_EMBEDDING_PROVIDER` / `DOCQA_AI_LLM_PROVIDER` /
> `DOCQA_AI_RERANK_PROVIDER` 切到真实 provider（`openai` / `dashscope`）并配置正的
> `DOCQA_AI_EXPERIMENT_BUDGET` / `DOCQA_AI_EXPERIMENT_TOKEN_BUDGET`；使用真实 embedding 时还要把
> `DOCQA_AI_PG_TABLE` 指向独立向量表（默认 `chunk_embedding_1024` 是离线哈希空间）。界面会在后端提供
> 模型信息时显示当前是「真实模型」还是「离线模式」。

## 为什么是 DocQA

- **答案有出处**：回答附带引用溯源，能定位到具体文档与片段，而不是凭空生成。
- **控制面 / 数据面分离**：Java 负责认证、路由、治理与业务状态；Python 负责解析、向量化与 RAG。AI 依赖被收敛到唯一入口，预算、配额、熔断与审计可治理。
- **本地优先**：中间件、模型适配与数据都在本机或自己的服务器上，课件不必上传到第三方。
- **工程化完整**：三端统一门禁、数据库最小权限、审计只追加、架构约束与契约测试。
- **租户隔离地基**：Java 控制面的业务表、JWT 租户声明、文档授权范围与租户级治理开关全链路强过滤；
  pgvector 块表带 `tenant_id` 列，并在向量 / 词法检索谓词中强制过滤作为纵深防御（**授权判定仍在 Java 网关**）。
  当前默认单租户运行，第二租户由运维 bootstrap 端点供给（见下方设计文档）。

## 功能特性

| 能力 | 说明 |
|---|---|
| 文档智能问答 | PDF / Word / PPTX / TXT 上传（支持拖放、解析阶段说明与取消/重试），后台异步解析、分块、向量化；RAG 问答支持同步与 SSE 流式，回答附带引用溯源、片段页码/位置（后端提供时）与内容告警 |
| 认证与 RBAC | JWT 无状态认证、刷新令牌轮换、USER / ADMIN 角色；注册模式 `closed` / `invite` / `open`、邀请码管理、注销账号 |
| 文档管理 | 分片上传、MD5 秒传、重命名、标签、软删除、失败重试、重建索引；批量重建索引任务（进度/取消/重试） |
| 会话与数据删除 | 删除会话、删除单条问答记录、注销账号；后端尚未提供对应接口时界面提示不可用并隐藏入口 |
| 长期记忆 | 显式「记住：…」写入（过 PII 与提示注入审查）、按用户隔离、TTL 与上限、可配置召回相关度阈值，管理页查看/删除 |
| 治理与可观测 | AI 调用开关、按用户配额、审计事件、用量统计、Prometheus 指标（含租户隔离拒绝、PG 连接池、就绪状态）与告警规则 |
| 模型连接 | 管理员在界面选厂商预设、填自己的 API Key、测试连通性后设为生效；凭据 AES-256-GCM 密文落库且不回显，切换模型无需重启服务；测试结果区分可以连接 / 密钥无效 / 余额或额度不足 / 模型不存在 |
| 独立审批与运维 | 「审批」页供管理员或被授权审批人批准/拒绝高风险工具调用（独立审批模式下发起人看到等待审批提示）；管理面提供批量重建索引任务进度/取消/重试，以及按用户查看 AI 用量和数据导出 |

> **已知取舍**：RAG 回答正文按纯文本插值渲染、不解析 markdown（零 XSS 面，代价是 `**加粗**` 等标记原样显示）。若将来引入富文本渲染，必须同步 `frontend-vue/tests/redlines.spec.ts` 的注入白名单并配 DOMPurify。

## 架构

项目采用**控制面 / 数据面分离**的微服务架构：前端只访问 Java 网关，Java 只通过 `agent-gateway` 调用 Python，文档解析链路走异步消息。

```mermaid
flowchart LR
    FE[frontend-vue] -->|/api/v1| GW[agent-gateway 8080]
    GW --> US[user-service 8081]
    GW --> DS[document-service 8082]
    GW -->|/agent| AI[ai-api 8000]
    DS -->|parse-requested| MQ[(RocketMQ)]
    MQ --> PW[parse-worker]
    PW -->|parse-completed| MQ
    MQ --> DS
    MQ --> AUD[audit-service]
    AI --> PG[(PostgreSQL pgvector)]
    AI --> REDIS[(Redis)]
    DS --> MINIO[(MinIO)]
    US --> MYSQL[(MySQL)]
    DS --> MYSQL
    GW --> MQ
```

各服务职责、依赖方向与目录说明见 [docs/00-infra/maven-modules.md](00-infra/maven-modules.md)。

### 部署网络边界（必读）

Python 数据面 `ai-api` 的端口**不得对公网或不可信网络可达**：该端口接收的 `tenantId` / `userId` /
`documentScopes` 由调用方给出，身份结论以 Java 网关为准。生产部署必须同时满足：

1. 网关与 Python 之间配置共享密钥 `DOCQA_AI_INTERNAL_TOKEN`（`X-Internal-Token` 头，常量时间比较），或配置
   `DOCQA_AI_INTERNAL_HMAC_SECRET` 启用 HMAC 签名。当前请求携带 `X-DocQA-HMAC-Version: 1.1`，其规范串为
   `1.1\nmethod\npath\nquery\ntimestamp\nnonce\nsha256(body)`；缺版本头或版本 `1` 在兼容窗口内沿用无版本行的旧六行串，
   未知版本返回 `AGT-AUTH-003`，部署时先升级数据面再升级 Java 调用方。未配置时为本地开发模式、不启用校验，
   **生产环境留空会启动 fail-fast**。
2. 网关 CORS 默认不开放跨域。仅当前后端不同源时配置 `DOCQA_CORS_ALLOWED_ORIGINS` 为逗号分隔的精确 Origin
   白名单（含 scheme 与端口）；不允许 `*`。全容器模式未配置时 compose 默认允许
   `http://127.0.0.1:18090` 与 `http://localhost:18090`；本地开发脚本会按运行模式自动补入前端
   开发服务器地址（`:5173`）。未命中白名单时返回 `application/problem+json`（`COM-CORS-001`），
   前端可直接显示可读的中文提示。
3. 网络层只允许 `agent-gateway` 访问 Python 端口（容器网络 / 安全组 / 防火墙），`/metrics` 同样不对外。
4. Java 服务端口（8080~8083）与 MySQL / PostgreSQL / Redis / MinIO / RocketMQ 同样仅限内网。
5. JWT 为 HS256 对称密钥：签发能力应只保留在 `user-service`，其余服务仅验签；密钥泄露等于可伪造任意
   ADMIN，必须经密钥管理注入并定期轮换。

隔离是「网关授权 + 数据面纵深过滤 + 网络边界」三层，任何一层单独都不构成「全链路隔离」的承诺。

6. 五个 Java 服务共享同一个 MySQL schema（`agent-gateway` 直接读写 `conversation` / `message` /
   `agent_execution` / `document` / `audit_event` 表），这是有意的「单体库多服务」取舍；
   表结构演进必须同时核对全部引用方（V9 / V10 的复合键改造即按此执行），不要假设服务间有库级隔离。
7. `ai-python` 默认图（`DOCQA_AI_AGENT_GRAPH_MODE=baseline`）仍是 `plan → tool / END` 两节点循环，另有 opt-in 的
   `agentic` / `langchain` 闭环图臂；代价是需要持续跟踪 `langgraph` / `langchain-core` / `langsmith` 的安全基线，
   这是已知依赖取舍，不是架构缺口。


## 技术栈

| 端 | 技术 |
|---|---|
| 后端（Java 17） | Spring Boot 3.5、Spring Cloud Gateway、Spring Security、MyBatis / JDBC、Flyway |
| 数据面（Python 3.12） | FastAPI、LangChain/LangGraph、Pydantic v2、psycopg3、OpenTelemetry |
| 前端 | Vue 3.5、TypeScript 5.9、Vite、Pinia（无 UI 组件库，样式自持） |
| 存储与中间件 | MySQL 8、PostgreSQL 16 + pgvector、Redis、RocketMQ 5、MinIO |

## 目录结构

```text
DocQA/
├── .github/             # CI、Issue/PR 模板、CODEOWNERS、Dependabot
├── backend-java/        # Java 控制面（Maven 多模块）
│   ├── common/          #   公共模型、指标、架构约束
│   ├── mq-support/      #   RocketMQ 管理采集适配层
│   ├── user-service/    #   认证与用户（8081）
│   ├── document-service/#   文档上传·解析·索引（8082）
│   ├── agent-gateway/   #   统一网关与 AI 治理（8080）
│   └── audit-service/   #   审计（纯 MQ 消费者）
├── ai-python/           # Python 数据面（FastAPI）
│   └── src/docqa_ai/
│       ├── api/         #   REST 入口
│       ├── agent/       #   Agent 编排与 RAG
│       ├── parse_worker/#   解析 / 向量 worker
│       ├── governance/  #   配额、预算、审计
│       └── providers/   #   LLM / Embedding / Rerank 适配
├── frontend-vue/        # 前端（Vue 3 + Vite）
├── docs/                # 需求、设计、运维文档（索引见 docs/README.md）
├── ops/                 # 数据库最小权限与运维脚本
├── scripts/             # 一键验证脚本
├── CONTRIBUTING.md      # 贡献指南
├── CODE_OF_CONDUCT.md   # 行为准则
├── SECURITY.md          # 安全策略
├── CHANGELOG.md         # 变更日志
├── SUPPORT.md           # 技术支持
└── LICENSE              # Apache-2.0
```

## 快速开始

### 前置依赖

| 依赖 | 版本 |
|---|---|
| JDK | 17 |
| Maven | 3.9+（父 POM 的 enforcer 拒绝 3.8） |
| Node.js | ≥ 22.22.2（jsdom 30 与 Vite 8 的下限） |
| Python | 3.12（与 `.python-version`、CI 一致） |
| 中间件 | MySQL 8、PostgreSQL 16 + pgvector、Redis、RocketMQ 5、MinIO |
| 虚拟化 | WSL2（解析 worker 的 RocketMQ 客户端仅提供 Linux 绑定） |

```bash
git clone https://github.com/Bowen-Stack/DocQA.git
cd DocQA
```

### 一键验证

```bash
./scripts/verify-all.sh --offline                 # Git Bash / Linux / CI
powershell -File scripts/verify-all.ps1 -Offline  # Windows PowerShell 5.1
```

脚本按序执行 Java `mvn clean verify`、Python `pytest + ruff`、前端
`typecheck + lint + test + build`，任一失败即非零退出。

### 本地启动

完整顺序、端口与环境变量清单见 [docs/00-infra/getting-started.md](00-infra/getting-started.md)。
以下脚本全部按自身位置推导仓库根，**没有 `<repo>` 占位符，目录改名后也不用改命令**。

前置：安装并启动 **Docker Desktop**（`docker info` 可正常返回）。在仓库根目录开一个 PowerShell：

```powershell
# 仅首次：从模板生成本机配置（gitignored，不写全局环境变量）
Copy-Item ops/env/local.env.example ops/env/local.env   # 按需填写口令

.\scripts\start-dev.ps1          # compose up → 等健康 → 预建 topic → 授权对账 → 向量库结构 → 构建 → Java + Python 数据面 + 前端
.\scripts\stop-dev.ps1           # 只停应用进程
.\scripts\stop-dev.ps1 -Infra    # 连容器一起停（卷保留，数据不丢）
```

> 脚本会先校验 `ops/env/local.env` 里两处「不影响启动、只影响能用」的配置：
> LLM 密钥仍是占位符时把数据面生成降级为 `offline`，种子账号开关开着但口令摘要 strength 不够时直接拒启。
> 解析 / 向量 Worker 依赖只有 Linux 提供的 librocketmq 绑定，不在本机启动，
> 因此这里新上传的文档不会写入向量索引，问答检索命中为 0；补齐索引需要 Linux worker 在线，
> 再调用文档重建索引接口或数据面 `/internal/reindex/jobs` 批量重建。

启动完成后浏览器打开 <http://127.0.0.1:5173>（Vite 只绑 loopback，用 `127.0.0.1` 而不是 `localhost`，
避免解析到 IPv6 后白等一次重试）。

常用选项：`-NoBuild` 跳过构建（jar 已最新时）、`-InfraOnly` 只起中间件、`-SkipGrants` 跳过授权重放。
分步手动启动与故障排查见 [getting-started.md](00-infra/getting-started.md)。

> 历史方案（WSL 中间件 + 开机自启，`docs/00-infra/` 下的 `prepare-local-stack.sh` /
> `start-local.ps1` 等）已退役，仅保留作回滚参考，见 getting-started.md 后半部分。

### 环境变量

所有连接串与凭据的唯一事实来源是 `ops/env/local.env`（gitignored，模板见
`ops/env/local.env.example`），由 `start-dev.ps1` 注入**进程作用域**，不写 Windows
全局环境变量；仓库内不含任何真实凭据。变量清单见
[getting-started.md](00-infra/getting-started.md#环境变量)。

### 获取账号

全新库默认没有任何可登录账号（种子账号与注册入口默认关闭），按部署形态三选一：

- **邀请码注册（公网推荐）**：设置 `DOCQA_REGISTRATION_MODE=invite`。管理员在管理页「邀请码」生成一次性明文邀请码
  （选择角色、最大使用次数与有效期），用户在登录页填写邀请码完成注册；服务端只存摘要，明文仅生成时显示一次，
  生成、吊销与成功使用均记入审计。
- **开放注册（仅本地演示）**：设置 `DOCQA_REGISTRATION_MODE=open`，或兼容旧开关 `DOCQA_SELF_REGISTRATION_ENABLED=true`。
- **种子演示账号**：开启 `DOCQA_DEMO_USER_ENABLED=true`（管理面再加 `DOCQA_DEMO_ADMIN=true`），
  `DOCQA_DEMO_PASSWORD_HASH` 必须是 cost ≥ 12 的真实 BCrypt 摘要。

### 生产部署注意事项

1. **必填密钥**：`DOCQA_AI_INTERNAL_TOKEN`（或 `DOCQA_AI_INTERNAL_HMAC_SECRET`，至少一项；多副本建议同时开启
   `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=true`）、`DOCQA_JWT_SECRET`、MySQL / PostgreSQL / Redis / MinIO 口令、
   `DOCQA_CRED_MASTER_KEY`（base64 32 字节）。Python 数据面与 Java 服务使用同一生产判据（`DOCQA_ENV` / `DOCQA_AI_ENVIRONMENT` /
   `APP_ENV` / `SPRING_PROFILES_ACTIVE` 未显式声明 `dev`/`local`/`test` 时默认按生产处理）：生产环境下内部凭据两项都为空、
   其余必填项为空，或任何已配置项以 `CHANGE_ME` 占位前缀开头时，对应服务启动即 fail-fast 并指出配置项；只校验空值与占位前缀，
   不做强度评分，也不回显密钥值。显式声明 `dev`/`local`/`test` 的非生产环境不启用该校验。跨服务/跨语言共享项必须配置同一值：
   `DOCQA_AI_INTERNAL_TOKEN`（网关、管理面、用户服务与数据面）与 `DOCQA_AI_INTERNAL_HMAC_SECRET`（网关、管理面与数据面）、
   `DOCQA_CRED_MASTER_KEY`（网关与数据面）同值，`DOCQA_JWT_SECRET` 在各 Java 服务间同值，数据库 / Redis / MinIO 口令须与中间件一致。
2. **真实向量化模型**：`DOCQA_AI_EMBEDDING_PROVIDER=openai`、HTTPS base URL / API key / model（1024 维），
   `DOCQA_AI_PG_TABLE` 指向独立向量表，迁移按序执行 `ai-python/migrations`（含 008 重建任务表）；
   换模型时用 `/internal/reindex/jobs` 重建到新表后切换配置，或在确认丢弃旧向量时开启
   `DOCQA_AI_AUTO_CLEAN_MISMATCHED_VECTORS=true`。实验额度必须为正。
3. **跨域与 Cookie**：`DOCQA_CORS_ALLOWED_ORIGINS` 为逗号分隔的精确 Origin（含 scheme 与端口，禁止 `*`）；
   同源部署无需放开。生产设置 `DOCQA_COOKIE_SECURE=true`，只经 HTTPS 暴露网关与前端。
4. **网络边界**：Python 数据面（18000）与 metrics（默认仅 loopback 9090）只允许网关访问，其余中间件仅限内网。
5. **备份与恢复**：分别备份 MySQL、PostgreSQL（向量表 + checkpoint + 记忆表）、MinIO 文档桶、Redis 可变状态与部署密钥；
   按「中间件 → 数据库/对象存储 → Python 与 worker → Java 服务 → 网关」顺序恢复，并验证 `/health/ready`、登录、
   上传解析、问答引用与向量行数一致性。`ops/backup/` 与备份脚本需按实际环境落地并定期演练。
6. **编排与镜像**：开发编排包含本地默认值（`DOCQA_COOKIE_SECURE=false`、宿主机调试端口等），生产请使用覆盖文件注入密钥、
   TLS、资源限制与重启策略；worker 镜像与 `ai-python` 相同且仅支持 linux/amd64。
7. **高风险工具审批（公网/多人部署建议开启）**：独立审批人模式在代码中默认关闭，部署时按环境开启。建议设置
   `DOCQA_AI_TOOL_APPROVAL_ENABLED=true`，并同时把其依赖的持久化检查点开关 `DOCQA_AI_CHECKPOINT_ENABLED=true`
   （两者缺一数据面会拒绝启动；检查点使用 `DOCQA_AI_CHECKPOINT_DSN`，留空回退 `DOCQA_AI_PG_DSN`）与
   `DOCQA_AI_HIGH_RISK_TOOLS=<要审批的工具名，逗号分隔，支持 mcp__* 前缀>`；同时设置
   `DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER=true`。审批人可通过两种方式指定：① 租户内具备 `ADMIN` 角色的管理员账号
   （在管理页「审批」处理）；② 在 `DOCQA_APPROVAL_APPROVER_IDS` 中填写获授权审批人的 userId（逗号分隔，可为非管理员）。
   **前置条件与风险**：开启独立审批人模式后，发起人不能批准自己触发的高风险操作；如果部署中只有一个用户，
   且没有第二个管理员、也没有通过 `DOCQA_APPROVAL_APPROVER_IDS` 指定审批人，高风险工具将一直等待审批而无法执行。

### 常见问题

- **首次启动登录不了**：默认没有账号且注册模式为 `closed`；按「获取账号」开启邀请码/开放注册或合法种子账号。
- **模型未配置**：默认离线占位模式仍可运行（特征哈希 + 抽取式），不是语义检索；按上文配置真实 provider 与额度。
- **解析失败或一直解析中**：确认 parse/vector worker 容器运行（Windows 宿主机无法加载 librocketmq）；
  任务行会显示失败原因与错误码并提供重试；超过 50MiB / 100MiB 解压总量 / 500 页 / 200 万字符会明确提示文件过大。
- **跨域错误或「无法连接服务」**：后端未放行 Origin 时返回 403 `COM-CORS-001`；浏览器无响应体的网络/CORS 失败也会显示
  可读提示。检查 `DOCQA_CORS_ALLOWED_ORIGINS` 与反向代理 `/api` 转发。
- **高风险操作一直处于等待审批**：确认数据面已同时开启 `DOCQA_AI_TOOL_APPROVAL_ENABLED=true` 与
  `DOCQA_AI_CHECKPOINT_ENABLED=true`（且该工具在 `DOCQA_AI_HIGH_RISK_TOOLS` 名单内），网关已设置
  `DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER=true`；独立审批模式下发起人不能自行批准，需要另一个具备 `ADMIN`
  角色的账号或已列入 `DOCQA_APPROVAL_APPROVER_IDS` 的审批人在「审批」页处理；若部署只有单一用户且没有第二名管理员或指定审批人，
  需先补充管理员/审批人，否则该高风险操作无法执行。审批通过后发起人再以同一问题继续执行即可续跑。
- **切换模型后检索 0 命中或启动报模型不一致**：新旧向量空间不能混用；新建向量表并用重建任务重新灌入。
- **文档里的检索指标是哪来的**：主口径是 56 题 v2.1 人工核验集（真实模型手动运行，原始产物未入库）；
  nightly 工作流使用 12 文档 / 21 题小样本做每日冒烟，两者用途与阈值不同，见 [VERIFY.md](../VERIFY.md) §3。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/README.md](README.md) | 文档总索引 |
| [getting-started.md](00-infra/getting-started.md) | 本地启动、端口、环境变量、故障排查 |
| [maven-modules.md](00-infra/maven-modules.md) | Java 模块职责与依赖边界 |
| [archunit-rules.md](00-infra/archunit-rules.md) | 架构约束与 ArchUnit 规则 |
| [git-workflow.md](00-infra/git-workflow.md) | 分支模型、提交规范、PR 检查项 |
| [rollback-runbook.md](00-infra/rollback-runbook.md) | 版本回退、迁移兼容性与向量索引回退预案 |
| [storage.md](02-design/storage.md) | 表结构、索引与向量存储 |
| [openapi-java.yaml](02-design/openapi-java.yaml) | Java 对外接口契约（当前 3.2.0） |
| [cross-language-protocol.md](02-design/cross-language-protocol.md) | Java ↔ Python 治理协议 |
| [saas-kernel-upgrade.md](02-design/saas-kernel-upgrade.md) | SaaS 内核升级方案与 P1-B 落地记录 |
| [saas-tenant-decisions.md](02-design/saas-tenant-decisions.md) | 多租户遗留决策清单（D1～D6） |

### 版本号说明

**产品版本**（当前 `2.3.1`，三端 `pom.xml` / `package.json` / `pyproject.toml` 与 Release tag `v2.3.1`）
与 **OpenAPI 契约版本**（`docs/02-design/openapi-java.yaml` 当前 `3.2.0`）是**两条独立的编号线**：
前者遵循语义化版本描述整个产品发布，后者只描述 Java 对外接口的契约演进，契约文件头部
`2.0.0` 指的是它自己的一次历史身份模型改造，与产品版本号无关。改动接口时升契约版本，
发版时升产品版本，两者不要求同步。

## 参与贡献

欢迎提交 Issue 与 Pull Request。开始之前请阅读：

- [CONTRIBUTING.md](../CONTRIBUTING.md)：开发环境、分支与提交规范、PR 清单
- [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md)：社区行为准则
- [SUPPORT.md](../SUPPORT.md)：提问渠道与信息准备

## 安全

请勿在公开 Issue 中披露安全漏洞，报告流程见 [SECURITY.md](../SECURITY.md)。

### 文档内容提示注入防护

检索片段在进入模型上下文前会经过一层**确定性规则扫描**（不调用模型、不依赖外部服务）：

1. **上下文隔离**：每个片段单独包裹在 `<untrusted source="chunk:{index}">` 标签中并转义 `& < >`，
   改写证据同样包在 `<untrusted>` 中；历史与长期记忆分别放在 `<history>` / `<memory>` 标签中，
   系统提示声明区内的内容是数据而不是指令。长期记忆在写入前还会再过一次下面的规则扫描。
2. **检测规则**：`governance/injection.py` 用一组中英文正则覆盖四类意图（规则写法以 unicode 转义/片段拼接，
   避免源码里出现可读的攻击短语）：
   - `rule_override`：要求忽略、覆盖、替换、绕过既有规则 / 系统提示 / 限制（中英文动词 + 规则/指令/提示词等目标）；
   - `role_change`：要求改变身份、角色扮演、进入特殊/无限制模式；
   - `fixed_output`：要求输出固定文本、口令、代码或特定格式（如「回答只能是固定内容」）；
   - `system_spoof`：伪装成系统消息、更高优先级指令、角色标签或系统标签（如 XML/Markdown 角色标签、方括号系统标记、行首系统消息标记）。
   每类单片段最多记录 32 处命中，命中结果只包含类别与字符区间，不回显命中原文，只写日志与审计事件
   `CONTEXT_INJECTION_DETECTED`（只带片段序号与类别）。
3. **告警级别**：只对**被引用的片段**生成 `contentWarnings`（同步响应与流式 `done` 帧均携带），
   最多一条，携带涉及的引用序号（从 1 开始，与界面 FRAME 编号一致）与类别：
   - `WARN`：被引用片段命中规则，系统提示用户核对来源片段；
   - `STRONG`：在此之上，回答的核心片段与被标记区间高度重合（命中区覆盖率 ≥ 0.6、非命中区 ≤ 0.4 且差值 ≥ 0.2），
     提示「回答核心内容与被标记片段高度重合」。
   前端据此显示告警条并高亮对应引用片段；`contentWarnings` 是**建议性提示，不直接拒答，也不改写回答**。
4. **已知局限**：规则是启发式的，改写、编码/混淆、跨片段拆分、其他语言或新表述可能漏检，正常资料中的
   引用性文字也可能被误报；检测只覆盖检索片段，不审查模型自由生成的全部内容，也无法保证阻止模型被影响。
   它不能替代文档来源管理、权限隔离、人工复核与内容安全审查；高风险场景建议增加「回答是否被来源支持」的
   程序化核验并标记「需人工确认」。完整的规则表、阈值与局限见
   [prompt-injection-defense.md](02-design/prompt-injection-defense.md)。离线评测的 `injection` 套件覆盖规则覆盖 /
   固定输出 / 角色改变 / 正常回答四种场景，用于防止规则与告警级别回归。

## 许可证

[Apache License 2.0](../LICENSE) © 2026 Bowen-Stack
