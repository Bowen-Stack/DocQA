# S5 预注册：DocQA 三臂 RAG 对照（baseline / agentic / langchain，2026-12-16）

> 本文件在第三臂（`langchain`）代码实现与任何三臂结果产生**之前**写定；结果出来后只允许追加
> 「执行记录」，不允许回头改假设、终点或判定规则。修改即视为新预注册版本，需保留旧版本。
> 本协议**不修改** `rag-closed-loop-protocol.md` 与 `eval-protocol.md`（v2.1）的任何口径。

## 1. 动机（来自闭环对照实测，不是事后挑指标）

闭环对照（`rag-closed-loop-protocol.md` §9）两次独立运行均 `decision.keep=true`：
`multi_hop full-evidence@5` 5→6、`nDCG@5` 0.8301→0.8946；收益只来自 `q-mh-1` 一题，
无独立留出集，闭环延迟 2.6–2.7×、tokens 1.65×。这些边界原样继承。

本轮要回答的是**一个不同的问题**：把闭环臂的组件层（prompt 承载 / JSON 解析 / 检索器接口）
换成 `langchain-core` 的真实组件后，**S4 已观察到的收益是否保持**？不是问"LangChain 更好"。

## 2. 假设

- H1（保真）：`langchain` 臂相对 `agentic` 臂，主终点不回归；
- H2（等价）：两臂在解析口径上等价（已有单测 `test_langchain_components.py` /
  `test_langchain_graph.py` 证明），因此任何指标差异只来自组件层的实现细节，不来自评分口径。

## 3. 三臂与同条件

| 项 | baseline | agentic | langchain |
|---|---|---|---|
| 检索 | `RetrievalService.retrieve` top-5 | 同左（经 RagRetriever 适配） | 同左（同协议适配） |
| 编排 | 无（单次检索 + 作答） | `AgenticRagGraph`（6 节点 LangGraph） | **同一个** `AgenticRagGraph` |
| 组件层 | `_extract_json_object` + f-string prompt | 手写 JSON 提取 + f-string prompt | `ChatPromptTemplate` + `JsonOutputParser` + `BaseRetriever` |
| 模型 / prompt / 阈值 | 全部相同；temperature=0 | 同左 | 同左（`SUPPORT_THRESHOLD=0.72`、`top_k=5`、prompt 文本逐字相同） |
| 执行 | 逐题配对：baseline → agentic → langchain，同进程同一 `httpx.AsyncClient` 配置 | 同左 | 同左 |

**关键公平性**：agentic 与 langchain 两臂共用同一个 `AgenticRagGraph` 编排，唯一变量是
analyzer/rewriter/answerer 的组件层实现。

## 4. 预注册参数（写死，不因结果调整）

| 参数 | 值 | 依据 |
|---|---|---|
| `SUPPORT_THRESHOLD` | 0.72 | 同集观察工作点（`rag-closed-loop-protocol.md` 记录的 0.72，同集后设选择），不新调，也不作跨数据集泛化硬门禁 |
| `evidence_top_k` | 5 | 与 baseline 一致 |
| 主对照 `on_insufficient` | answer | 与闭环对照一致；review 另做演示不入对照 |
| 题集 | 56 题 v2.1（48 正 + 8 负） | 与闭环对照同一题集，无独立留出集 |
| 运行次数 | 至少 1 次完整三臂；资源允许则 2 次 | 与前序同集评测口径一致 |

## 5. 终点（沿用闭环对照，不合成综合分）

- 主终点：`multi_hop full-evidence@5`（agentic vs baseline；langchain vs agentic）；
- 次终点：overall R@5 / full-evidence@5、multi_hop nDCG@5；
- 护栏：false_refusal_rate ≤ 0.10；`gold_answer_citation_support_rate`（gold-answer grounded 确定性检索地基指标，
  gold answer 关键片段是否被引用块覆盖；兼容旧键 `citation_support_rate` 同值）不低于 baseline − 1 题。
  该指标**不是**“模型实际回答被引用支持”的判定；
- 预算/资源护栏：RAG 两臂每次 LLM 外呼前经实验账本授权并占用每请求 token 预算，成功按真实
  usage 结算、失败/拒绝释放；额度拒绝或超限映射为预算耗尽失败（无工具外呼、无 `AgentGraph` 工具限流链）。
  成本与耗尽次数只描述，不改变主终点判定；
- 成本：tokens / 检索调用数 / 延迟只描述，不进判定（judge 不参与推断）。

## 6. 保留 / 回退规则（先于结果写定）

1. langchain 臂主终点 ≥ agentic 臂（允许差 0 题，因组件层等价）；
2. langchain 臂 overall R@5 / full-evidence@5 不低于 agentic 臂；
3. langchain 臂 false_refusal_rate ≤ 0.10 且不比 agentic 臂多 1 题以上；
4. 组件等价单测全绿（parser / prompt / retriever）。

任一不满足 → langchain 臂判「**无收益 / 回退**」：不进默认路径，报告如实写差异与边界。
满足 → langchain 臂作为**可选臂**保留，`agent_graph_mode=langchain` 可用，默认仍 baseline。

## 7. 稳定性与统计边界

- 同一 56 题既做前序阈值观察、闭环对照又做本轮对照，无独立留出集——已知限制；0.72 是同集观察工作点/后设选择，
  不作为跨数据集泛化硬门禁；
- 收益集中在 1 题时不做"泛化更好"的宣称；
- 只写"观察到的差异"，不写"证明等价"；样本不足以支撑显著性结论。

## 8. 明确不做

- 不改 0.72 阈值、不改 56 题集、不挑子集、不改终点；
- 不把 LangChain 的 Agent 框架搬进来（与 LangGraph 编排冲突）；
- 不引入 langchain 主包（只用已声明的 langchain-core）；
- 不改 baseline 默认行为。

## 9. 执行记录（运行完成后追加，不改上文）

- 状态：**已执行 1 次完整三臂**（2026-12-16），同进程逐题配对 baseline → agentic → langchain；
  题集 v2.1（56 题，`human_verified` 56/56），真实 PG `s3-docqa-pg`（`docqa_eval`）+ 真实 embedding/rerank，
  模型 `qwen-plus`（temperature=0），`--no-seed` 复用已入库向量。
- 原始记录：运行者本机的 `ai-python/src/docqa_ai/eval/runs/<UTC时间>-<commit7>/`（未入库；下同）
  （`report.json` / `per_question.jsonl` / `config.json`；`git_sha=55e6b86`）。

### 9.1 三臂指标（主终点与护栏）

| 指标 | baseline | agentic | langchain |
|---|---|---|---|
| 主终点 multi_hop full-evidence@5 | 3 | 5 | **5** |
| multi_hop nDCG@5 | 0.7311 | 0.8595 | **0.8595** |
| overall full-evidence@5 | 44/48 | 47/48 | **47/48** |
| overall R@5 | 0.9583 | 0.9896 | **0.9896** |
| overall R@1 | 0.8125 | 0.7917 | 0.7917 |
| MRR | 0.9236 | 0.9271 | 0.9271 |
| false_refusal | 0 | 0 | 0 |
| gold_answer_citation_support_rate（兼容旧键 `citation_support_rate`） | 0.9362 | 0.9574 | 0.9574 |
| latency p50 (ms) | 1114.6 | 3684.3 | 3596.1 |

### 9.2 判定（按 §6，先于结果写定）

- `langchain` vs `agentic`：**逐指标完全一致**（主终点 5=5、R@5 0.9896=0.9896、nDCG 0.9363=0.9363、
  误拒 0=0、citation 0.9574=0.9574）。`regressions=[]` → **`decision.keep_langchain=True`**。
- 与组件层单测结论一致：parser/prompt/retriever 等价单测（28 passed）预测的行为在真实数据上成立——
  两臂差异为 0，说明 LangChain 组件替换**保真**，不引入检索/生成口径变化。
- 相对 baseline：两臂均改善主终点（3→5）与 overall full@5（44→47）；与闭环对照结论方向一致。
- citation 口径：表中为 gold-answer grounded 确定性检索地基指标（gold answer 关键片段是否被引用块覆盖），
  不是“模型实际回答被引用支持”；历史列名 `citation_support` 保留，新记录同时输出
  `gold_answer_citation_support_rate` 与 `gold_answer_citation_checked_count`。

### 9.3 如实记录的边界（不改判定）

- **只跑 1 次**：本轮未做两次独立运行，稳定性弱于闭环对照（其有 Run1/Run2）；R@1 从 baseline 0.8125
  降到两臂 0.7917，与 `rag-closed-loop-protocol.md` §9.3 记录的"R@1/MRR 不宜当稳定量"一致，不当作退化结论。
- **延迟**：baseline p50 1114.6ms，两臂约 3.6s（≈3.2×），闭环成本显著，只描述不外推。
- **成本**：本次三臂合计 392 calls / 222,570 tokens（prompt 207,354 + completion 15,216），
  三臂共享一个 usage 账本，未做逐臂拆分，不写"更省/更贵"的推断。
- **无独立留出集**：同一 56 题既做前序阈值扫描、闭环对照又做本轮对照；收益集中在 multi_hop（n=6），
  只报观察差异，不宣称泛化。
- **组件层"等价"的依据**：单测证明输出/解析/prompt 等价 + 本次同集指标完全一致；
  样本不足以做统计显著性检验，不写"证明两框架等价"。


### 9.4 复验记录（2026-12-18，置信度与鉴权修复后的代码基线，追加不改上文）

- 动机：修复词法证据置信度、HMAC 流式限长、topScore 口径与 Redis nonce fail-closed 后，复跑三臂确认口径无回归。
- 环境：同 §9（真实 PG `docqa_eval` pgvector 临时容器 + `text-embedding-v3` / `gte-rerank-v2` / `qwen-plus`，
  56 题 v2.1，`human_verified` 56/56）；原始记录保存在运行者本机 `ai-python/src/docqa_ai/eval/runs/`（未入库，仓库内保留本节执行记录）。
- 结果（单次运行，三臂同进程逐题配对）：

| 指标 | baseline | agentic | langchain |
|---|---|---|---|
| multi_hop full-evidence@5 | 5/6 | **6/6** | **6/6** |
| overall full-evidence@5 | 46/48 | 47/48 | 47/48 |
| overall R@5 | 0.9792 | 0.9896 | 0.9896 |
| nDCG@5（overall） | 0.9352 | 0.9350 | 0.9329 |
| false_refusal | 0 | 0 | 0 |
| gold_answer_citation_support_rate | 0.9787 | 1.0 | 0.9787 |

- 判定：`decision.keep_langchain=True`，`regressions=[]`（按 §6：主终点 6=6、overall R@5 与 full@5 不低于 agentic、
  false_refusal=0 且不多于 agentic+1）。
- 边界（如实）：本次 langchain 臂 nDCG@5 0.9329 略低于 agentic 0.9350（12-16 记录为逐指标完全一致）；
  该差异不在 §6 保留/回退规则约束范围内（规则只约束主终点与 listed 护栏），且 n=56 单次运行不支持显著性结论，
  只记录为「观察到的波动」，不宣称等价、也不判退化。
- 与闭环回归（`closed_loop` 同日，false_refusal 0→0）一致：证据置信度修复未造成误拒答上升。
