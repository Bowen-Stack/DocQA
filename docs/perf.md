# 性能与质量实测（DocQA）

本文记录可复现的本地测量与仓库既有评测数字；每个数字都写明口径、机器与环境。
没有实测过的项单独列在最后，不做推测性数字。

## 测量环境

| 项 | 值 |
|---|---|
| CPU | 13th Gen Intel Core i7-13620H（10 核 / 16 线程） |
| 内存 | 16 GB |
| 操作系统 | Windows 11 家庭版 10.0.26300 |
| 运行时 | Python 3.12（`ai-python/.venv`）、JDK 17 + Maven 3.9+（离线 `-o`） |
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

## 2. 测试与覆盖率（本机实测）

| 项 | 数值 | 口径 |
|---|---|---|
| Python 用例 | 1140 条（1125 passed / 15 skipped） | `pytest -q`（`ai-python`），退出码 0；跳过的是离线环境缺真 PG / Redis 的契约用例 |
| Python 覆盖率 | 81.15%（行 + 分支） | 同上一次运行；`--cov-fail-under=75` 门禁 |
| Python 分模块门禁 | `ops/check_module_coverage.py` 按目录设分支覆盖率下限 | CI 在带 pgvector / Redis service container 的 runner 上运行 |
| Java 用例 | 1109 passed | `mvn -o -B -ntp test -Dtest='!MigrationOnRealMysqlTest'`（离线；该真库用例需 Docker，CI 上运行） |
| Java 行覆盖率 | 75.41%（5981 / 7931） | 同上一次运行的 JaCoCo 报告汇总；`mvn jacoco:check@coverage-check` 门禁 0.50 |
| 前端单测 / E2E | Vitest 595 passed（49 files）；Playwright E2E 2 passed（含 axe 扫描 0 serious/critical） | `npm test` / `npm run test:e2e`（Chromium） |

Java 各模块行覆盖率（同一次运行）：

| 模块 | 行覆盖 | 门禁 |
|---|---|---|
| common-security | 95.45% | 0.50 |
| common | 91.67% | 0.50 |
| audit-service | 87.67% | 0.50 |
| user-service | 84.47% | 0.50 |
| agent-gateway | 73.01% | 0.50 |
| admin-service | 69.30% | 0.50 |
| document-service | 68.29% | 0.50 |
| mq-support | 28.00%（仅 50 行适配代码） | 0.25（子模块单独下调） |

类型门禁：`ai-python/pyproject.toml` 新增 `[tool.mypy]`（mypy + pydantic 插件），当前基线
110 处错误（19 个文件）登记在 `scripts/mypy_baseline.json`，CI 以基线门禁运行：错误总数或
单文件错误数超出基线即失败。

## 3. 评测数字（仓库记录，非本机复测）

以下数字来自仓库 `ai-python/src/docqa_ai/eval/runs/` 的记录，模型为 DashScope（qwen-plus 生成、
text-embedding-v3 / gte-rerank-v2 检索），需要真实 API key，本机未复测：

| 指标 | 数值 | 口径 |
|---|---|---|
| 检索 R@1 / R@5 | 0.8229 / 0.9792 | 56 题 v2.1 人工核验集，`runs/20261214T120426Z-55e6b86/` |
| MRR / nDCG@5 | 0.9340 / 0.9352 | 同上 |
| 拒答 | 8/8 无答案题拒答、0 误拒答 | `runs/20261214T120758Z-55e6b86/` |
| citation_support_rate | 0.9787 | 同上 |

离线确定性基线（本机复跑，无网络无密钥）：

| 基线 | 结果 |
|---|---|
| `agent.json` | 9 个治理用例 pass_rate = 1.0（含 `low_confidence_refusal`） |
| `retrieval.json` | 21 题 R@1 = 0.7857、R@5 = 1.0、MRR = 0.8889（特征哈希向量，仅作回归基线） |

## 4. 尚未测量的项

- **全栈端到端 P50/P95 与并发吞吐**：需要 Docker 启动 5 服务 + MySQL / PG / Redis / MinIO / RocketMQ；
  本机 Docker daemon 不可用，未跑 locust / k6 压测。
- **真实模型生成延迟**：需要 DashScope / OpenAI 兼容端点凭据，本机未配置。
- **前端生产构建耗时与覆盖率报告**：`npm run build` 耗时未单独记录；单测与浏览器 E2E 结果见 §2。
