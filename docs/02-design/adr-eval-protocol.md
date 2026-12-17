# ADR：DocQA 检索 / 评测口径取舍

> 类型：架构决策记录（ADR）｜口径冻结：2026-12-14（v2.1）｜S5 文档核对补齐：2026-12-16
> 单一事实源：[eval-protocol.md](eval-protocol.md)（v2.1，`gates_v2.json` v1.2）
> 证据：`docs/02-design/eval-protocol.md`、`docs/02-design/rag-closed-loop-protocol.md`、`docs/02-design/golden-set-v2-review.md`、各次 run 原始记录。

## 1. 背景与问题

早期评测用小样本（21 正例 + 3 负例）合成/自建数据、离线哈希向量、关闭词法通道的 InMemory 仓库，
报出 recall@1≈0.929 这类数字。这些数字既不是生产链路（不是真实 PG 混合检索），也不是可泛化的质量结论；
同源 LLM judge 自判还存在系统性宽容偏差。若把这类数字写进 README，就是用「看起来高分」掩盖评测口径缺陷。

## 2. 决策

- **三层评测分工、数字不得混算**：离线确定性（CI 链路回归）/ 真实检索（生产等价 PG + pgvector 向量 + GIN 词法 + RRF + 真实 rerank）/ 生成层（真实 LLM 的拒答质量与引用支持率）。每层独立命题、独立 gold、独立指标，报告不出现「综合分」。
- **口径先冻结再跑分**：指标定义、阈值、题集语义写在 `eval-protocol.md` 单一事实源；任何阈值/题集变更须留证据与理由，且不得发生在「为让某次跑分通过」动机下。`gates_v2.json` 阈值、代码、报告三者不一致时以协议为准。
- **题集人工核验**：56 题 v2.1（48 有答案 + 8 无答案，含 multi-hop / table / hard-negative），全部 `human_label=true`、`label_status=human_verified`（v2.0→v2.1，`items_changed=0`）。
- **去同源 judge**：judge 结论只作参考，硬门禁挂在确定性判据上（引用定位、拒答、格式）；judge 一致率只交叉校验，任何结论不由 judge 单独成立。
- **负例硬门禁 + 原始记录**：负例误召回设为硬门禁；每次运行留 `config.json`（密钥折叠）/ `report.json` / `per_question.jsonl`，可复现到 commit 与环境。
- **同类对照才谈收益**：Agentic RAG 闭环与 baseline 共用题集、embedding/rerank/answer 端点；主终点 multi-hop `full_evidence@5`，两次独立运行 + `decision.keep` 判定，不用单次最好值。

## 3. 放弃了什么 / 为什么

- **放弃「综合分」和一个漂亮的高数字**：三层数字混算会产生无法追问的单一指标；改为分层后，
  每层只回答自己的命题，代价是数字变多、对外解释成本变高。
- **放弃同源 judge 作为结论依据**：实测它对结构化抽取误判为 0.5、对数值等价误判为失败（judge 一致率 0.75，
  既低估也高估）。不通过改题集或放宽判分消除冲突——看到结果再调测试集等于毁掉口径。
- **放弃早期小样本数字的代表性**：README 的 0.929 保留作历史沿革，明确标注「样本小、非当前结论」，
  当前结论以 S3/S4 报告的 56 题真实链路结果为准。
- **放弃「每次 query 都更好」的宣称**：闭环两次运行中仍有单题翻转，如实留档，不挑最好一次报。

## 4. 实测结论与边界

S3 真实检索（56 题 / `runs/20261214T120426Z-55e6b86/`）：R@1=0.8229、R@5=0.9792、MRR=0.9340、
nDCG@5=0.9352、citation_support_rate=0.8936；四次独立运行检索指标逐位相同（确定性口径）。
生成层：8/8 无答案题全部拒答、0 误拒答、citation_support_rate=0.9787。
S4 闭环同集对照：multi-hop `full_evidence@5` 5/6→6/6，nDCG@5 0.8301→0.8946，两次运行 `decision.keep=true`。

**边界**：无 OCR；固定切分不保留标题层级与表格；judge 同源偏差仍在（只作参考）；
负例仅 8 条，样本量不足以证明大规模泛化；`retrieval_p50/p95` 的运行后口径修正未重跑（已在协议 §9 明示）。

## 5. 文件时录

`README.md`「评测结果索引」指向本协议与 S3/S4 报告；`rag-closed-loop-protocol.md` §9 记录闭环两次运行；
`retrieval-eval.md` 是 offline/real 对照表。口径冲突时一律回到 `eval-protocol.md`。
