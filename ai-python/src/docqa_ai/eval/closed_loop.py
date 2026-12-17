"""S4：DocQA Agentic RAG 闭环对照评测（预注册口径见 docs/02-design/rag-closed-loop-protocol.md）。

两条臂**逐题配对**、同进程同检索服务同模型同 prompt：

- baseline：单次 `RetrievalService.retrieve(question)`（top-5）+ 作答器；
- closed loop：`AgenticRagGraph`（查询理解 → 分裂检索 → 证据评价 → 改写再检索 → 作答/拒答）。

指标：检索层（Recall@1/3/5、MRR、nDCG@5、full-evidence@5，主终点为 multi_hop full-evidence@5）
与生成层（拒答准确率、误拒答率、引用支持率、无效引用、错误题）。全部落逐题记录。
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from docqa_ai.agent.checkpoint import build_checkpointer, close_checkpointer, setup_checkpointer
from docqa_ai.agent.rag_graph import (
    EVIDENCE_TOP_K,
    MAX_ROUNDS,
    NO_EVIDENCE_ANSWER,
    SUPPORT_THRESHOLD,
    AgenticRagGraph,
    RagEvidence,
)
from docqa_ai.agent.rag_llm import (
    DashScopeChat,
    LLMAnswerer,
    LLMQueryAnalyzer,
    LLMQueryRewriter,
)
from docqa_ai.config import Settings
from docqa_ai.eval import live as live_eval
from docqa_ai.eval.metrics import compute_metrics
from docqa_ai.eval.runner import _build_embedder, _build_reranker

CATALOG_PATH = live_eval.CATALOG_PATH
PROTOCOL_DOC = "docs/02-design/rag-closed-loop-protocol.md"
KS = (1, 3, 5)
ANSWER_BASE_URL = os.getenv("DOCQA_ANSWER_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
ANSWER_MODEL = os.getenv("DOCQA_ANSWER_MODEL", "qwen-plus")


class ClosedLoopEvalError(Exception):
    """闭环评测前置条件不满足。"""


@dataclass(frozen=True)
class _QuestionItem:
    query_id: str
    question: str
    question_type: str
    unanswerable: bool
    query: dict[str, Any] | None


class _ServiceRetriever:
    """把生产 `RetrievalService` 适配成闭环的 `RagRetriever`：只做重试与块标识映射，不改排序。"""

    def __init__(
        self,
        service: Any,
        scopes: Sequence[Any],
        by_ref: dict[tuple[str, int], str],
        content_by_id: dict[str, str],
    ) -> None:
        self._service = service
        self._scopes = scopes
        self._by_ref = by_ref
        self._content_by_id = content_by_id
        self.retrieval_calls = 0
        self.retries = 0
        self.retrieval_time_ms = 0.0

    async def retrieve(self, query: str) -> list[RagEvidence]:
        self.retrieval_calls += 1
        started = time.perf_counter()
        result, retries = await live_eval.retrieve_with_retry(self._service, query, self._scopes)
        self.retrieval_time_ms += (time.perf_counter() - started) * 1000.0
        self.retries += retries
        evidences: list[RagEvidence] = []
        for position, chunk in enumerate(result.chunks, start=1):
            ref = (str(chunk.document_id), int(chunk.chunk_index))
            chunk_id = self._by_ref.get(ref)
            if chunk_id is None:
                continue
            evidences.append(
                RagEvidence(
                    chunk_id=chunk_id,
                    document_id=str(chunk.document_id),
                    chunk_index=int(chunk.chunk_index),
                    content=self._content_by_id.get(chunk_id, chunk.content),
                    score=float(chunk.score),
                    # chunks 的顺序是 rerank 名次；score 是融合分（两者不单调，不要拿 score 当名次）。
                    rank=position,
                )
            )
        return evidences


def _api_key() -> str:
    for name in ("DOCQA_ANSWER_API_KEY", "DASHSCOPE_API_KEY"):
        value = os.getenv(name, "")
        if value:
            return value
    return ""


def _items(catalog: dict[str, Any]) -> list[_QuestionItem]:
    items: list[_QuestionItem] = []
    for query in catalog["queries"]:
        items.append(
            _QuestionItem(
                query_id=str(query["query_id"]),
                question=str(query["question"]),
                question_type=str(query["question_type"]),
                unanswerable=False,
                query=query,
            )
        )
    for negative in catalog["negative_queries"]:
        items.append(
            _QuestionItem(
                query_id=str(negative["query_id"]),
                question=str(negative["question"]),
                question_type=str(negative.get("question_type", "unanswerable")),
                unanswerable=True,
                query=None,
            )
        )
    return items


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _metric_fields(
    refs: Sequence[tuple[str, int]],
    relevant: Sequence[tuple[str, int]],
    query_id: str,
    question: str,
) -> dict[str, Any]:
    result = compute_metrics(query_id, question, refs, relevant, ks=KS)
    refs_list = list(refs)
    return {
        "recall_at_k": {str(k): round(result.recall_at_k[k], 4) for k in KS},
        "mrr": round(result.mrr, 4),
        "ndcg_at_k": {str(k): round(result.ndcg_at_k[k], 4) for k in KS},
        "full_evidence_at_5": set(relevant).issubset(set(refs_list[:5])) if relevant else None,
    }


def _supported(item: _QuestionItem, texts: Sequence[str], citations: Sequence[int], refused: bool) -> bool | None:
    if item.unanswerable or item.query is None or refused:
        return None
    if item.query.get("citation_check", True) is False:
        return None
    cited = "".join(texts[index - 1] for index in citations if 1 <= index <= len(texts))
    # Deterministic gold-answer grounding check (not "model answer is fully citation-supported").
    return live_eval.citation_supported(str(item.query["gold_answer"]), cited)


def _citation_valid(citations: Sequence[int], text_count: int) -> bool:
    return all(1 <= int(index) <= text_count for index in citations)


def _empty_answer_arm(text_count: int = 0) -> dict[str, Any]:
    return {
        "refused": True,
        "answer": NO_EVIDENCE_ANSWER,
        "citations": [],
        "citations_valid": True,
        "citation_supported": None,
        "error": "",
        "latency_ms": 0.0,
    }


async def _run_baseline(
    item: _QuestionItem,
    *,
    service: Any,
    scopes: Sequence[Any],
    by_ref: dict[tuple[str, int], str],
    content_by_id: dict[str, str],
    ref_by_id: dict[str, tuple[str, int]],
    answerer: LLMAnswerer,
) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.perf_counter()
    retrieved, retries = await live_eval.retrieve_with_retry(service, item.question, scopes)
    retrieval_ms = (time.perf_counter() - started) * 1000.0
    refs = [(str(chunk.document_id), int(chunk.chunk_index)) for chunk in retrieved.chunks]
    chunk_ids = [by_ref.get(ref) for ref in refs]
    texts = [content_by_id[chunk_id] for chunk_id in chunk_ids if chunk_id is not None]
    arm: dict[str, Any] = {
        "evidence_ids": [chunk_id for chunk_id in chunk_ids if chunk_id is not None],
        "refs": refs,
        "retrieval_retries": retries,
        "retrieval_latency_ms": round(retrieval_ms, 1),
    }
    if not texts:
        arm.update(_empty_answer_arm())
        if not item.unanswerable and item.query is not None:
            relevant = [ref_by_id[cid] for cid in item.query["relevant"]]
            arm.update(_metric_fields(refs, relevant, item.query_id, item.question))
        return arm, {
            "retrieval_ms": retrieval_ms,
            "total_ms": retrieval_ms,
            "retries": retries,
        }

    answer_started = time.perf_counter()
    try:
        verdict = await answerer.answer(item.question, texts)
        answer_ms = (time.perf_counter() - answer_started) * 1000.0
        arm.update(
            {
                "refused": verdict.refused,
                "answer": verdict.answer[:400],
                "citations": list(verdict.citations),
                "citations_valid": _citation_valid(verdict.citations, len(texts)),
                "citation_supported": _supported(item, texts, verdict.citations, verdict.refused),
                "error": "",
                "latency_ms": round(answer_ms, 1),
            }
        )
    except Exception as exc:  # noqa: BLE001 - 单题作答失败记为该题错误，不从分母剔除
        answer_ms = (time.perf_counter() - answer_started) * 1000.0
        arm.update(
            {
                "refused": None,
                "answer": "",
                "citations": [],
                "citations_valid": False,
                "citation_supported": None,
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "latency_ms": round(answer_ms, 1),
            }
        )
    if not item.unanswerable and item.query is not None:
        relevant = [ref_by_id[cid] for cid in item.query["relevant"]]
        arm.update(_metric_fields(refs, relevant, item.query_id, item.question))
    return arm, {
        "retrieval_ms": retrieval_ms,
        "total_ms": retrieval_ms + answer_ms,
        "retries": retries,
    }


async def _run_loop(
    item: _QuestionItem,
    *,
    graph: AgenticRagGraph,
    retriever: _ServiceRetriever,
    checkpointer: Any,
    thread_prefix: str,
    ref_by_id: dict[str, tuple[str, int]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    thread_id = f"{thread_prefix}:{item.query_id}"
    calls_before = retriever.retrieval_calls
    retrieval_ms_before = retriever.retrieval_time_ms
    started = time.perf_counter()
    arm: dict[str, Any] = {
        "refused": None,
        "answer": "",
        "citations": [],
        "citations_valid": False,
        "citation_supported": None,
        "error": "",
        "latency_ms": 0.0,
        "sufficient": None,
        "top_score": 0.0,
        "rounds": 0,
        "sub_queries": [],
        "evidence_ids": [],
        "refs": [],
        "dropped_citations": 0,
        "retrieval_latency_ms": 0.0,
    }
    try:
        result = await graph.run(item.question, thread_id=thread_id)
    except Exception as exc:  # noqa: BLE001 - 单题失败记为错误数据点，不剔除
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        arm.update(
            {
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "latency_ms": round(elapsed_ms, 1),
                "retrieval_latency_ms": round(retriever.retrieval_time_ms - retrieval_ms_before, 1),
            }
        )
        return arm, {
            "total_ms": elapsed_ms,
            "retrieval_calls": retriever.retrieval_calls - calls_before,
        }
    finally:
        if checkpointer is not None:
            try:
                await checkpointer.adelete_thread(thread_id)
            except Exception:  # noqa: BLE001 - 清理失败不影响该题结果
                pass

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    evidence = result.evidence
    refs = [(e.document_id, int(e.chunk_index)) for e in evidence]
    texts = [e.content for e in evidence]
    arm.update(
        {
            "refused": result.refused,
            "answer": result.answer[:400],
            "citations": list(result.citations),
            "citations_valid": _citation_valid(result.citations, len(texts)) and result.dropped_citations == 0,
            "citation_supported": _supported(item, texts, result.citations, result.refused),
            "latency_ms": round(elapsed_ms, 1),
            "sufficient": result.sufficient,
            "top_score": result.top_score,
            "rounds": result.rounds,
            "sub_queries": list(result.sub_queries),
            "evidence_ids": [e.chunk_id for e in evidence],
            "refs": refs,
            "dropped_citations": result.dropped_citations,
            "retrieval_latency_ms": round(retriever.retrieval_time_ms - retrieval_ms_before, 1),
        }
    )
    if not item.unanswerable and item.query is not None:
        relevant = [ref_by_id[cid] for cid in item.query["relevant"]]
        arm.update(_metric_fields(refs, relevant, item.query_id, item.question))
    return arm, {
        "total_ms": elapsed_ms,
        "retrieval_calls": retriever.retrieval_calls - calls_before,
    }


def _summarize(records: Sequence[dict[str, Any]], arm_name: str) -> dict[str, Any]:
    positives = [row for row in records if not row["unanswerable"]]
    negatives = [row for row in records if row["unanswerable"]]
    arms = [row[arm_name] for row in records]
    pos_arms = [row[arm_name] for row in positives]
    neg_arms = [row[arm_name] for row in negatives]
    metric_rows = [row for row in pos_arms if "recall_at_k" in row]

    def _recall(key: str) -> float:
        return round(_mean([float(row["recall_at_k"][key]) for row in metric_rows]), 4)

    def _ndcg(key: str) -> float:
        return round(_mean([float(row["ndcg_at_k"][key]) for row in metric_rows]), 4)

    by_type: dict[str, Any] = {}
    for question_type in sorted({row["question_type"] for row in positives}):
        sub = [row for row in positives if row["question_type"] == question_type]
        sub_metrics = [row[arm_name] for row in sub if "recall_at_k" in row[arm_name]]
        full = sum(1 for row in sub_metrics if row.get("full_evidence_at_5") is True)
        by_type[question_type] = {
            "query_count": len(sub),
            "recall_at_1": round(_mean([float(item["recall_at_k"]["1"]) for item in sub_metrics]), 4),
            "recall_at_3": round(_mean([float(item["recall_at_k"]["3"]) for item in sub_metrics]), 4),
            "recall_at_5": round(_mean([float(item["recall_at_k"]["5"]) for item in sub_metrics]), 4),
            "mrr": round(_mean([float(item["mrr"]) for item in sub_metrics]), 4),
            "ndcg_at_5": round(_mean([float(item["ndcg_at_k"]["5"]) for item in sub_metrics]), 4),
            "full_evidence_at_5_count": full,
            "full_evidence_at_5_rate": round(full / len(sub_metrics), 4) if sub_metrics else 0.0,
        }

    refused_negatives = [arm for arm in neg_arms if arm["refused"] is True]
    refused_positives = [arm for arm in pos_arms if arm["refused"] is True]
    citation_rows = [row for row in pos_arms if row["citation_supported"] is not None]
    full_count = sum(1 for row in metric_rows if row.get("full_evidence_at_5") is True)
    latencies = sorted(float(row["latency_ms"]) for row in arms if float(row["latency_ms"]) > 0)
    retrieval_latencies = sorted(
        float(row["retrieval_latency_ms"])
        for row in arms
        if float(row["latency_ms"]) > 0 and "retrieval_latency_ms" in row
    )

    return {
        "query_count": len(positives),
        "negative_query_count": len(negatives),
        "recall_at_k": {"1": _recall("1"), "3": _recall("3"), "5": _recall("5")},
        "mrr": round(_mean([float(row["mrr"]) for row in metric_rows]), 4),
        "ndcg_at_k": {"1": _ndcg("1"), "3": _ndcg("3"), "5": _ndcg("5")},
        "full_evidence_at_5_count": full_count,
        "full_evidence_at_5_rate": round(full_count / len(metric_rows), 4) if metric_rows else 0.0,
        "by_question_type": by_type,
        "refusal_accuracy": round(len(refused_negatives) / len(negatives), 4) if negatives else 0.0,
        "missed_negative_ids": [
            row["query_id"] for row, arm in zip(negatives, neg_arms, strict=True) if arm["refused"] is not True
        ],
        "false_refusal_count": len(refused_positives),
        "false_refusal_rate": round(len(refused_positives) / len(positives), 4) if positives else 0.0,
        "false_refusal_ids": [
            row["query_id"] for row, arm in zip(positives, pos_arms, strict=True) if arm["refused"] is True
        ],
        "gold_answer_citation_support_rate": (
            round(sum(1 for row in citation_rows if row["citation_supported"]) / len(citation_rows), 4)
            if citation_rows
            else 0.0
        ),
        "citation_support_rate": (
            round(sum(1 for row in citation_rows if row["citation_supported"]) / len(citation_rows), 4)
            if citation_rows
            else 0.0
        ),
        "gold_answer_citation_checked_count": len(citation_rows),
        "citation_checked_count": len(citation_rows),
        "invalid_citation_ids": [
            row["query_id"]
            for row, arm in zip(records, arms, strict=True)
            if arm["citations_valid"] is False and not arm["error"]
        ],
        "dropped_citation_count": sum(int(arm.get("dropped_citations", 0)) for arm in arms),
        "error_ids": [row["query_id"] for row, arm in zip(records, arms, strict=True) if arm["error"]],
        "rounds": {
            "mean": round(_mean([float(row.get("rounds", 0)) for row in arms]), 4),
            "max": max((int(row.get("rounds", 0)) for row in arms), default=0),
            "multi_round_count": sum(1 for row in arms if int(row.get("rounds", 0)) > 1),
        },
        "uncertain_count": sum(1 for row in arms if row.get("sufficient") is False),
        "latency_ms": {
            "p50": round(live_eval._percentile(latencies, 0.5), 1),
            "p95": round(live_eval._percentile(latencies, 0.95), 1),
            "retrieval_p50": round(live_eval._percentile(retrieval_latencies, 0.5), 1),
            "retrieval_p95": round(live_eval._percentile(retrieval_latencies, 0.95), 1),
        },
    }


def _compare(baseline: dict[str, Any], loop: dict[str, Any]) -> dict[str, Any]:
    base_by_type = baseline["by_question_type"].get("multi_hop", {})
    loop_by_type = loop["by_question_type"].get("multi_hop", {})
    improvements: list[str] = []
    regressions: list[str] = []
    multi_hop_full_base = int(base_by_type.get("full_evidence_at_5_count", 0))
    multi_hop_full_loop = int(loop_by_type.get("full_evidence_at_5_count", 0))
    primary_improved = multi_hop_full_loop > multi_hop_full_base or (
        multi_hop_full_loop == multi_hop_full_base
        and float(loop_by_type.get("ndcg_at_5", 0.0)) > float(base_by_type.get("ndcg_at_5", 0.0))
    )
    if multi_hop_full_loop > multi_hop_full_base:
        improvements.append(f"multi_hop full-evidence@5 {multi_hop_full_base}->{multi_hop_full_loop}")
    if float(loop_by_type.get("ndcg_at_5", 0.0)) > float(base_by_type.get("ndcg_at_5", 0.0)):
        improvements.append(f"multi_hop nDCG@5 {base_by_type.get('ndcg_at_5')}->{loop_by_type.get('ndcg_at_5')}")
    if loop["recall_at_k"]["5"] < baseline["recall_at_k"]["5"]:
        regressions.append(f"overall Recall@5 {baseline['recall_at_k']['5']}->{loop['recall_at_k']['5']}")
    if loop["full_evidence_at_5_count"] < baseline["full_evidence_at_5_count"]:
        regressions.append(
            f"overall full-evidence@5 {baseline['full_evidence_at_5_count']}->{loop['full_evidence_at_5_count']}"
        )
    if loop["false_refusal_rate"] > 0.10 or loop["false_refusal_count"] > baseline["false_refusal_count"] + 1:
        regressions.append(f"false_refusal {baseline['false_refusal_count']}->{loop['false_refusal_count']}")
    citation_floor = baseline["citation_support_rate"] - 1 / max(1, baseline["citation_checked_count"])
    if loop["citation_support_rate"] < citation_floor:
        regressions.append(
            f"gold_answer_citation_support {baseline['citation_support_rate']}->{loop['citation_support_rate']}"
        )
    if loop["error_ids"]:
        regressions.append(f"loop errors: {loop['error_ids']}")
    keep = bool(primary_improved and not regressions)
    return {
        "primary_improved": primary_improved,
        "improvements": improvements,
        "regressions": regressions,
        "keep": keep,
    }


def _usage_snapshot(chat: DashScopeChat) -> dict[str, Any]:
    by_tag = {tag: usage.to_dict() for tag, usage in sorted(chat.usage.items())}
    total_calls = sum(item["calls"] for item in by_tag.values())
    prompt = sum(item["prompt_tokens"] for item in by_tag.values())
    completion = sum(item["completion_tokens"] for item in by_tag.values())
    return {
        "by_tag": by_tag,
        "total": {
            "calls": total_calls,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
        "note": "取接口返回的真实 usage，非估算",
    }


def _usage_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    by_tag: dict[str, Any] = {}
    for tag, usage in after["by_tag"].items():
        prior = before["by_tag"].get(tag, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "failures": 0})
        diff = {
            key: int(usage[key]) - int(prior[key])
            for key in ("calls", "prompt_tokens", "completion_tokens", "failures")
        }
        if diff["calls"] or diff["failures"]:
            by_tag[tag] = diff
    total = {
        key: int(after["total"][key]) - int(before["total"][key])
        for key in ("calls", "prompt_tokens", "completion_tokens", "total_tokens")
    }
    return {"by_tag": by_tag, "total": total}


async def _run_review_demo(
    items: Sequence[_QuestionItem],
    *,
    analyzer: LLMQueryAnalyzer,
    rewriter: LLMQueryRewriter,
    answerer: LLMAnswerer,
    retriever: _ServiceRetriever,
    checkpointer: Any,
    run_id: str,
    max_rounds: int,
    top_k: int,
    support_threshold: float,
) -> dict[str, Any]:
    """真实端点上演示 `interrupt` 挂起 / 同线程续跑 / 新线程拒绝。

    选第一个在 `on_insufficient="review"` 下会挂起的题（先试无答案题——证据不足是常态）。
    """
    graph = AgenticRagGraph(
        retriever=retriever,
        analyzer=analyzer,
        rewriter=rewriter,
        answerer=answerer,
        max_rounds=max_rounds,
        support_threshold=support_threshold,
        top_k=top_k,
        on_insufficient="review",
        checkpointer=checkpointer,
    )
    candidates = [item for item in items if item.unanswerable] + [item for item in items if not item.unanswerable]
    for item in candidates:
        approve_thread = f"review-demo:{run_id}:{item.query_id}:approve"
        reject_thread = f"review-demo:{run_id}:{item.query_id}:reject"
        paused = await graph.run(item.question, thread_id=approve_thread)
        if paused.pending_review is None:
            if checkpointer is not None:
                await checkpointer.adelete_thread(approve_thread)
            continue
        resumed = await graph.run(item.question, thread_id=approve_thread, resume=True, resume_value={"approved": True})
        if checkpointer is not None:
            await checkpointer.adelete_thread(approve_thread)
        await graph.run(item.question, thread_id=reject_thread)
        rejected = await graph.run(
            item.question, thread_id=reject_thread, resume=True, resume_value={"approved": False}
        )
        if checkpointer is not None:
            await checkpointer.adelete_thread(reject_thread)
        return {
            "executed": True,
            "query_id": item.query_id,
            "question": item.question,
            "question_type": item.question_type,
            "pending_review": paused.pending_review,
            "rounds_before_review": paused.rounds,
            "sub_queries": list(paused.sub_queries),
            "approved": {
                "refused": resumed.refused,
                "answer": resumed.answer[:200],
                "citations": list(resumed.citations),
                "history_nodes": [event["node"] for event in resumed.history],
            },
            "rejected": {
                "refused": rejected.refused,
                "answer": rejected.answer[:200],
                "citations": list(rejected.citations),
                "history_nodes": [event["node"] for event in rejected.history],
            },
        }
    return {"executed": False, "reason": "所有候选题在 review 策略下证据均充分，未触发挂起"}


async def run_closed_loop_eval(
    *,
    dsn: str,
    catalog_path: Path = CATALOG_PATH,
    table: str = live_eval.REAL_TABLE,
    seed: bool = True,
    top_k: int = EVIDENCE_TOP_K,
    support_threshold: float = SUPPORT_THRESHOLD,
    max_rounds: int = MAX_ROUNDS,
    review_demo: bool = True,
) -> dict[str, Any]:
    api_key = _api_key()
    if not api_key:
        raise ClosedLoopEvalError("需要 DOCQA_ANSWER_API_KEY 或 DASHSCOPE_API_KEY")
    catalog = live_eval.load_catalog(catalog_path)
    rows = live_eval.iter_chunks(catalog)
    embedder = _build_embedder()
    reranker = _build_reranker()
    if seed:
        await live_eval.prepare_store(dsn, table, catalog, embedder)
    service = live_eval.build_service(dsn, table, embedder, reranker, top_k)
    scopes = live_eval.document_scopes(catalog)
    by_ref = {(str(row["document_uuid"]), int(row["chunk_index"])): str(row["chunk_id"]) for row in rows}
    content_by_id = {str(row["chunk_id"]): str(row["content"]) for row in rows}
    ref_by_id = {str(row["chunk_id"]): (str(row["document_uuid"]), int(row["chunk_index"])) for row in rows}
    items = _items(catalog)

    settings = Settings(_env_file=None, pg_dsn=dsn)
    checkpointer = build_checkpointer(settings)
    await setup_checkpointer(checkpointer)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")

    records: list[dict[str, Any]] = []
    base_totals: list[float] = []
    loop_totals: list[float] = []
    review_result: dict[str, Any] = {"executed": False}
    usage_main: dict[str, Any] = {}
    usage_review: dict[str, Any] = {}

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            chat = DashScopeChat(client, api_key=api_key, base_url=ANSWER_BASE_URL, model=ANSWER_MODEL)
            analyzer = LLMQueryAnalyzer(chat)
            rewriter = LLMQueryRewriter(chat)
            base_answerer = LLMAnswerer(chat, tag="baseline_answer")
            loop_answerer = LLMAnswerer(chat, tag="loop_answer")
            retriever = _ServiceRetriever(service, scopes, by_ref, content_by_id)
            graph = AgenticRagGraph(
                retriever=retriever,
                analyzer=analyzer,
                rewriter=rewriter,
                answerer=loop_answerer,
                max_rounds=max_rounds,
                support_threshold=support_threshold,
                top_k=top_k,
                on_insufficient="answer",
                checkpointer=checkpointer,
            )

            for item in items:
                base_arm, base_timing = await _run_baseline(
                    item,
                    service=service,
                    scopes=scopes,
                    by_ref=by_ref,
                    content_by_id=content_by_id,
                    ref_by_id=ref_by_id,
                    answerer=base_answerer,
                )
                loop_arm, loop_timing = await _run_loop(
                    item,
                    graph=graph,
                    retriever=retriever,
                    checkpointer=checkpointer,
                    thread_prefix=f"closed-loop:{run_id}",
                    ref_by_id=ref_by_id,
                )
                base_totals.append(float(base_timing["total_ms"]))
                loop_totals.append(float(loop_timing["total_ms"]))
                records.append(
                    {
                        "query_id": item.query_id,
                        "question": item.question,
                        "question_type": item.question_type,
                        "unanswerable": item.unanswerable,
                        "baseline": base_arm,
                        "closed_loop": loop_arm,
                    }
                )

            usage_main = _usage_snapshot(chat)
            mechanism_main = {
                "understand_fallbacks": analyzer.fallbacks,
                "rewrite_fallbacks": rewriter.fallbacks,
                "retrieval_calls_total": retriever.retrieval_calls,
                "retrieval_retries_total": retriever.retries,
            }
            if review_demo:
                review_answerer = LLMAnswerer(chat, tag="review_answer")
                before_review = copy.deepcopy(_usage_snapshot(chat))
                review_result = await _run_review_demo(
                    items,
                    analyzer=analyzer,
                    rewriter=rewriter,
                    answerer=review_answerer,
                    retriever=retriever,
                    checkpointer=checkpointer,
                    run_id=run_id,
                    max_rounds=max_rounds,
                    top_k=top_k,
                    support_threshold=support_threshold,
                )
                usage_after = _usage_snapshot(chat)
                usage_review = _usage_delta(before_review, usage_after)
    finally:
        await close_checkpointer(checkpointer)

    baseline_summary = _summarize(records, "baseline")
    loop_summary = _summarize(records, "closed_loop")
    comparison = _compare(baseline_summary, loop_summary)
    params = {
        "support_threshold": support_threshold,
        "max_rounds": max_rounds,
        "top_k": top_k,
        "on_insufficient": "answer",
        "max_rewrite_queries": 2,
        "answer_model": ANSWER_MODEL,
        "answer_base_url": ANSWER_BASE_URL,
        "answer_temperature": 0,
        "answer_max_tokens": 512,
    }
    return {
        "suite": "closed_loop",
        "protocol": PROTOCOL_DOC,
        "model": ANSWER_MODEL,
        "top_k": top_k,
        "store": "pg",
        "table": table,
        "catalog_version": catalog["version"],
        "catalog_verification": live_eval.verification_summary(catalog),
        "run_config": {"suite": "closed_loop", "protocol": PROTOCOL_DOC, "params": params},
        "params": params,
        "baseline": baseline_summary,
        "closed_loop": loop_summary,
        "comparison": comparison,
        "decision": {
            "keep": comparison["keep"],
            "rule": "预注册 §6：主终点改善且无回归才保留；否则判无收益",
            "improvements": comparison["improvements"],
            "regressions": comparison["regressions"],
            "primary_improved": comparison["primary_improved"],
        },
        "review_demo": review_result,
        "cost": {"main": usage_main, "review_demo": usage_review},
        "mechanism": {
            **mechanism_main,
            "review_demo_retrieval_calls": retriever.retrieval_calls - mechanism_main["retrieval_calls_total"],
        },
        "git_sha": live_eval._git_sha(),
        "_records": records,
    }


def _run_async(coro: Any) -> Any:
    """Windows 上 psycopg 异步连接必须跑在 SelectorEventLoop（默认 Proactor 会直接拒绝）。

    WSL/Linux 行为不变；CLI 与测试入口都走同一条路径，避免「Linux 能跑、Windows 跑不了」。
    """
    if sys.platform == "win32":
        if sys.version_info >= (3, 12):
            return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    return asyncio.run(coro)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docqa_ai.eval.closed_loop", description="S4 Agentic RAG 闭环对照评测")
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--top-k", type=int, default=EVIDENCE_TOP_K)
    parser.add_argument("--no-seed", action="store_true", help="复用库中已有向量（不重建）")
    parser.add_argument("--no-review-demo", action="store_true", help="跳过 interrupt 演示")
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("--enforce-decision", action="store_true", help="按预注册判定不保留时非零退出")
    args = parser.parse_args(list(argv) if argv is not None else None)

    dsn = os.getenv("DOCQA_EVAL_PG_DSN", "").strip()
    if not dsn:
        print("需要 DOCQA_EVAL_PG_DSN（真实 PG 连接串）", file=sys.stderr)
        return 2
    try:
        payload = _run_async(
            run_closed_loop_eval(
                dsn=dsn,
                catalog_path=args.catalog,
                seed=not args.no_seed,
                top_k=args.top_k,
                review_demo=not args.no_review_demo,
            )
        )
    except ClosedLoopEvalError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    directory = live_eval.write_run_record(payload, runs_dir=args.runs_dir)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        base = payload["baseline"]
        loop = payload["closed_loop"]
        print(f"run: {directory}")
        for name, summary in (("baseline", base), ("loop", loop)):
            mh = summary["by_question_type"].get("multi_hop", {})
            print(
                f"[{name}] R@1={summary['recall_at_k']['1']} R@5={summary['recall_at_k']['5']} "
                f"MRR={summary['mrr']} nDCG@5={summary['ndcg_at_k']['5']} "
                f"full@5={summary['full_evidence_at_5_count']}/{summary['query_count']} "
                f"refusal={summary['refusal_accuracy']} false_refusal={summary['false_refusal_count']} "
                f"gold_answer_cite_support={summary['citation_support_rate']} rounds_mean={summary['rounds']['mean']} "
                f"latency_p50={summary['latency_ms']['p50']}ms"
            )
            print(
                f"  multi_hop: n={mh.get('query_count')} full@5={mh.get('full_evidence_at_5_count')} "
                f"R@1={mh.get('recall_at_1')} R@3={mh.get('recall_at_3')} R@5={mh.get('recall_at_5')} "
                f"nDCG@5={mh.get('ndcg_at_5')}"
            )
        print(
            f"decision: keep={payload['decision']['keep']} improvements={payload['decision']['improvements']} "
            f"regressions={payload['decision']['regressions']}"
        )
        print(f"cost_main: {payload['cost']['main']['total']}")
        print(f"review_demo: executed={payload['review_demo'].get('executed')}")

    if args.enforce_decision:
        return 0 if payload["decision"]["keep"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
