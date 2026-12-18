# 本地验证记录（DocQA）

> 最近更新：2026-12-18（GMT+8）
> 环境：Windows 11 / Python 3.14（`ai-python/.venv`）/ JDK 17 / Maven 3.9.16 / Node 22 / Docker 29.8.0

本文件记录本机实际执行过的命令与结果，以及未执行项与常见故障排查。所有数字均为本机实测。

## 1. 结果总览

| 范围 | 命令 | 结果 |
|---|---|---|
| Python 全量测试 | `cd ai-python && .venv/Scripts/python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider` | 1204 passed, 15 skipped（约 30s） |
| Python 覆盖率 | `.venv/Scripts/python.exe -m pytest tests -q` | 87.44%（门槛 75%） |
| 离线评测 + 基线门禁 | `python -m docqa_ai.eval --suite all --check-baseline` | 通过（exit 0，retrieval + agent 9/9 用例全过） |
| 真模型检索评测 | `python -m docqa_ai.eval.live --gate`（真 PG + text-embedding-v3 + gte-rerank-v2） | gate 通过；48 正例 + 8 负例：R@1 0.8229 / R@5 0.9792 / MRR 0.934 / nDCG@5 0.9352，p50 399.7ms |
| 56 题闭环回归 | `python -m docqa_ai.eval.closed_loop --no-seed`（+ qwen-plus） | baseline：false_refusal 0/48，R@5 0.9792，full@5 46/48；闭环：false_refusal 0/48，full@5 47/48（multi_hop 5→6）；`decision keep=True, regressions=[]` |
| 三臂对照（baseline / agentic / langchain） | `python -m docqa_ai.eval.three_arm_eval` | R@5 0.9792 / 0.9896 / 0.9896；full@5 46 / 47 / 47；multi_hop full@5 5 / 6 / 6；false_refusal 0 / 0 / 0；`keep_langchain=True, regressions=[]` |
| Java 全量测试（8 模块） | `cd backend-java && mvn -o test` | BUILD SUCCESS，1152 tests，0 failures / 0 errors / 0 skipped（2m21s） |
| 前端单元测试 | `cd frontend-vue && npm run test` | 49 files / 595 tests passed（65.3s） |
| 前端 E2E | `cd frontend-vue && npx playwright test` | 2 passed（7.7s） |
| Docker Compose 全栈（含 parse/vector worker） | `scripts/start-dev.ps1 -Containers -NoBuild` | 15 容器；应用层 9 容器全部 healthy，exit 0，约 2 分钟；workers 日志 `Worker consumer started` |
| Python 静态检查 | `cd ai-python && .venv/Scripts/python.exe -m ruff check src tests` | All checks passed |

真模型评测原始记录：`ai-python/src/docqa_ai/eval/runs/20261218T092838Z-7df7853/`（检索）、
`20261218T093702Z-7df7853/`（56 题闭环）、`20261218T101131Z-7df7853/`（三臂）；
三臂细节与边界见 `docs/02-design/rag-three-arm-protocol.md` §9.4。

## 2. 主要改动与对应回归测试

- **词法证据置信度**：`rag/service.py` 新增 `lexical_evidence_confidence`（查询短语覆盖率 × 名次衰减），`RetrievedChunk.confidence` / `ContextBlock.confidence` 与 `score` 解耦；`agent/service.py` 的置信度取被引用块的证据置信度；新增混合检索与 Agent 不拒答用例，旧有「覆盖率 0 仍拒答」用例保留。真模型 56 题回归：误拒答 0/48 → 0/48。
- **鉴权与输出口径**：HMAC 中间件流式限长读取，超 256KB 立即 413；`AGENT_COMPLETED.topScore` 改用 `max(block.score)`；新增 `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED`（Redis nonce 不可用时返回 503 `AGT-AUTH-004`，默认关闭）。
- **评测脚本 Windows 兼容**：`eval/live.py` 的 `main()` 在 Windows 默认 ProactorEventLoop 下 psycopg 异步连接报错，新增 `_run_async` 走 SelectorEventLoop（与 `closed_loop` 一致）。
- **模块拆分**：`agent/service.py` 的响应装配拆至 `agent/response.py`；`api/main.py` 的组合根工厂拆至 `api/wiring.py`（`main` 保留 `build_*` 重导出）。
- **部署修复**：`admin-service/pom.xml` 补 `spring-boot-maven-plugin` 的 `repackage`（此前 jar 无 `Main-Class`，容器报 `no main manifest attribute`）；compose 镜像名 `ghcr.io/Bowen-Stack/...` 改小写；`scripts/start-dev.ps1` 的授权缺口对账排除退役表 `reminder / reminder_trigger`（与 `apply-least-privilege.ps1` 对齐）。

## 3. 本地最小验证步骤

```powershell
cd ai-python
.venv\Scripts\python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider   # 1204 passed, 15 skipped
.venv\Scripts\python.exe -m pytest tests -q                                     # 带覆盖率（门槛 75%）
.venv\Scripts\python.exe -m docqa_ai.eval --suite all --check-baseline
.venv\Scripts\python.exe -m ruff check src tests

cd ..\frontend-vue
npm run test        # 595 passed
npx playwright test # 2 passed
```

Docker 全栈：`scripts/start-dev.ps1 -Containers -NoBuild`；网关 `http://127.0.0.1:18080/actuator/health` → 200，
前端 `http://127.0.0.1:18090/` → 200。

真模型评测（需要 `DASHSCOPE_API_KEY` 与一个 pgvector PG，见 `docs/02-design/rag-closed-loop-protocol.md`）：

```powershell
$env:DOCQA_EVAL_PG_DSN='postgresql://docqa:<pw>@127.0.0.1:<port>/docqa_vec'
$env:DOCQA_EVAL_EMBEDDING='openai'; $env:DOCQA_EMBEDDING_BASE_URL='https://dashscope.aliyuncs.com/compatible-mode/v1'
$env:DOCQA_EMBEDDING_API_KEY=$env:DASHSCOPE_API_KEY; $env:DOCQA_EMBEDDING_MODEL='text-embedding-v3'
$env:DOCQA_EVAL_RERANK='openai'; $env:DOCQA_RERANK_BASE_URL='https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank'
$env:DOCQA_RERANK_API_KEY=$env:DASHSCOPE_API_KEY; $env:DOCQA_RERANK_MODEL='gte-rerank-v2'
$env:DOCQA_ANSWER_API_KEY=$env:DASHSCOPE_API_KEY; $env:DOCQA_ANSWER_MODEL='qwen-plus'
.venv\Scripts\python.exe -m docqa_ai.eval.live --gate
.venv\Scripts\python.exe -m docqa_ai.eval.closed_loop --no-seed
.venv\Scripts\python.exe -m docqa_ai.eval.three_arm_eval
```

## 4. 常见故障排查

- **数据面 401 `AGT-AUTH-001/002`**：网关与数据面 `DOCQA_AI_INTERNAL_TOKEN` / HMAC secret 不一致；数据面默认拒绝非 `/health*` 的无凭据请求。
- **非 loopback 启动失败**：防裸奔守卫要求配置内部凭据，或显式 `DOCQA_AI_ALLOW_ANONYMOUS_API=true`。
- **`Settings.environment` 校验报错**：`DOCQA_ENV` / `DOCQA_AI_ENVIRONMENT` 只接受 `dev` / `test` / `prod`，写 `local` 会在启动期失败；本地联调用 `dev`。
- **Compose 报镜像名非法**：镜像名必须小写（`ghcr.io/bowen-stack/...`）。
- **admin-service 报 `no main manifest attribute`**：`mvn -o -pl admin-service -am -DskipTests package` 需产出 fat jar（pom 已补 repackage 配置）。
- **`start-dev.ps1` 报「未授给 ss_app 的表：reminder, reminder_trigger」**：这两张表为退役表，模板刻意不授权；脚本缺口 SQL 已排除它们。
- **空库启动时 Java 服务 `Access denied for user 'ss_app'`**：首次 grant 时表尚未由 Flyway 建出；先让迁移跑一次（或重启脚本重放授权）即可。
- **检索始终 0 命中**：离线哈希向量与真模型向量不在同一空间，切真 provider 后需重建索引；worker 容器为 linux/amd64。
- **检索报 `RETRIEVAL-VECTOR-NOT-CONFIGURED-001`**：未配置 `DOCQA_AI_EMBEDDING_*` 时不能使用 vector/hybrid 模式。
- **开启 fail-closed 后 Redis 抖动出现 503 `AGT-AUTH-004`**：预期行为（防重放优先）；恢复 Redis 即恢复，或临时 `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=false`（仅单实例/开发）。
- **Windows 跑 `docqa_ai.eval.live` 报 `Psycopg cannot use the 'ProactorEventLoop'`**：用 `python -m docqa_ai.eval.live`（已走 SelectorEventLoop）；自定义脚本直接用 `asyncio.run` 仍需 `loop_factory=asyncio.SelectorEventLoop`。

## 5. 未在本机执行

- 未在 UI 走完「上传文档 → parse → vector → 问答」完整数据流（已确认 parse/vector worker 容器 healthy 且 MQ 消费者启动）。
- 未从源码重新 `docker compose build`（使用本机已有 2.2.0 镜像；admin-service 镜像用本轮构建的 jar 重建）。
- 未单独复跑前端 `vue-tsc` 类型检查。
