# 本地验证记录（DocQA）

> 最近更新：2026-12-20（GMT+8）
> 环境：Windows 11 / Python 3.14（`ai-python/.venv`）/ JDK 17 / Maven 3.9.16 / Node 22 / Docker 29.8.0

本文件记录本机实际执行过的命令与结果，以及未执行项与常见故障排查。所有数字均为本机实测。
本文件是测试数量、覆盖率与评测指标的**统一口径**；README、docs/perf.md 与
docs/02-design/performance-baseline.md 引用同一组数字。

## 1. 结果总览

| 范围 | 命令 | 结果 |
|---|---|---|
| Python 全量测试 | `cd ai-python && env -u DASHSCOPE_API_KEY .venv/Scripts/python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider` | **1324 passed, 16 skipped**（共 1340 条，约 22s；跳过的是离线环境缺真 PG / Redis 的契约用例） |
| Python 覆盖率 | `env -u DASHSCOPE_API_KEY .venv/Scripts/python.exe -m pytest tests -q` | **86.70%**（行 + 分支，门槛 75%） |
| Python 静态检查 | `.venv/Scripts/python.exe -m ruff check src tests && .venv/Scripts/python.exe -m ruff format --check src tests` | All checks passed；203 files already formatted |
| 离线评测 + 基线门禁 | `python -m docqa_ai.eval --suite all --check-baseline` | 通过（exit 0）：retrieval 21 题 R@1 0.7857 / R@5 1.0 / MRR 0.8889；agent 9/9；injection 4/4 |
| 真模型检索评测（历史记录，本轮未重跑） | `python -m docqa_ai.eval.live --gate`（真 PG + text-embedding-v3 + gte-rerank-v2） | gate 通过；48 正例 + 8 负例：R@1 0.8229 / R@5 0.9792 / MRR 0.9340 / nDCG@5 0.9352，p50 399.7ms |
| 56 题闭环回归（历史记录，本轮未重跑） | `python -m docqa_ai.eval.closed_loop --no-seed`（+ qwen-plus） | baseline：false_refusal 0/48，R@5 0.9792，full@5 46/48；闭环：false_refusal 0/48，full@5 47/48（multi_hop 5→6）；`decision keep=True, regressions=[]` |
| 三臂对照（历史记录，本轮未重跑） | `python -m docqa_ai.eval.three_arm_eval` | R@5 0.9792 / 0.9896 / 0.9896；full@5 46 / 47 / 47；multi_hop full@5 5 / 6 / 6；false_refusal 0 / 0 / 0；`keep_langchain=True, regressions=[]` |
| 夜间真模型评测（21 题小样本，历史记录） | `.github/workflows/eval-nightly.yml`（`eval --suite retrieval` + `eval.judge`） | R@1 0.929 / MRR 0.976 / faithfulness 均分 1.0；与 56 题集用途不同，见 §3 |
| Java 全量测试（本轮未改 Java，沿用上次记录） | `cd backend-java && mvn -o test` | BUILD SUCCESS，1152 tests，0 failures / 0 errors / 0 skipped（2m21s；Java 侧另有并行修复任务） |
| 前端类型 / 规范 / 单测 / 构建 | `cd frontend-vue && npm run typecheck && npm run lint && npm run test && npm run build` | 全部通过：**57 files / 652 tests passed**；lint 0 error；构建成功 |
| 契约检查 | `node scripts/check_contract_single_source.py --registry scripts/contract_constraints.json` + 前端 `tests/contract-drift.spec.ts` | 通过（schemas=125，constraints=555，0 drift） |
| Docker Compose 全栈（上次记录，本轮未重跑） | `scripts/start-dev.ps1 -Containers -NoBuild` | 15 容器；应用层 9 容器全部 healthy，exit 0，约 2 分钟；workers 日志 `Worker consumer started` |

**评测记录路径说明**：真模型评测的原始记录（`config.json` / `report.json` / `per_question.jsonl`）
保存在运行者本机 `ai-python/src/docqa_ai/eval/runs/<UTC时间>-<commit7>/`，**未入库**；
仓库内可核对的是题集与阈值（`ai-python/src/docqa_ai/eval/corpus_v2.json`、`gates_v2.json`）、
离线基线（`eval/baselines/*.json`）与协议文档中的执行记录
（`docs/02-design/eval-protocol.md`、`rag-closed-loop-protocol.md`、`rag-three-arm-protocol.md`）。
本文件与 README/perf 文档不再引用仓库中不存在的 `runs/...` 路径。

## 2. 本轮（第二轮）修复与对应回归测试

- **解析器大小限制（DQ-09）**：`parse_worker/parser.py` 对文件体积、PDF 解压输出（通过 pypdf
  `apply_configuration` 统一上限）、DOCX/PPTX 解压总量、页数与提取字符数分别给出带具体上限的
  `DOC-VALIDATION-001`，不再误报为「文档损坏」；新增 PDF 解压炸弹、PPTX/DOCX 超限与损坏区分用例。
- **批量重建索引与向量空间清理（DQ-15）**：新增 `maintenance/reindex.py` 与迁移
  `008_vector_reindex_job.sql`，内部端点 `/internal/reindex/jobs` 支持按租户/文档范围重建到目标表、
  进度、取消与重试，源表只读；`DOCQA_AI_AUTO_CLEAN_MISMATCHED_VECTORS=true` 可在启动时清理
  与当前模型不一致的向量。新增 `tests/test_reindex.py` 与自动清理用例。
- **检查点清理**：`maintenance/checkpoint_cleanup.py` 按保留时长（默认 72 小时）周期清理待审批/
  失败遗留的 checkpoint 三张表；新增 `tests/test_checkpoint_cleanup.py`。
- **长期记忆**：写入前对显式记忆做与检索片段同一套注入检测，命中则不落库；召回支持
  `DOCQA_AI_MEMORY_MIN_RELEVANCE` 相关度阈值与 `DOCQA_AI_MEMORY_RECALL_LIMIT`；新增用例见
  `tests/test_agent_memory.py`。
- **可观测性指标**：Python 数据面导出 `docqa_tenant_isolation_rejected_total`、
  `docqa_pg_pool_connections`、`docqa_pg_pool_present`、`docqa_ready`、`docqa_dependency_ready`，
  并更新 `scripts/drill_slo_alerts.rules.yml` 的告警规则；用例见 `tests/test_business_metrics.py`。
- **离线评测**：`--suite all` 新增 `injection` 套件（4 个第三轮提示注入场景，含 STRONG/WARN 告警级别），
  基线 `eval/baselines/injection.json` 为新增文件，已有 `agent.json` / `retrieval.json` 未改动。
- **Java 网关对接补充**：引用增加可选 `pageNo` / `location`（由检索 metadata 的 `page_no` 与位置描述映射）；同步与流式响应增加 `rerankTokens`；模型调用失败区分 `AUTH_FAILED` / `INSUFFICIENT_QUOTA` / `RATE_LIMITED` / `MODEL_NOT_FOUND`，以 `AGT-MODEL-001..003`（模型不存在由网关按 `upstreamErrorKind = MODEL_NOT_FOUND` 映射为 `AGT-MODEL-004`，不可重试）与 ProblemDetail `upstreamErrorKind` 透传给网关（用户可见文案固定脱敏，不回显上游响应）；独立审批模式下仅需网关透传 `resumeApproved` 布尔值即可续跑，并在 `pendingApproval.requiresDistinctApprover` 上提前告知前端，首次挂起即隐藏发起人自行批准的按钮。前端新增「审批」「重建」「用户数据」页面并在独立审批为等待审批状态。
- **前端与契约**：契约 3.2.0 新增删除会话/单条消息/注销账号接口、引用页码/位置与回答模型字段、
  模型探测失败细分枚举；前端补齐删除入口、拖放上传、解析阶段说明/取消/重试、默认全选已就绪文档、
  引用定位、HTTPS 策略、全局错误提示与焦点管理；契约镜像与新增组件测试全部通过。

## 3. 评测口径：夜间 21 题集与 56 题集不同

- **夜间评测（`.github/workflows/eval-nightly.yml`）** 使用 `eval/corpus.py` 的小样本语料
  （12 文档 / 21 正例 + 3 负例，含 2 份跨文档干扰），配真实 embedding/rerank 与 `eval.judge`
  的 LLM faithfulness 评分（均值 ≥ 0.8）。它的定位是**每日低成本真模型冒烟**，门禁阈值
  R@1 ≥ 0.92、MRR ≥ 0.95（2026-11-25 同口径基线 0.929 / 0.976）。
- **56 题 v2.1 人工核验集**（`eval/corpus_v2.json`，`human_verified` 56/56）用于检索评测、
  56 题闭环回归与三臂对照，是 README 重点介绍的语义检索质量口径；需要真实 PG 与真实模型手动执行，
  **不在夜间工作流中运行**。
- 两者题量、语料与用途都不同，不得互相替代或混算。

## 4. 本地最小验证步骤

```powershell
cd ai-python
.venv\Scripts\python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider   # 1324 passed, 16 skipped
.venv\Scripts\python.exe -m pytest tests -q                                     # 覆盖率 86.70%（门槛 75%）
.venv\Scripts\python.exe -m docqa_ai.eval --suite all --check-baseline
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m ruff format --check src tests

cd ..\frontend-vue
npm run typecheck
npm run lint
npm run test        # 652 passed
npm run build
```

> 运行 Python 测试前请确认环境里没有 `DASHSCOPE_API_KEY`：`test_eval_harness.py` 中有一个
> 检测到该变量就会真实调用付费模型的用例（可用 `env -u DASHSCOPE_API_KEY` 临时移除）。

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

## 5. 常见故障排查

- **首次启动没有任何可登录账号**：全新库默认关闭注册与种子账号。设 `DOCQA_REGISTRATION_MODE=invite`
  并由管理员生成邀请码，或本地演示设 `open`，或按 `ops/env/local.env.example` 开启种子账号。
- **模型未配置 / 一直是离线模式**：默认三个 provider 都是 `offline`（特征哈希 + 抽取式 + noop rerank），
  界面会显示「离线模式」；切真需配置 `DOCQA_AI_*_PROVIDER`、base URL、API key 与正的实验额度，
  使用真实 embedding 时还要把 `DOCQA_AI_PG_TABLE` 指向独立向量表。界面配置的模型连接还需
  `DOCQA_AI_MODEL_CONNECTIONS_ENABLED=true` 与 `DOCQA_CRED_MASTER_KEY`。
- **解析失败**：任务行显示 `FAILED/DEAD` 的原因与错误码，可直接点「重试」（已落库文档走
  `retryDocumentParse`，未落库的重走上传）。超过 50MiB 文件、100MiB 解压总量、500 页或 200 万字符
  的文档返回 `DOC-VALIDATION-001`（文件过大）而不是文档损坏。Windows 本机需用容器运行
  parse/vector worker。
- **跨域错误 / 浏览器提示无法连接**：后端未放行前端 Origin 返回 403 `COM-CORS-001`；需要设置
  `DOCQA_CORS_ALLOWED_ORIGINS` 为逗号分隔的精确 Origin（含 scheme 与端口，不允许 `*`）。
  若浏览器直接按网络错误处理（无响应体），前端会提示「无法连接服务：请检查网络连接，或确认
  服务地址与跨域（CORS）配置」。
- **数据面 401 `AGT-AUTH-001/002`**：网关与数据面 `DOCQA_AI_INTERNAL_TOKEN` / HMAC secret 不一致；
  数据面默认拒绝非 `/health*` 的无凭据请求。
- **非 loopback 启动失败**：防裸奔守卫要求配置内部凭据，或显式 `DOCQA_AI_ALLOW_ANONYMOUS_API=true`。
- **`Settings.environment` 校验报错**：`DOCQA_ENV` / `DOCQA_AI_ENVIRONMENT` 只接受 `dev` / `test` / `prod`，
  写 `local` 会在启动期失败；本地联调用 `dev`。
- **`start-dev.ps1` 报「未授给 ss_app 的表：reminder, reminder_trigger」**：这两张表为退役表，
  模板刻意不授权；脚本缺口 SQL 已排除它们。
- **空库启动时 Java 服务 `Access denied for user 'ss_app'`**：首次 grant 时表尚未由 Flyway 建出；
  先让迁移跑一次（或重启脚本重放授权）即可。
- **检索始终 0 命中**：离线哈希向量与真模型向量不在同一空间，切真 provider 后需重建索引
  （可用 `/internal/reindex/jobs` 指向新表重建）；worker 容器为 linux/amd64。
- **检索报 `EMBEDDING_SPACE_MISMATCH`**：向量表里混有其它模型的向量；默认拒绝启动。新建向量表并重建，
  或确认可丢弃旧向量后显式设置 `DOCQA_AI_AUTO_CLEAN_MISMATCHED_VECTORS=true`。
- **开启 fail-closed 后 Redis 抖动出现 503 `AGT-AUTH-004`**：预期行为（防重放优先）；恢复 Redis 即恢复，
  或临时 `DOCQA_AI_INTERNAL_NONCE_FAIL_CLOSED=false`（仅单实例/开发）。
- **Windows 跑 `docqa_ai.eval.live` 报 `Psycopg cannot use the 'ProactorEventLoop'`**：用
  `python -m docqa_ai.eval.live`（已走 SelectorEventLoop）；自定义脚本直接用 `asyncio.run` 仍需
  `loop_factory=asyncio.SelectorEventLoop`。

## 6. 未在本机执行（本轮）

- 未在 UI 走完「上传文档 → parse → vector → 问答」完整数据流；未重跑 Docker 全栈与 Playwright E2E。
- 未从源码重新 `docker compose build`。
- 未重跑 56 题真实模型评测（沿用 2026-12-18 记录）；未改 Java 代码，Java 测试沿用上次记录。
