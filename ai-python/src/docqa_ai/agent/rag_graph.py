"""Agentic RAG 闭环（LangGraph L1 落点）.

与现有 `plan` / `tool` 两节点图（`graph.py`）**并存**，不改动后者：

    understand ──> retrieve ──> evaluate ──(证据充分)──────────────> answer ──> END
                      ↑ │
                      │ ├─(轮次未尽 & 有改写器)──> refine ──┘
                      │ │
                      └────────────┘ (refine 给出新检索式后回到 retrieve)
                                   │
                                   └─(证据不足且不再改写)──> answer / refuse / review
                                                                review 节点用 interrupt

节点语义：

- `understand`：查询理解。**只有**被判定为需要多段证据的问题才采用分析器给出的分解检索式；
  单跳问题强制使用原问题（检索行为与 baseline 一致，干预面可解释）。
- `retrieve`：对「待检索」的检索式逐个调用注入的检索器（生产为 `RetrievalService`），
  候选按 `chunk_id` 去重、`score` 取多次命中的最大值。分数是 rerank 分数。
- `evaluate`：确定性证据评价（不是 LLM 自评）。每个当前检索要点都要有 `score >= support_threshold`
  的命中候选才算受支持；`sufficient = 全部受支持 and top_score >= 阈值`。被自己拒掉的证据
  不会因为 LLM 说「够了」就跳过。
- `refine`：证据不足且轮次未尽时，改写器针对缺失要点给出 1–2 个新检索式（排除已尝试过的）。
- `answer` / `refuse`：`answer` 调注入的作答器（同一 prompt / 同一模型口径）；`refuse` 零外呼。
- `review`：当 `on_insufficient="review"` 时用 LangGraph `interrupt` 挂起等人工裁决
  （`{"approved": true}` 走 answer，否则走 refuse），挂起态由 checkpointer 承载，可跨实例续跑。

状态字段全部是 JSON 原语（list/dict/str/int/float/bool），可被 Postgres checkpointer 原样持久化。
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from docqa_ai.agent.errors import DeadlineExceeded
from docqa_ai.governance.budget import Deadline

# 证据充分阈值：沿用已留档的观察工作点（gates_v2 扫描），本轮不重新调。
SUPPORT_THRESHOLD = 0.72
MAX_ROUNDS = 2
EVIDENCE_TOP_K = 5
MAX_REWRITE_QUERIES = 2

INSUFFICIENT_ANSWER = "资料不足，无法依据已检索到的内容给出可靠回答。"
NO_EVIDENCE_ANSWER = "未检索到可用的资料块，无法回答该问题。"

InsufficientPolicy = Literal["answer", "refuse", "review"]

# 条文正文里的「第X条」引用（法条互引是法律文档多跳的主要来源）。
_ARTICLE_REF = re.compile(r"第[一二三四五六七八九十百千零〇两]+条")
_DEPENDENCY_TOP_N = 3


def _article_in(content: str, article: str) -> bool:
    """该块是否就是 `article` 这一条（语料约定：条文块正文以条文号开头）。"""
    return content.lstrip().startswith(article)


def _referenced_articles(content: str) -> tuple[str, ...]:
    """块正文里引用到的其他条文号（去掉它自己的条文号）。"""
    own = content.lstrip()
    seen: list[str] = []
    for article in _ARTICLE_REF.findall(content):
        if own.startswith(article):
            continue
        if article not in seen:
            seen.append(article)
    return tuple(seen)


@dataclass(frozen=True)
class RagEvidence:
    """检索器返回的一条证据。

    `rank` 是它在**该检索式**结果里的 1-based 名次（rerank 之后的次序，决定合并排序）；
    `score` 是融合分（置信度尺度，用于证据充分阈值，与 baseline 的 top_score 同一尺度）。
    两者不要求单调：生产链路的 rerank 只决定名次、不改写融合分。
    """

    chunk_id: str
    document_id: str
    chunk_index: int
    content: str
    score: float
    rank: int = 0


class RagRetriever(Protocol):
    async def retrieve(self, query: str) -> Sequence[RagEvidence]: ...


@dataclass(frozen=True)
class QueryAnalysis:
    sub_queries: tuple[str, ...]
    needs_decomposition: bool = False


class QueryAnalyzer(Protocol):
    async def analyze(self, question: str) -> QueryAnalysis: ...


class QueryRewriter(Protocol):
    async def rewrite(
        self,
        *,
        question: str,
        attempted: Sequence[str],
        missing: Sequence[str],
        round_number: int,
        evidence: Sequence[str] = (),
    ) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class SynthesizedAnswer:
    answer: str
    citations: tuple[int, ...]
    refused: bool


class RagAnswerer(Protocol):
    async def answer(self, question: str, chunks: Sequence[str]) -> SynthesizedAnswer: ...


class AgenticRagState(TypedDict, total=False):
    question: str
    sub_queries: list[str]
    active_queries: list[str]
    pending_queries: list[str]
    candidates: list[dict[str, Any]]
    needs_decomposition: bool
    unresolved_references: list[str]
    round_number: int
    missing: list[str]
    top_score: float
    sufficient: bool
    evidence_ids: list[str]
    answer: str
    citations: list[int]
    dropped_citations: int
    refused: bool
    review_decision: str
    history: list[dict[str, Any]]


@dataclass(frozen=True)
class RagResult:
    question: str
    answer: str
    citations: tuple[int, ...]
    refused: bool
    sufficient: bool
    top_score: float
    rounds: int
    sub_queries: tuple[str, ...]
    evidence: tuple[RagEvidence, ...]
    history: tuple[dict[str, Any], ...]
    pending_review: dict[str, Any] | None = None
    dropped_citations: int = 0


def _dedupe_queries(
    queries: Sequence[str], *, exclude: Sequence[str] = (), limit: int | None = None
) -> tuple[str, ...]:
    seen = set(exclude)
    kept: list[str] = []
    for raw in queries:
        query = " ".join(str(raw or "").split())
        if not query or query in seen:
            continue
        seen.add(query)
        kept.append(query)
        if limit is not None and len(kept) >= limit:
            break
    return tuple(kept)


_UNKNOWN_RANK = 10**6


def _candidate_key(item: dict[str, Any]) -> tuple[int, float, str]:
    """合并证据的排序键：先比在任一检索式里的最佳名次，再比融合分，最后用块 ID 定序。

    单检索式时最佳名次就是该检索式返回的 rerank 名次，因此排序与 baseline 逐位一致；
    跨检索式时「被任一检索式排得更高」优先，避免跨查询的融合分尺度不可比的问题。
    """

    rank = int(item.get("best_rank", 0))
    return (rank if rank > 0 else _UNKNOWN_RANK, -float(item.get("score", 0.0)), str(item.get("chunk_id", "")))


class AgenticRagGraph:
    """一次问答实例绑定一个图；依赖全部注入，生产与测试用同一套路由/评价逻辑。"""

    def __init__(
        self,
        *,
        retriever: RagRetriever,
        analyzer: QueryAnalyzer,
        rewriter: QueryRewriter | None,
        answerer: RagAnswerer,
        max_rounds: int = MAX_ROUNDS,
        support_threshold: float = SUPPORT_THRESHOLD,
        top_k: int = EVIDENCE_TOP_K,
        on_insufficient: InsufficientPolicy = "answer",
        checkpointer: BaseCheckpointSaver | None = None,
        deadline: Deadline | None = None,
    ) -> None:
        if max_rounds < 1:
            raise ValueError("max_rounds 至少为 1")
        if on_insufficient not in ("answer", "refuse", "review"):
            raise ValueError(f"unknown on_insufficient={on_insufficient}")
        if on_insufficient == "review" and checkpointer is None:
            # 没有 checkpointer 时 interrupt 挂起后无法恢复也观察不到挂起态，只会静默返回空答案。
            raise ValueError("on_insufficient='review' 需要 checkpointer（挂起态必须可持久化与续跑）")
        self._retriever = retriever
        self._analyzer = analyzer
        self._rewriter = rewriter if max_rounds > 1 else None
        self._answerer = answerer
        self._max_rounds = max_rounds
        self._support_threshold = support_threshold
        self._top_k = top_k
        self._on_insufficient = on_insufficient
        self._checkpointer = checkpointer
        self._deadline = deadline
        self._graph: Any = self._build()

    def _check_deadline(self, node: str) -> None:
        """节点入口统一检查请求剩余时间：到期后连检索/模型调用都不再发起。"""

        if self._deadline is not None and self._deadline.expired():
            raise DeadlineExceeded(f"deadline expired before {node}")

    # ------------------------------------------------------------------ 构建

    def _build(self) -> Any:
        builder = StateGraph(AgenticRagState)
        builder.add_node("understand", self._understand)
        builder.add_node("retrieve", self._retrieve)
        builder.add_node("evaluate", self._evaluate)
        builder.add_node("refine", self._refine)
        builder.add_node("review", self._review)
        builder.add_node("answer", self._answer)
        builder.add_node("refuse", self._refuse)
        builder.add_edge(START, "understand")
        builder.add_edge("understand", "retrieve")
        builder.add_edge("retrieve", "evaluate")
        builder.add_conditional_edges(
            "evaluate",
            self._route_after_evaluate,
            {"answer": "answer", "refine": "refine", "refuse": "refuse", "review": "review"},
        )
        builder.add_conditional_edges(
            "refine",
            self._route_after_refine,
            {"retrieve": "retrieve", "answer": "answer", "refuse": "refuse", "review": "review"},
        )
        builder.add_conditional_edges(
            "review",
            self._route_after_review,
            {"answer": "answer", "refuse": "refuse"},
        )
        builder.add_edge("answer", END)
        builder.add_edge("refuse", END)
        return builder.compile(checkpointer=self._checkpointer)

    # ------------------------------------------------------------------ 节点

    async def _understand(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("understand")
        question = str(state.get("question", ""))
        analysis = await self._analyzer.analyze(question)
        if analysis.needs_decomposition and analysis.sub_queries:
            # 原问题始终保留为第一个检索式（锚点）：分解只做增量补充，不会把 baseline 的召回丢掉。
            queries = _dedupe_queries([question, *analysis.sub_queries], limit=4)
        else:
            # 单跳不采用分析器的改写：检索行为与 baseline 逐字一致，干预面只在多跳分解。
            queries = (question,)
        if not queries:
            queries = (question,)
        return {
            "sub_queries": list(queries),
            "active_queries": list(queries),
            "pending_queries": list(queries),
            "candidates": [],
            "needs_decomposition": bool(analysis.needs_decomposition and analysis.sub_queries),
            "unresolved_references": [],
            "round_number": 0,
            "missing": [],
            "top_score": 0.0,
            "sufficient": False,
            "evidence_ids": [],
            "answer": "",
            "citations": [],
            "dropped_citations": 0,
            "refused": False,
            "review_decision": "",
            "history": [
                {
                    "node": "understand",
                    "needs_decomposition": bool(analysis.needs_decomposition),
                    "sub_queries": list(queries),
                }
            ],
        }

    async def _retrieve(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("retrieve")
        round_number = int(state.get("round_number", 0)) + 1
        pending = list(state.get("pending_queries", []))
        candidates: dict[str, dict[str, Any]] = {
            str(item["chunk_id"]): dict(item) for item in state.get("candidates", [])
        }
        added = 0
        returned = 0
        started = time.perf_counter()
        for query in pending:
            evidences = await self._retriever.retrieve(query)
            returned += len(evidences)
            for position, evidence in enumerate(evidences, start=1):
                rank = evidence.rank if evidence.rank > 0 else position
                score = float(evidence.score)
                hit = {"query": query, "rank": rank, "score": round(score, 4)}
                existing = candidates.get(evidence.chunk_id)
                if existing is None:
                    candidates[evidence.chunk_id] = {
                        "chunk_id": evidence.chunk_id,
                        "document_id": evidence.document_id,
                        "chunk_index": int(evidence.chunk_index),
                        "content": evidence.content,
                        "score": score,
                        "best_rank": rank,
                        "hits": [hit],
                    }
                    added += 1
                else:
                    # 同一块被多个检索式命中：融合分取最高，名次取最好；每次命中单独记录（证据评价按检索式核对）。
                    existing["score"] = max(float(existing["score"]), score)
                    existing["best_rank"] = min(int(existing.get("best_rank", _UNKNOWN_RANK)), rank)
                    hits = existing.setdefault("hits", [])
                    if not any(item.get("query") == query for item in hits):
                        hits.append(hit)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        history = list(state.get("history", []))
        history.append(
            {
                "node": "retrieve",
                "round": round_number,
                "queries": pending,
                "returned": returned,
                "added": added,
                "candidates": len(candidates),
                "elapsed_ms": elapsed_ms,
            }
        )
        merged = sorted(candidates.values(), key=_candidate_key)
        return {
            "candidates": merged,
            "round_number": round_number,
            "pending_queries": [],
            "history": history,
        }

    async def _evaluate(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("evaluate")
        candidates = sorted(state.get("candidates", []), key=_candidate_key)
        active = list(state.get("active_queries", []))
        # 与 baseline 的 top_score 同口径：本轮全部返回块的融合分最大值（不是重排后的第一块分数）。
        top_score = max((float(item["score"]) for item in candidates), default=0.0)
        missing: list[str] = []
        for query in active:
            supported = any(
                float(hit["score"]) >= self._support_threshold
                for item in candidates
                for hit in item.get("hits", [])
                if hit.get("query") == query
            )
            if not supported:
                missing.append(query)
        unresolved: list[str] = []
        if state.get("needs_decomposition"):
            # 多跳判定成立时做「证据引用闭环」检查：排名靠前的证据引用了其他条文，
            # 而该条文还不在候选集里 → 证据链没闭合，不能算充分。
            for item in candidates[:_DEPENDENCY_TOP_N]:
                for article in _referenced_articles(str(item.get("content", ""))):
                    if any(_article_in(str(other.get("content", "")), article) for other in candidates):
                        continue
                    if article not in unresolved:
                        unresolved.append(article)
        missing_dependencies = [f"引用条文 {article}" for article in unresolved]
        sufficient = bool(candidates) and not missing and not unresolved and top_score >= self._support_threshold
        evidence_ids = [str(item["chunk_id"]) for item in candidates[: self._top_k]]
        history = list(state.get("history", []))
        history.append(
            {
                "node": "evaluate",
                "round": int(state.get("round_number", 0)),
                "top_score": round(top_score, 4),
                "missing": missing,
                "unresolved_references": list(unresolved),
                "sufficient": sufficient,
                "evidence_ids": evidence_ids,
            }
        )
        return {
            "candidates": candidates,
            "missing": missing + missing_dependencies,
            "unresolved_references": unresolved,
            "top_score": round(top_score, 4),
            "sufficient": sufficient,
            "evidence_ids": evidence_ids,
            "history": history,
        }

    async def _refine(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("refine")
        assert self._rewriter is not None  # 路由保证：没有改写器时不会走到 refine
        attempted = list(state.get("sub_queries", []))
        missing = list(state.get("missing", []))
        round_number = int(state.get("round_number", 0))
        evidence_snippets = [str(item.get("content", ""))[:600] for item in state.get("candidates", [])[:2]]
        proposed = await self._rewriter.rewrite(
            question=str(state.get("question", "")),
            attempted=attempted,
            missing=missing,
            round_number=round_number,
            evidence=evidence_snippets,
        )
        fresh = _dedupe_queries(proposed, exclude=attempted, limit=MAX_REWRITE_QUERIES)
        history = list(state.get("history", []))
        history.append(
            {
                "node": "refine",
                "round": round_number,
                "missing": missing,
                "new_queries": list(fresh),
            }
        )
        if not fresh:
            # 没有新检索式：直接收口到不足分支（由路由决定 answer / refuse / review），
            # 不能让 evaluate → refine 在不增加轮次的情况下空转。
            return {"pending_queries": [], "history": history}
        return {
            "sub_queries": attempted + list(fresh),
            "active_queries": list(fresh),
            "pending_queries": list(fresh),
            "history": history,
        }

    async def _review(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("review")
        candidates = state.get("candidates", [])
        payload = {
            "type": "evidence_review",
            "question": str(state.get("question", "")),
            "rounds": int(state.get("round_number", 0)),
            "top_score": float(state.get("top_score", 0.0)),
            "missing": list(state.get("missing", [])),
            "evidence": [
                {
                    "chunk_id": str(item["chunk_id"]),
                    "score": float(item["score"]),
                    "snippet": str(item.get("content", ""))[:200],
                }
                for item in candidates[:3]
            ],
        }
        decision = interrupt(payload)
        approved = isinstance(decision, dict) and bool(decision.get("approved"))
        history = list(state.get("history", []))
        history.append({"node": "review", "decision": "approve" if approved else "reject"})
        return {"review_decision": "approve" if approved else "reject", "history": history}

    async def _answer(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("answer")
        by_id = {str(item["chunk_id"]): item for item in state.get("candidates", [])}
        evidence = [by_id[chunk_id] for chunk_id in state.get("evidence_ids", []) if chunk_id in by_id]
        chunks = [str(item.get("content", "")) for item in evidence]
        if not chunks:
            return {
                "answer": NO_EVIDENCE_ANSWER,
                "citations": [],
                "dropped_citations": 0,
                "refused": True,
                "evidence_ids": [],
            }
        synthesized = await self._answerer.answer(str(state.get("question", "")), chunks)
        # 引用下标是 1..N 的块序号：只接受落在本次证据集内、去重后保持顺序的下标。
        dropped = sum(1 for index in synthesized.citations if not 1 <= int(index) <= len(chunks))
        citations = tuple(dict.fromkeys(index for index in synthesized.citations if 1 <= int(index) <= len(chunks)))
        return {
            "answer": synthesized.answer,
            "citations": list(citations),
            "dropped_citations": dropped,
            "refused": bool(synthesized.refused),
        }

    async def _refuse(self, state: AgenticRagState) -> AgenticRagState:
        self._check_deadline("refuse")
        reason = INSUFFICIENT_ANSWER if state.get("candidates") else NO_EVIDENCE_ANSWER
        return {"answer": reason, "citations": [], "dropped_citations": 0, "refused": True}

    # ------------------------------------------------------------------ 路由

    def _route_after_evaluate(self, state: AgenticRagState) -> str:
        if state.get("sufficient"):
            return "answer"
        if int(state.get("round_number", 0)) < self._max_rounds and self._rewriter is not None:
            return "refine"
        return self._on_insufficient

    def _route_after_refine(self, state: AgenticRagState) -> str:
        if state.get("pending_queries"):
            return "retrieve"
        return self._on_insufficient

    @staticmethod
    def _route_after_review(state: AgenticRagState) -> str:
        return "answer" if state.get("review_decision") == "approve" else "refuse"

    # ------------------------------------------------------------------ 入口

    async def run(
        self,
        question: str,
        *,
        thread_id: str | None = None,
        resume: bool = False,
        resume_value: dict[str, Any] | None = None,
    ) -> RagResult:
        self._check_deadline("graph")
        config = {"configurable": {"thread_id": thread_id}} if thread_id is not None else None
        if resume:
            payload: Any = Command(resume=resume_value) if resume_value is not None else None
            final = await self._graph.ainvoke(payload, config)
        else:
            initial: AgenticRagState = {
                "question": question,
                "sub_queries": [],
                "active_queries": [],
                "pending_queries": [],
                "candidates": [],
                "needs_decomposition": False,
                "unresolved_references": [],
                "round_number": 0,
                "missing": [],
                "top_score": 0.0,
                "sufficient": False,
                "evidence_ids": [],
                "answer": "",
                "citations": [],
                "dropped_citations": 0,
                "refused": False,
                "review_decision": "",
                "history": [],
            }
            final = await self._graph.ainvoke(initial, config)
        pending = await self._pending_interrupt(config)
        return self._to_result(str(question), final, pending)

    async def _pending_interrupt(self, config: dict[str, Any] | None) -> dict[str, Any] | None:
        if config is None or self._checkpointer is None:
            return None
        snap = await self._graph.aget_state(config)
        if snap is None or not snap.next:
            return None
        for task in snap.tasks:
            interrupts = getattr(task, "interrupts", ())
            if interrupts:
                return dict(interrupts[0].value)
        return None

    @staticmethod
    def _to_result(question: str, final: dict[str, Any], pending: dict[str, Any] | None) -> RagResult:
        by_id = {str(item["chunk_id"]): item for item in final.get("candidates", [])}
        evidence = tuple(
            RagEvidence(
                chunk_id=str(item["chunk_id"]),
                document_id=str(item["document_id"]),
                chunk_index=int(item["chunk_index"]),
                content=str(item.get("content", "")),
                score=float(item["score"]),
                rank=int(item.get("best_rank", 0) or 0),
            )
            for chunk_id in final.get("evidence_ids", [])
            if (item := by_id.get(str(chunk_id))) is not None
        )
        return RagResult(
            question=question,
            answer=str(final.get("answer", "")),
            citations=tuple(int(index) for index in final.get("citations", [])),
            refused=bool(final.get("refused", False)),
            sufficient=bool(final.get("sufficient", False)),
            top_score=float(final.get("top_score", 0.0)),
            rounds=int(final.get("round_number", 0)),
            sub_queries=tuple(str(item) for item in final.get("sub_queries", [])),
            evidence=evidence,
            history=tuple(dict(item) for item in final.get("history", [])),
            pending_review=pending,
            dropped_citations=int(final.get("dropped_citations", 0)),
        )
