# 性能与质量实测（DocQA）

本文记录可复现的本地测量与仓库既有评测数字；每个数字都写明口径、机器与环境。
没有实测过的项单独列在最后，不做推测性数字。

## 测量环境

| 项 | 值 |
|---|---|
| CPU | 13th Gen Intel Core i7-13620H（10 核 / 16 线程） |
| 内存 | 16 GB |
| 操作系统 | Windows 11 家庭版 10.0.26300 |
| 运行时 | Python 3.14（`ai-python/.venv`）、JDK 17 + Maven 3.9+（离线 `-o`） |
| 测量日期 | 2026-12-17 |

## 1. 检索两路并行：串行 vs 并行

脚本：`ai-python/benchmarks/bench_retrieval_parallel.py`（不访问真实 PG / 模型服务，用两个各带
20 ms 固定延迟的桩仓库模拟向量与词法通道；`RetrievalService.retrieve` 走真实并行分支）。

```bash
cd ai-python
python benchmarks/bench_retrieval_parallel.py --latency-ms 20 --iterations 30
```

| 场景 | 中位数 | p95 | 最小值 | 采样 |
|---|---|---|---|---|
| 串行等待两通道（vector → lexical） | 61.78 ms | 62.96 ms | 60.49 ms | 30 |
| 并行等待两通道（`asyncio.gather`） | 31.18 ms | 31.77 ms | 29.75 ms | 30 |
| `RetrievalService.retrieve` 全流程（并行通道） | 31.27 ms | 32.24 ms | 29.99 ms | 30 |

说明：Windows 上 `asyncio.sleep(20 ms)` 的实际等待约 30 ms（系统定时器粒度约 10–15 ms），
所以串行 ≈ 2 × 30 ms、并行 ≈ 1 × 30 ms；两者比值 ≈ 2.0 反映的是**等待结构**，换到
Linux 上两个 20 ms 桩延迟会收敛到 ~40 ms vs ~20 ms。该实验只量化两路通道等待，不含真实
PG 查询、embedding 网络往返与 rerank 调用。

## 2. 测试与覆盖率（本机实测，2026-12-20，统一口径见 VERIFY.md）

| 项 | 数值 | 口径 |
|---|---|---|
| Python 用例 | 1340 条（1324 passed / 16 skipped） | `env -u DASHSCOPE_API_KEY .venv/Scripts/python.exe -m pytest tests -q -o addopts="" -p no:cacheprovider`，退出码 0；跳过的是离线环境缺真 PG / Redis 的契约用例 |
| Python 覆盖率 | 86.70%（行 + 分支） | 同上一次运行；`--cov-fail-under=75` 门禁 |
| Python 静态检查 | ruff check + ruff format --check 均通过（203 files） | `.venv/Scripts/python.exe -m ruff check src tests`、`ruff format --check src tests` |
| Python 分模块门禁 | `ops/check_module_coverage.py` 按目录设分支覆盖率下限 | CI 在带 pgvector / Redis service container 的 runner 上运行 |
| Java 用例 | 1152 passed | 上一轮记录；本轮未改 Java（Java 侧另有并行修复任务），`mvn -o test` 排除需 Docker 的真库用例 |
| 前端单测 / 类型 / 规范 / 构建 | 57 files / 652 tests passed；typecheck、lint（0 error）、build 通过 | `npm run typecheck && npm run lint && npm run test && npm run build` |
| 前端 E2E | 2 passed（上一轮记录，本轮未重跑） | `npx playwright test`（Chromium）；Playwright 的全部 API 均为网络层 mock，不代表真实后端全链 E2E |

CI 当前有 7 个 workflow 文件：`ci`、`config-guard`、`eval-nightly`、`release`、`sbom`、`security`、`version-policy`；其中 `ci.yml` 内是 Java / Python / Node 三个 job，不要把 job 数与 workflow 数混为一谈。

类型门禁：`ai-python/pyproject.toml` 新增 `[tool.mypy]`（mypy + pydantic 插件），当前基线
110 处错误（19 个文件）登记在 `scripts/mypy_baseline.json`，CI 以基线门禁运行：错误总数或
单文件错误数超出基线即失败。

## 3. 评测数字（统一口径见 VERIFY.md §3）

**题集不同、用途不同**：

- **56 题 v2.1 人工核验集**（`eval/corpus_v2.json`，`human_verified` 56/56）是检索/闭环/三臂对照的主口径，
  需要真 PG 与真实模型手动执行；以下为 2026-12-18 记录（本轮未重跑），模型为 DashScope
  （qwen-plus 生成、text-embedding-v3 / gte-rerank-v2 检索），原始 run 产物保存在运行者本机
  `ai-python/src/docqa_ai/eval/runs/`（**未入库**，仓库内保留题集、阈值、基线与协议执行记录）：

| 指标 | 数值 | 口径 |
|---|---|---|
| 检索 R@1 / R@5 | 0.8229 / 0.9792 | 56 题 v2.1 人工核验集 |
| MRR / nDCG@5 | 0.9340 / 0.9352 | 同上 |
| 拒答 | 8/8 无答案题拒答、0 误拒答 | 同上，生成层 |
| citation_support_rate | 0.9787 | 同上 |

- **夜间评测**（`.github/workflows/eval-nightly.yml`）使用 `eval/corpus.py` 的 12 文档 / 21 正例 + 3 负例
  小样本（非 56 题集），配真实 embedding/rerank 与 `eval.judge`（评审 `qwen-max`），用于每日低成本真模型冒烟：
  2026-11-25 记录 R@1 = 0.929、MRR = 0.976、faithfulness 均分 1.0；门禁为 R@1 ≥ 0.92、MRR ≥ 0.95、
  faithfulness ≥ 0.8。两套题集数字不得混算。

离线确定性基线（本机复跑，无网络无密钥，2026-12-20）：

| 基线 | 结果 |
|---|---|
| `agent.json` | 9 个治理用例 pass_rate = 1.0（含 `low_confidence_refusal`） |
| `injection.json` | 4 个提示注入场景 pass_rate = 1.0（规则覆盖 / 固定输出 / 角色改变为 STRONG，正常回答为 WARN） |
| `retrieval.json` | 21 题 R@1 = 0.7857、R@5 = 1.0、MRR = 0.8889（特征哈希向量，仅作回归基线） |

## 4. 全栈端到端压测（2026-12-17，本机 Docker Desktop）

口径：Windows 本机以 `scripts/start-dev.ps1 -NoBuild` 启动基础设施（MySQL / PG / Redis / MinIO / RocketMQ）
与 5 个 Java 服务、Python 数据面（前端未参与压测）。脚本 `scripts/loadtest_fullstack.py`：压测用户经
`/api/v1/auth/login` 取 JWT，对 1 篇 3 个 chunk 的文档并发调用 `POST /api/v1/conversations/{id}/ask`
（`concurrency=10`、`asks=50`、`reads=200` 列表查询；预热 5 / 20 次；每请求独立 `Idempotency-Key` 与会话）。
问答关闭 Redis 结果缓存（`DOCQA_AGENT_QA_CACHE_TTL=0s`，实测 `cache_hits=0`，每次都走检索 / 治理 / 审计全链路）。
模型为离线确定性 provider（`offline-extractive` + 1024 维特征哈希嵌入）；Windows 侧无法运行依赖
librocketmq Linux 绑定的解析 / 向量 worker，文档向量与 `INDEXED` 记录为人工预置。数值仅代表本机 dev
形态与离线模型，不含真实 LLM / embedding 网络延迟。

| 指标 | 第 1 轮 | 第 2 轮 |
|---|---|---|
| 问答成功（含引用） | 50/50（`cache_hits=0`，`low_confidence=0`） | 50/50（同） |
| 问答吞吐 | 40.54 req/s | 38.83 req/s |
| 问答 P50 / P95 / P99 | 229.99 / 284.33 / 305.54 ms | 242.26 / 308.84 / 398.69 ms |
| 问答 mean | 232.75 ms | 243.52 ms |
| 列表读 P50 / P95 / P99 | 13.11 / 24.78 / 30.25 ms | 12.46 / 21.29 / 23.07 ms |
| 列表读吞吐 | 585.35 req/s | 614.60 req/s |

压测暴露并修复一处并发缺陷：每请求都要对全局实验额度账本（`agent:budget:session-tokens`）做
WATCH / MULTI 记账，原先最多重试 3 次（5 / 10 / 15 ms），10 并发下 50 次问答有 13 次在冲突耗尽后以
`BudgetUnavailable` 返回 503。已将 `RedisBudgetStore` / `RedisExperimentBudgetStore` 的重试上限提高到
20 次并加随机抖动退避（`watch_retry_delay`）；修复后同口径两轮均 50/50 成功。

## 5. 真实模型延迟（2026-12-17，DashScope）

凭据从系统环境变量 `DASHSCOPE_API_KEY` 读取，直连 DashScope（OpenAI 兼容面
`https://dashscope.aliyuncs.com/compatible-mode/v1`，rerank 走原生
`/api/v1/services/rerank/text-rerank/text-rerank`）。数值为单机回环 + 公网往返，代表真实模型网络
与推理延迟的量级，不等同于线上并发容量。

### 5.1 单环节延迟（各 5 次采样）

| 环节 | 模型 | P50 | P95 | mean | 口径 |
|---|---|---|---|---|---|
| 生成 | `qwen-plus` | 2400 ms | 2516 ms | 2419 ms | `chat/completions`，`max_tokens=128`，实测 89 tokens 输出 |
| 嵌入 | `text-embedding-v3` | 248 ms | 400 ms | 295 ms | 单文档片段，`dimensions=1024` |
| 重排 | `gte-rerank-v2` | 294 ms | 330 ms | 286 ms | 1 query × 3 文档，相关性 top1=0.935 验证语义检索生效 |

### 5.2 端到端问答延迟（12 次采样，`scripts/latency_real_e2e.py`）

走完整生产链路：真实 PG 向量库（3 个 chunk 的真实 `text-embedding-v3` 向量）→
`RetrievalService`（真实向量 + 词法并行 + RRF + 真实 `gte-rerank-v2`）→ `LLMAnswerer`
（真实 `qwen-plus` 生成）。分段计时。

| 段 | P50 | mean | 说明 |
|---|---|---|---|
| 检索（embedding + 双路召回 + rerank） | 284 ms | 337 ms | 3 个 chunk 的小体量；真实语料更大时随命中块数上升 |
| 生成（qwen-plus） | 1085 ms | 1233 ms | 作答 JSON 输出（含 `refused`/`citations` 解析） |
| 端到端 | 1397 ms | 1570 ms | 检索 + 生成串联 |

对比：§4 全栈压测的问答 P50 约 230–242 ms 是**离线确定性模型**（`offline-extractive`，无网络
往返）；真实模型端到端问答 P50 约 1.4 s（生成段 ~1.1 s 主导），相差一个量级，不能互相替代。
真实部署的端到端延迟应以「生成为主导 + 检索段 ~0.3 s」估算，具体取决于检索命中块数与生成长度。

## 6. 尚未测量的项

- **前端生产构建耗时与覆盖率报告**：`npm run build` 耗时未单独记录；单测与浏览器 E2E 结果见 §2。
