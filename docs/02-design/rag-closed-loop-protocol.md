# S4 预注册：DocQA Agentic RAG 闭环对照（2026-12-16）

> 本文件在闭环代码实现与任何结果产生**之前**写定；结果出来之后只允许追加「执行记录」，
> 不允许回头改假设、终点或判定规则。修改即视为一次新的预注册版本，需保留旧版本。

## 1. 动机（来自前序实测，不是事后挑指标）

前序真实检索层（`runs/20261214T120426Z-55e6b86`）分题型：

| 题型 | n | R@1 | R@3 | R@5 | MRR | nDCG@5 | full-evidence@5 |
|---|---|---|---|---|---|---|---|
| single_hop | 34 | 0.8824 | 1.0000 | 1.0000 | 0.9412 | 0.9566 | 34/34 |
| table | 6 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 6/6 |
| multi_hop | 6 | 0.4167 | 0.7500 | 0.9167 | 0.8889 | 0.8301 | 5/6 |
| hard_negative | 2 | 0.5000 | 0.7500 | 0.7500 | 0.7500 | 0.6935 | 1/2 |

生成层：拒答准确率 1.0、误拒答 0.0、引用支持率 0.9787。**最弱环节是多跳检索的排序与完整证据覆盖**，
拒答与引用支持没有明显缺口。据此选「查询理解 → 分解/改写 → 再检索 → 证据评价」这一条闭环，
不一次全上其它 RAG 改进。

## 2. 假设

**H1**：在同一 56 题、同一真实 PG 检索服务（PG 向量 + PG 词法 + RRF + `gte-rerank-v2`）、
同一作答模型（`qwen-plus`，temperature 0）与同一作答 prompt 下，**闭环臂**（查询理解 → 分解/
改写后的多次检索 → 证据评价 → 必要时再检索 → 作答/拒答）相对 **baseline 臂**（单个原问题检索
top-5 → 作答）提高 `multi_hop` 的 **full-evidence@5**（6 题中 top-5 覆盖全部 `relevant` 块的题数）。

## 3. 两臂与同条件

| 项 | baseline 臂 | 闭环臂 |
|---|---|---|
| 入口 | `service.retrieve(question)` 一次，top-5 | `AgenticRagGraph`（LangGraph StateGraph）：understand → retrieve → evaluate → (refine → retrieve)* → answer/refuse |
| 检索服务 | 同一 `RetrievalService` 实例（同进程、同表 `chunk_embedding_1024_text_embedding_v4`、同 embed/rerank 端点） | 同一实例 |
| 题集 | `corpus_v2.json` v2.1，56 题不改 | 同左 |
| 作答 prompt / 模型 | `agent/rag_prompts.py` 的统一 prompt；`qwen-plus`，temperature 0，max_tokens 512 | 同一 prompt / 同一模型 / 同一参数 |
| 执行 | 逐题配对：先 baseline、后闭环，同一进程同一 `httpx.AsyncClient` 配置 | 同左 |
| 记录 | 每题 baseline / loop 各自 evidence、答案、tokens、耗时 | 同左 |

作答 prompt 与 `eval/answers.py` 原 `_SYSTEM_PROMPT` / `build_prompt` **逐字一致**（有测试断言），
因此「生成层口径」相对前序评测不变。

## 4. 预注册参数（写死，不因结果调整）

| 参数 | 值 | 依据 |
|---|---|---|
| `SUPPORT_THRESHOLD`（证据充分阈值） | **0.72** | 同集前序观测（`eval-protocol.md` 记录的 0.5 / 0.72 / 0.75 / 0.78 扫描）留下的观察工作点；属同集后设选择，不是本轮新调，也不作跨数据集泛化硬门禁 |
| `max_rounds`（检索轮数上限，含首轮） | **2** | 最多 1 次改写/分解后的再检索；控制成本上界 |
| `evidence_top_k` | **5** | 与 baseline top_k 一致 |
| 主对照 `on_insufficient` | **`answer`** | 证据不足时仍把当前证据交给模型作答/拒答，与 baseline 同一拒答口径；`review`（interrupt）模式另做演示与测试，不进入主对照 |
| 作答模型 | `qwen-plus` / temperature 0 / max_tokens 512 | 与前序 `answers.py` 一致 |

## 5. 终点（主/次分开报，不合成综合分）

- **主终点（检索）**：`multi_hop` 的 **full-evidence@5**（6 题中最终 top-5 证据集合覆盖该题全部
  `relevant` 块的题数）。
- **次终点（检索）**：overall 与 by-type 的 Recall@1/3/5、MRR、nDCG@5；overall full-evidence@5。
  （最终证据排序按候选合并后的 rerank 分数降序，与 baseline 同口径计算指标。）
- **次终点（生成）**：`gold_answer_citation_support_rate`（gold-answer grounded 的确定性检索地基指标：
  gold answer 关键片段是否被引用块覆盖，47 题；兼容旧键 `citation_support_rate` 同值，兼容检查数
  `gold_answer_citation_checked_count` / `citation_checked_count`。**它不等于“模型实际回答被引用支持”**，
  后者需独立 judge/生成评测，本轮不宣称）、`refusal_accuracy`（8 条无答案）、
  `false_refusal_rate`（48 条正例）、`invalid_citations`。
- **成本 / 延迟**：LLM 调用次数、prompt/completion tokens（取真实 usage）、端到端 p50/p95 延迟。
- **机制观察项**：分解触发题数、改写轮次分布、每次检索的查询数、`interrupt` 演示次数。

## 6. 保留 / 回退规则（先于结果写定）

闭环改动**保留**（作为可选管线）当且仅当同时满足：

1. 主终点改善：`multi_hop` full-evidence@5 **高于** baseline（或 full-evidence 不变而 `multi_hop`
   nDCG@5 更高）；
2. 不回归：overall R@5 与 overall full-evidence@5 **不低于** baseline；
3. 不回归：`false_refusal_rate ≤ 0.10` 且误拒答题数不多于 baseline + 1；
4. 不回归：`gold_answer_citation_support_rate`（兼容旧键 `citation_support_rate`）不低于 baseline − 1 题（47 题分母）。

任一不满足即判「**无收益**」：不把它写成默认路径或对外口径，报告如实写「无收益 / 回退」。
成本指标（LLM 调用、tokens、延迟）只报差异，不作为保留条件。

## 7. 稳定性与统计边界

- 同参数下**独立运行两次**核对检索层指标（temperature 0 下作答层仍可能有非确定性）；
- `multi_hop` 只有 6 题，**只报描述统计**，不做显著性检验、不宣称跨任务/跨语料泛化；
- 沿用同一 56 题既做前序阈值观察点又做本轮评测，**没有独立留出集**——这是已知限制，
  结论只能写成「在该题集上观察到的变化」。0.72 是同集后设观察工作点，不作为跨数据集泛化硬门禁。

## 8. 明确不做

- 不改 `corpus_v2.json`（不增题、不改题、不改标签）；
- 不调 `SUPPORT_THRESHOLD`、不换 embedding/rerank/作答模型；
- 不与前序三层指标混算，不把 `review` 演示计入主对照；
- 不为让闭环「看起来有收益」而回改终点或挑子集。

## 9. 执行记录（运行完成后追加，不改上文）

- 状态：**已执行（2026-12-16）**，两次独立运行（同参数、同进程串行：每题先 baseline 后闭环）。
- 环境：Windows 11，`DocQA/ai-python/.venv`（Python 3.14.7）；真实 PG `chunk_embedding_1024_text_embedding_v4`
  （26 块，`docqa_eval`，WSL 容器 `s3-docqa-pg`）；embedding `text-embedding-v3`、rerank `gte-rerank-v2`、
  作答 `qwen-plus`（temperature 0，max_tokens 512），均走 DashScope 端点；闭环参数按 §4 写死
  （`SUPPORT_THRESHOLD=0.72`、`max_rounds=2`、`evidence_top_k=5`、`on_insufficient=answer`）。
  代码基线 `git_sha=55e6b86`（工作树含 S4 未提交改动）；两次 run 的 `config.json` 均记录
  `run_config.params` 与完整请求参数。
- 原始记录：
  - Run1：`ai-python/src/docqa_ai/eval/runs/20261216T080027Z-55e6b86/`（`config.json`、`report.json`、`per_question.jsonl`）
  - Run2：`ai-python/src/docqa_ai/eval/runs/20261216T080544Z-55e6b86/`
  - 当次 stdout：`ai-python/logs/closed_loop_run1.txt`、`closed_loop_run2.txt`。

### 9.1 主终点与判定（按 §6 预注册规则）

| 项 | Run1 baseline | Run1 闭环 | Run2 baseline | Run2 闭环 |
|---|---|---|---|---|
| **multi_hop full-evidence@5** | **5/6** | **6/6** | **5/6** | **6/6** |
| multi_hop nDCG@5 | 0.8301 | 0.8946 | 0.8301 | 0.8946 |
| multi_hop R@1 / R@3 / R@5 | 0.4167 / 0.7500 / 0.9167 | 0.4167 / 0.8333 / 1.0000 | 0.4167 / 0.7500 / 0.9167 | 0.4167 / 0.8333 / 1.0000 |

两次运行 `decision.keep = True`、`regressions = []`、`improvements = [multi_hop full-evidence@5 5->6,
multi_hop nDCG@5 0.8301->0.8946]`。唯一改变主终点的题是 `q-mh-1`：baseline R@1=0.0 / full=false /
nDCG@5=0.3066；闭环经 2 轮（分解 → 评价发现引用条文未闭环 → 改写含条文号的检索式 → 再检索）后
R@1=0.5 / full=true / nDCG@5=1.0、top_score=0.8909；生成层引用支持由 false 变 true。

### 9.2 次终点与总体（两次运行）

| 指标 | Run1 baseline | Run1 闭环 | Run2 baseline | Run2 闭环 |
|---|---|---|---|---|
| overall R@1 | 0.8229 | 0.8229 | 0.8229 | 0.8021 |
| overall R@3 | 0.9583 | 0.9688 | 0.9583 | 0.9688 |
| overall R@5 | 0.9792 | 0.9896 | 0.9792 | 0.9896 |
| overall MRR | 0.9340 | 0.9340 | 0.9340 | 0.9236 |
| overall nDCG@5 | 0.9352 | 0.9433 | 0.9352 | 0.9356 |
| overall full-evidence@5 | 46/48 | 47/48 | 46/48 | 47/48 |
| refusal_accuracy（8 无答案） | 1.0 | 1.0 | 1.0 | 1.0 |
| false_refusal（48 正例） | 0 | 0 | 0 | 0 |
| gold_answer_citation_support_rate（47 题；兼容旧键 `citation_support_rate`） | 0.9787 | 1.0 | 0.9787 | 1.0 |
| invalid_citations / error_ids | 0 / 无 | 0 / 无 | 0 / 无 | 0 / 无 |
| 平均轮次 / 多轮题数 | — | 1.2143 / 12 | — | 1.2143 / 12 |
| 端到端 p50 / p95 (ms) | 1096.9 / 2829.8 | 3007.2 / 5387.1 | 1139.1 / 2773.4 | 2845.6 / 5973.9 |

按预注册 §6，保留规则只约束：主终点改善、overall R@5 与 full-evidence@5 不降、
false_refusal ≤0.10 且不多于 baseline+1、gold-answer citation support 不低于 baseline−1 题、无 loop 错误。
表中 citation_support 口径为 gold-answer grounded（gold answer 关键片段是否被引用块覆盖），
不是“模型实际回答被引用支持”；该历史表沿用旧列名，新记录同时输出 `gold_answer_citation_support_rate`
与 `gold_answer_citation_checked_count`。
以上在两次运行均满足，故 **判定：保留（keep）为可选闭环管线**；本轮不改生产默认检索链路
（`RetrievalService` 不默认走闭环）。

### 9.3 如实记录的边界与观察（不改判定）

- **收益集中**：主终点 +1 只来自 `q-mh-1` 一题；`multi_hop` 只有 6 题，只报描述统计，无留出集。
  `q-mh-5` 仍 full-evidence 成立，但闭环把顺序变差：nDCG@5 0.8772→0.5706、R@1 0.5→0.0
  （多跳聚合 nDCG 的提升来自 `q-mh-1` 的 0.3066→1.0，抵消了 `q-mh-5` 的下降）。
- **两次运行的检索层不是逐位一致**：`multi_hop` 逐题指标两次一致；但总体有少量非确定性——
  `q-hn-2` 因 `qwen-plus` 生成的改写检索式措辞不同，Run2 闭环 R@1 1.0→0.0、nDCG@5 0.6935→0.5089，
  使 Run2 闭环 overall R@1 0.8229→0.8021、MRR 0.9340→0.9236；baseline 自身也有 2 题块顺序互换
  （`q-lcl48-1` 的 `lcl-39`/`lcl-42`、`q-neg-3` 的 `dist-traf-2`/`civ-1064`），对聚合指标无影响
  （R@5/full@5 不变）。结论：0.72 阈值与「按名次合并」下主终点稳定，但 R@1/MRR 不宜当稳定量。
- **成本**：两次运行主对照均 180 次 LLM 调用、0 失败；Run1 真实 usage 为 96,287 tokens
  （prompt 89,292 / completion 6,995），Run2 96,267 tokens（89,209 / 7,058）。按 tag：Run1
  `baseline_answer` 36,301、`loop_answer` 36,050、`understand` 17,521、`rewrite` 6,415；
  闭环臂额外 LLM 成本 ≈59,986 tokens（约为 baseline 作答的 1.65 倍），端到端 p50 约为 baseline 的 2.6–2.7 倍。
- **机制观察**：`understand_fallbacks=0`、`rewrite_fallbacks=0`、`retrieval_retries_total=0`；
  两次 run 的 `mechanism.retrieval_calls_total=92`。该字段由 `_ServiceRetriever` 累计，且运行当时
  `retriever` 同时服务主对照与 `review_demo`，因此 92 = 主对照闭环检索调用 + review demo 的检索调用
  （未分别记录）；主对照中 56 题首轮检索 + 12 题发生第 2 轮改写（含部分题首轮分解出多条子检索式）。
- **interrupt 演示（不计入主对照）**：`review_demo.executed=true`；在 `q-neg-1`（无答案）上闭环 2 轮后
  进入 `review` 节点挂起（`interrupt({"type":"evidence_review",...})`），用同一 `AsyncPostgresSaver`
  checkpoint 以 `Command(resume={"approved": True})` 续跑得到 `refused=true` 且答案为
  「资料中未提供工伤认定的具体标准。」；拒绝线程 `resume={"approved": False}` 后落 `refuse` 节点，
  答案改为 `NO_EVIDENCE_ANSWER`（「资料不足，无法依据已检索到的内容给出可靠回答。」）。两条线程的
  `history_nodes` 均含 `understand→retrieve→evaluate→refine→retrieve→evaluate→review`，证明图内
  `interrupt` 挂起/跨线程续跑与拒绝分支可用。
- **运行后代码修正（不影响已落盘结果）**：跑完两次后补了闭环臂检索阶段单独计时
  （`_run_loop` 的 `retrieval_latency_ms`）与 `mechanism` 在 review demo 前快照；上述两次运行的
  `report.json` 中闭环臂 `latency_ms.retrieval_p50/p95` 等于端到端 p50/p95（因当时无单独计时），
  baseline 的 `retrieval_p50/p95`（Run1 344.7/434.0 ms，Run2 353.6/699.9 ms）为检索阶段单独耗时。
  这两项只是报告字段口径修正，未改变任何检索/作答/判定结果，记录保持原样未重写。
- **边界**：结论只适用于本 56 题、本检索栈、本模型与 0.72 阈值；不宣称跨语料/跨模型泛化；
  `review` 演示只证明机制，不计入主对照；同一题集已在前序做过阈值扫描，本轮无独立留出集；
  0.72 仅为同集观察工作点/后设选择，不宣称跨语料/跨模型泛化。

