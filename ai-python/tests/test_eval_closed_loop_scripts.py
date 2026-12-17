"""闭环对照与三臂评测脚本（closed_loop.py）：逐题运行、汇总判定、用量账本与 CLI。

真实闭环评测需要 PG + 外部模型；这里用替身服务/图/检查点逐条走通
「无块、作答异常、图异常、检查点清理失败、review 演示、空记录、各类回归」
这些分支，防止脚本在真实跑分时把异常题算丢或把回归判成保留。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from docqa_ai.agent.rag_graph import RagEvidence, RagResult
from docqa_ai.agent.rag_llm import LLMUsage
from docqa_ai.eval import closed_loop


def _catalog() -> dict[str, Any]:
    return {
        "version": "test-loop",
        "documents": [{"document_id": "d1", "chunks": [{"chunk_id": "c1", "chunk_index": 0, "text": "第一段"}]}],
        "queries": [
            {
                "query_id": "q1",
                "question": "问题一",
                "question_type": "multi_hop",
                "relevant": ["c1"],
                "gold_answer": "第一段",
                "human_label": True,
                "label_status": "human_verified",
            },
            {
                "query_id": "q2",
                "question": "问题二",
                "question_type": "single_hop",
                "relevant": ["c1"],
                "gold_answer": "第一段",
                "citation_check": False,
                "human_label": True,
                "label_status": "human_verified",
            },
        ],
        "negative_queries": [
            {
                "query_id": "n1",
                "question": "无答案",
                "human_label": True,
                "label_status": "human_verified",
            },
            {
                "query_id": "n2",
                "question": "无答案二",
                "question_type": "negative_custom",
                "human_label": True,
                "label_status": "human_verified",
            },
        ],
    }


def _items() -> list[closed_loop._QuestionItem]:
    return closed_loop._items(_catalog())


class _Chunk:
    def __init__(self, document_id: str, chunk_index: int, content: str = "块正文", score: float = 0.7) -> None:
        self.document_id = document_id
        self.chunk_index = chunk_index
        self.content = content
        self.score = score


class _Retrieved:
    def __init__(self, chunks: list[_Chunk]) -> None:
        self.chunks = chunks


class _Answerer:
    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc

    async def answer(self, question: str, texts: list[str]) -> Any:
        if self.exc is not None:
            raise self.exc
        return self.result


async def test_service_retriever_maps_chunks_and_skips_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_retrieve(service: Any, query: str, scopes: Any) -> tuple[_Retrieved, int]:
        return (
            _Retrieved(
                [
                    _Chunk("d1", 9),
                    _Chunk("d1", 0, content="原块正文", score=0.8),
                    _Chunk("d1", 1, content="未登记正文", score=0.6),
                ]
            ),
            2,
        )

    monkeypatch.setattr(closed_loop.live_eval, "retrieve_with_retry", fake_retrieve)
    retriever = closed_loop._ServiceRetriever(
        object(),
        ["scope"],
        {("d1", 0): "c1", ("d1", 1): "c2"},
        {"c1": "覆盖后的正文"},
    )
    evidences = await retriever.retrieve("问题")

    assert retriever.retrieval_calls == 1
    assert retriever.retries == 2
    assert retriever.retrieval_time_ms >= 0.0
    assert [(e.chunk_id, e.rank, e.content) for e in evidences] == [
        ("c1", 2, "覆盖后的正文"),
        ("c2", 3, "未登记正文"),
    ]
    assert evidences[0].document_id == "d1"
    assert evidences[0].score == 0.8


def test_items_and_pure_helpers() -> None:
    items = _items()
    assert [item.query_id for item in items] == ["q1", "q2", "n1", "n2"]
    assert items[2].question_type == "unanswerable"
    assert items[3].question_type == "negative_custom"
    assert items[2].unanswerable is True and items[2].query is None
    assert closed_loop._mean([]) == 0.0
    assert closed_loop._mean([1.0, 3.0]) == 2.0

    fields = closed_loop._metric_fields([("d1", 0)], [("d1", 0)], "q1", "问题")
    assert fields["full_evidence_at_5"] is True
    assert fields["recall_at_k"]["5"] == 1.0
    empty_fields = closed_loop._metric_fields([], [], "q1", "问题")
    assert empty_fields["full_evidence_at_5"] is None

    assert closed_loop._citation_valid([1, 2], 2) is True
    assert closed_loop._citation_valid([0], 2) is False
    assert closed_loop._empty_answer_arm()["refused"] is True


def test_supported_branches() -> None:
    answerable = closed_loop._QuestionItem(
        query_id="q1",
        question="问题",
        question_type="single_hop",
        unanswerable=False,
        query={"gold_answer": "第一段"},
    )
    assert closed_loop._supported(answerable, ["第一段 100 元"], [1], refused=False) is True
    assert closed_loop._supported(answerable, ["第一段 100 元"], [], refused=False) is False
    assert closed_loop._supported(answerable, ["第一段"], [1], refused=True) is None
    assert closed_loop._supported(answerable, ["第一段"], [9], refused=False) is False

    nocitation = closed_loop._QuestionItem(
        query_id="q2",
        question="问题",
        question_type="single_hop",
        unanswerable=False,
        query={"gold_answer": "第一段", "citation_check": False},
    )
    assert closed_loop._supported(nocitation, ["第一段"], [1], refused=False) is None
    unanswerable = closed_loop._QuestionItem(
        query_id="n1", question="无答案", question_type="unanswerable", unanswerable=True, query=None
    )
    assert closed_loop._supported(unanswerable, ["第一段"], [1], refused=False) is None
    assert closed_loop._supported(answerable, ["第一段"], [1], refused=True) is None
    assert closed_loop._supported(answerable, ["第一段"], [0], refused=False) is False
    assert closed_loop._supported(answerable, [], [1], refused=False) is False


async def test_run_baseline_covers_answer_error_and_no_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = _items()
    ref_by_id = {"c1": ("d1", 0), "c2": ("d1", 1)}
    by_ref = {("d1", 0): "c1", ("d1", 1): "c2"}
    content_by_id = {"c1": "第一段 100 元", "c2": "第二段"}

    async def fake_retrieve(service: Any, question: str, scopes: Any) -> tuple[_Retrieved, int]:
        return _Retrieved([_Chunk("d1", 0)]), 1

    monkeypatch.setattr(closed_loop.live_eval, "retrieve_with_retry", fake_retrieve)

    verdict = SimpleNamespace(refused=False, answer="第一段", citations=[1])
    arm, timing = await closed_loop._run_baseline(
        items[0],
        service=object(),
        scopes=[],
        by_ref=by_ref,
        content_by_id=content_by_id,
        ref_by_id=ref_by_id,
        answerer=_Answerer(verdict),
    )
    assert arm["citations_valid"] is True
    assert arm["citation_supported"] is True
    assert arm["error"] == ""
    assert arm["full_evidence_at_5"] is True
    assert arm["retrieval_retries"] == 1
    assert timing["total_ms"] >= timing["retrieval_ms"]

    failing = await closed_loop._run_baseline(
        items[0],
        service=object(),
        scopes=[],
        by_ref=by_ref,
        content_by_id=content_by_id,
        ref_by_id=ref_by_id,
        answerer=_Answerer(exc=RuntimeError("model down")),
    )
    assert failing[0]["refused"] is None
    assert "RuntimeError: model down" in failing[0]["error"]
    assert failing[0]["citations_valid"] is False

    async def fake_empty(service: Any, question: str, scopes: Any) -> tuple[_Retrieved, int]:
        return _Retrieved([]), 0

    monkeypatch.setattr(closed_loop.live_eval, "retrieve_with_retry", fake_empty)
    empty_answerable, timing_empty = await closed_loop._run_baseline(
        items[0],
        service=object(),
        scopes=[],
        by_ref=by_ref,
        content_by_id=content_by_id,
        ref_by_id=ref_by_id,
        answerer=_Answerer(verdict),
    )
    assert empty_answerable["refused"] is True
    assert empty_answerable["full_evidence_at_5"] is False
    assert timing_empty["total_ms"] == timing_empty["retrieval_ms"]

    empty_negative, _ = await closed_loop._run_baseline(
        items[2],
        service=object(),
        scopes=[],
        by_ref=by_ref,
        content_by_id=content_by_id,
        ref_by_id=ref_by_id,
        answerer=_Answerer(verdict),
    )
    assert "recall_at_k" not in empty_negative

    async def fake_retrieve_ok(service: Any, question: str, scopes: Any) -> tuple[_Retrieved, int]:
        return _Retrieved([_Chunk("d1", 0)]), 0

    monkeypatch.setattr(closed_loop.live_eval, "retrieve_with_retry", fake_retrieve_ok)
    neg_arm, _ = await closed_loop._run_baseline(
        items[2],
        service=object(),
        scopes=[],
        by_ref=by_ref,
        content_by_id=content_by_id,
        ref_by_id=ref_by_id,
        answerer=_Answerer(SimpleNamespace(refused=True, answer="", citations=())),
    )
    assert "recall_at_k" not in neg_arm
    assert neg_arm["refused"] is True


class _Checkpointer:
    def __init__(self, *, fail: bool = False) -> None:
        self.deleted: list[str] = []
        self.fail = fail

    async def adelete_thread(self, thread_id: str) -> None:
        if self.fail:
            raise RuntimeError("cleanup failed")
        self.deleted.append(thread_id)


class _Graph:
    def __init__(self, result: Any = None, exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.calls: list[tuple[str, str]] = []

    async def run(self, question: str, *, thread_id: str) -> Any:
        self.calls.append((question, thread_id))
        if self.exc is not None:
            raise self.exc
        return self.result


def _result(**overrides: Any) -> RagResult:
    base: dict[str, Any] = {
        "question": "问题一",
        "answer": "第一段 100 元",
        "citations": (1,),
        "refused": False,
        "sufficient": True,
        "top_score": 0.9,
        "rounds": 2,
        "sub_queries": ("子问题",),
        "evidence": (
            RagEvidence(chunk_id="c1", document_id="d1", chunk_index=0, content="第一段 100 元", score=0.9, rank=1),
        ),
        "history": (),
        "pending_review": None,
        "dropped_citations": 0,
    }
    base.update(overrides)
    return RagResult(**base)


def _retriever_stub() -> Any:
    return SimpleNamespace(retrieval_calls=1, retrieval_time_ms=5.0)


async def test_run_loop_success_error_and_checkpoint_cleanup() -> None:
    items = _items()
    ref_by_id = {"c1": ("d1", 0)}
    checkpointer = _Checkpointer(fail=True)

    arm, timing = await closed_loop._run_loop(
        items[0],
        graph=_Graph(_result()),
        retriever=_retriever_stub(),
        checkpointer=checkpointer,
        thread_prefix="t",
        ref_by_id=ref_by_id,
    )
    assert arm["refused"] is False
    assert arm["citations_valid"] is True
    assert arm["citation_supported"] is True
    assert arm["rounds"] == 2
    assert arm["evidence_ids"] == ["c1"]
    assert arm["full_evidence_at_5"] is True
    assert timing["total_ms"] >= 0.0
    assert checkpointer.deleted == []  # 清理失败被吞掉，不影响该题结果

    error_arm, error_timing = await closed_loop._run_loop(
        items[0],
        graph=_Graph(exc=RuntimeError("graph boom")),
        retriever=_retriever_stub(),
        checkpointer=None,
        thread_prefix="t",
        ref_by_id=ref_by_id,
    )
    assert "RuntimeError: graph boom" in error_arm["error"]
    assert error_arm["refused"] is None
    assert "recall_at_k" not in error_arm
    assert error_timing["retrieval_calls"] == 0

    neg_arm, _ = await closed_loop._run_loop(
        items[2],
        graph=_Graph(_result(refused=True, answer="", citations=(), dropped_citations=1)),
        retriever=_retriever_stub(),
        checkpointer=_Checkpointer(),
        thread_prefix="t",
        ref_by_id=ref_by_id,
    )
    assert neg_arm["citations_valid"] is False
    assert "recall_at_k" not in neg_arm
    assert neg_arm["dropped_citations"] == 1


def test_summarize_handles_empty_and_mixed_records() -> None:
    empty = closed_loop._summarize([], "baseline")
    assert empty["query_count"] == 0
    assert empty["recall_at_k"] == {"1": 0.0, "3": 0.0, "5": 0.0}
    assert empty["rounds"] == {"mean": 0.0, "max": 0, "multi_round_count": 0}
    assert empty["latency_ms"]["p50"] == 0.0

    def arm(**overrides: Any) -> dict[str, Any]:
        base = {
            "refused": False,
            "citations_valid": True,
            "citation_supported": True,
            "error": "",
            "latency_ms": 10.0,
            "rounds": 1,
            "sufficient": True,
            "retrieval_latency_ms": 3.0,
            "recall_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
            "mrr": 1.0,
            "ndcg_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
            "full_evidence_at_5": True,
        }
        base.update(overrides)
        return base

    records = [
        {
            "query_id": "q1",
            "question_type": "multi_hop",
            "unanswerable": False,
            "baseline": arm(latency_ms=0.0, retrieval_latency_ms=0.0, rounds=2, sufficient=False),
        },
        {
            "query_id": "q2",
            "question_type": "multi_hop",
            "unanswerable": False,
            "baseline": arm(citations_valid=False, error="boom", citation_supported=False, full_evidence_at_5=False),
        },
        {
            "query_id": "q3",
            "question_type": "empty_metrics",
            "unanswerable": False,
            "baseline": {
                "refused": False,
                "citations_valid": False,
                "citation_supported": None,
                "error": "",
                "latency_ms": 5.0,
                "rounds": 0,
                "sufficient": True,
            },
        },
        {
            "query_id": "n1",
            "question_type": "unanswerable",
            "unanswerable": True,
            "baseline": {
                "refused": None,
                "citations_valid": True,
                "citation_supported": None,
                "error": "",
                "latency_ms": 2.0,
                "rounds": 0,
                "sufficient": True,
            },
        },
    ]
    summary = closed_loop._summarize(records, "baseline")
    assert summary["query_count"] == 3
    assert summary["negative_query_count"] == 1
    assert summary["refusal_accuracy"] == 0.0
    assert summary["missed_negative_ids"] == ["n1"]
    assert summary["invalid_citation_ids"] == ["q3"]
    assert summary["error_ids"] == ["q2"]
    assert summary["by_question_type"]["empty_metrics"]["full_evidence_at_5_rate"] == 0.0
    assert summary["by_question_type"]["multi_hop"]["full_evidence_at_5_count"] == 1
    assert summary["rounds"]["max"] == 2 and summary["rounds"]["multi_round_count"] == 1
    assert summary["uncertain_count"] == 1
    assert summary["citation_support_rate"] == 0.5
    assert summary["latency_ms"]["retrieval_p95"] >= 0.0


def _summary(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "by_question_type": {"multi_hop": {"full_evidence_at_5_count": 1, "ndcg_at_5": 0.5}},
        "recall_at_k": {"1": 0.5, "3": 0.5, "5": 0.8},
        "full_evidence_at_5_count": 2,
        "false_refusal_rate": 0.0,
        "false_refusal_count": 0,
        "citation_support_rate": 1.0,
        "citation_checked_count": 2,
        "error_ids": [],
    }
    base.update(overrides)
    return base


def test_compare_primary_imp_ndcg_and_regression_rules() -> None:
    base = _summary()
    loop = _summary(
        by_question_type={"multi_hop": {"full_evidence_at_5_count": 1, "ndcg_at_5": 0.7}},
    )
    result = closed_loop._compare(base, loop)
    assert result["primary_improved"] is True
    assert any("nDCG@5" in item for item in result["improvements"])
    assert result["regressions"] == []
    assert result["keep"] is True

    full_base = _summary(by_question_type={"multi_hop": {"full_evidence_at_5_count": 0, "ndcg_at_5": 0.7}})
    full_loop = _summary(
        by_question_type={"multi_hop": {"full_evidence_at_5_count": 1, "ndcg_at_5": 0.7}},
        full_evidence_at_5_count=1,
        false_refusal_rate=0.2,
        false_refusal_count=0,
        citation_support_rate=0.4,
        error_ids=["q1"],
    )
    bad = closed_loop._compare(full_base, full_loop)
    assert bad["primary_improved"] is True
    assert bad["keep"] is False
    text = "\n".join(bad["regressions"])
    assert "multi_hop full-evidence@5" in "\n".join(bad["improvements"])
    assert "overall full-evidence@5" in text
    assert "false_refusal" in text
    assert "gold_answer_citation_support" in text
    assert "loop errors" in text

    flat = closed_loop._compare(_summary(), _summary())
    assert flat["primary_improved"] is False
    assert flat["keep"] is False


def test_usage_snapshot_and_delta_tracks_failures_and_skips_noop_tags() -> None:
    chat = SimpleNamespace(
        usage={
            "b": LLMUsage(calls=2, prompt_tokens=30, completion_tokens=10, failures=1),
            "a": LLMUsage(calls=1, prompt_tokens=10, completion_tokens=5, failures=0),
        }
    )
    snapshot = closed_loop._usage_snapshot(chat)  # type: ignore[arg-type]
    assert list(snapshot["by_tag"]) == ["a", "b"]
    assert snapshot["total"] == {
        "calls": 3,
        "prompt_tokens": 40,
        "completion_tokens": 15,
        "total_tokens": 55,
    }

    before = {
        "by_tag": {
            "a": {"calls": 1, "prompt_tokens": 10, "completion_tokens": 5, "failures": 0},
            "gone": {"calls": 1, "prompt_tokens": 1, "completion_tokens": 1, "failures": 0},
        },
        "total": {"calls": 2, "prompt_tokens": 11, "completion_tokens": 6, "total_tokens": 17},
    }
    after = {
        "by_tag": {
            "a": {"calls": 2, "prompt_tokens": 20, "completion_tokens": 10, "failures": 0},
            "b": {"calls": 1, "prompt_tokens": 5, "completion_tokens": 1, "failures": 0},
            "c": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "failures": 0},
            "d": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "failures": 1},
        },
        "total": {"calls": 3, "prompt_tokens": 25, "completion_tokens": 11, "total_tokens": 36},
    }
    delta = closed_loop._usage_delta(before, after)
    assert set(delta["by_tag"]) == {"a", "b", "d"}
    assert delta["by_tag"]["b"]["calls"] == 1
    assert delta["by_tag"]["d"]["failures"] == 1
    assert delta["total"]["total_tokens"] == 19


class _ScriptedGraph:
    script: list[Any] = []
    instances: list[Any] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.calls: list[tuple[str, bool, Any]] = []
        _ScriptedGraph.instances.append(self)

    async def run(self, question: str, *, thread_id: str, resume: bool = False, resume_value: Any = None) -> Any:
        self.calls.append((thread_id, resume, resume_value))
        return _ScriptedGraph.script.pop(0)


async def test_run_review_demo_executes_and_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(closed_loop, "AgenticRagGraph", _ScriptedGraph)
    items = _items()
    paused = SimpleNamespace(pending_review=None, rounds=1, sub_queries=())
    review_paused = SimpleNamespace(pending_review={"node": "answer"}, rounds=2, sub_queries=("子问题",))
    resumed = SimpleNamespace(
        refused=False, answer="已批准的回答", citations=[1], history=[{"node": "rewrite"}, {"node": "answer"}]
    )
    rejected = SimpleNamespace(refused=True, answer="", citations=[], history=[{"node": "review"}])
    _ScriptedGraph.script = [paused, review_paused, resumed, rejected, rejected]
    _ScriptedGraph.instances = []
    checkpointer = _Checkpointer()

    demo = await closed_loop._run_review_demo(
        items,
        analyzer=object(),
        rewriter=object(),
        answerer=object(),
        retriever=_retriever_stub(),
        checkpointer=checkpointer,
        run_id="r1",
        max_rounds=2,
        top_k=5,
        support_threshold=0.5,
    )
    assert demo["executed"] is True
    assert demo["query_id"] == "n2"
    assert demo["approved"]["answer"] == "已批准的回答"
    assert demo["approved"]["history_nodes"] == ["rewrite", "answer"]
    assert demo["rejected"]["refused"] is True
    assert _ScriptedGraph.instances[0].kwargs["on_insufficient"] == "review"
    assert len(checkpointer.deleted) == 3

    _ScriptedGraph.script = [paused, paused, paused, paused]
    monkeypatch.setattr(closed_loop, "AgenticRagGraph", _ScriptedGraph)
    none_demo = await closed_loop._run_review_demo(
        items,
        analyzer=object(),
        rewriter=object(),
        answerer=object(),
        retriever=_retriever_stub(),
        checkpointer=None,
        run_id="r2",
        max_rounds=2,
        top_k=5,
        support_threshold=0.5,
    )
    assert none_demo == {"executed": False, "reason": "所有候选题在 review 策略下证据均充分，未触发挂起"}


class _FakeChat:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.usage: dict[str, LLMUsage] = {"loop_answer": LLMUsage(calls=1, prompt_tokens=2, completion_tokens=1)}


class _FakeAnalyzer:
    def __init__(self, chat: Any) -> None:
        self.fallbacks = 0


class _FakeRewriter:
    def __init__(self, chat: Any) -> None:
        self.fallbacks = 1


class _FakeAnswerer:
    def __init__(self, chat: Any, tag: str = "") -> None:
        self.tag = tag


class _FakeLoopGraph:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


def _arm_dict(*, refused: bool, full: bool = True, supported: bool | None = True) -> dict[str, Any]:
    return {
        "refused": refused,
        "citations_valid": True,
        "citation_supported": supported,
        "error": "",
        "latency_ms": 10.0,
        "rounds": 1,
        "sufficient": True,
        "retrieval_latency_ms": 2.0,
        "recall_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
        "mrr": 1.0,
        "ndcg_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
        "full_evidence_at_5": full,
        "dropped_citations": 0,
        "evidence_ids": ["c1"],
        "refs": [("d1", 0)],
    }


async def test_run_closed_loop_eval_wires_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(closed_loop, "_api_key", lambda: "")
    with pytest.raises(closed_loop.ClosedLoopEvalError, match="DOCQA_ANSWER_API_KEY"):
        await closed_loop.run_closed_loop_eval(dsn="postgresql://fake")

    catalog = _catalog()
    monkeypatch.setattr(closed_loop, "_api_key", lambda: "sk-test")
    monkeypatch.setattr(closed_loop.live_eval, "load_catalog", lambda path: catalog)
    monkeypatch.setattr(closed_loop, "_build_embedder", lambda: SimpleNamespace(aclose=None))
    monkeypatch.setattr(closed_loop, "_build_reranker", lambda: SimpleNamespace(aclose=None))
    prepared: list[str] = []

    async def fake_prepare(dsn: str, table: str, cat: dict[str, Any], embedder: Any) -> None:
        prepared.append(table)

    monkeypatch.setattr(closed_loop.live_eval, "prepare_store", fake_prepare)
    monkeypatch.setattr(closed_loop.live_eval, "build_service", lambda *args: object())
    monkeypatch.setattr(closed_loop.live_eval, "document_scopes", lambda cat: ["scope"])
    monkeypatch.setattr(closed_loop, "DashScopeChat", _FakeChat)
    monkeypatch.setattr(closed_loop, "LLMQueryAnalyzer", _FakeAnalyzer)
    monkeypatch.setattr(closed_loop, "LLMQueryRewriter", _FakeRewriter)
    monkeypatch.setattr(closed_loop, "LLMAnswerer", _FakeAnswerer)
    monkeypatch.setattr(closed_loop, "AgenticRagGraph", _FakeLoopGraph)
    monkeypatch.setattr(closed_loop, "build_checkpointer", lambda settings: _Checkpointer())
    closed_flags: list[bool] = []

    async def fake_setup(checkpointer: Any) -> None:
        return None

    async def fake_close(checkpointer: Any) -> None:
        closed_flags.append(True)

    monkeypatch.setattr(closed_loop, "setup_checkpointer", fake_setup)
    monkeypatch.setattr(closed_loop, "close_checkpointer", fake_close)

    async def fake_baseline(item: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if item.unanswerable:
            return _arm_dict(refused=True, full=False, supported=None), {"total_ms": 4.0}
        return _arm_dict(refused=False, full=False), {"total_ms": 10.0}

    async def fake_loop(item: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if item.unanswerable:
            return _arm_dict(refused=True, full=False, supported=None), {"total_ms": 5.0}
        return _arm_dict(refused=False, full=True), {"total_ms": 11.0}

    monkeypatch.setattr(closed_loop, "_run_baseline", fake_baseline)
    monkeypatch.setattr(closed_loop, "_run_loop", fake_loop)
    monkeypatch.setattr(
        closed_loop,
        "_usage_snapshot",
        lambda chat: {
            "by_tag": {"a": {"calls": 1, "prompt_tokens": 2, "completion_tokens": 1, "failures": 0}},
            "total": {"calls": 1, "prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        },
    )
    monkeypatch.setattr(closed_loop, "_usage_delta", lambda before, after: {"by_tag": {}, "total": {}})
    review_calls: list[bool] = []

    async def fake_review(*args: Any, **kwargs: Any) -> dict[str, Any]:
        review_calls.append(True)
        return {"executed": True, "query_id": "q1"}

    monkeypatch.setattr(closed_loop, "_run_review_demo", fake_review)

    payload = await closed_loop.run_closed_loop_eval(dsn="postgresql://fake", seed=True, review_demo=True)
    assert prepared == [closed_loop.live_eval.REAL_TABLE]
    assert review_calls == [True]
    assert closed_flags == [True]
    assert payload["suite"] == "closed_loop"
    assert payload["baseline"]["query_count"] == 2
    assert payload["closed_loop"]["full_evidence_at_5_count"] == 2
    assert payload["comparison"]["primary_improved"] is True
    assert payload["decision"]["keep"] is True
    assert payload["review_demo"] == {"executed": True, "query_id": "q1"}
    assert payload["mechanism"]["retrieval_calls_total"] == 0
    assert payload["cost"]["main"]["total"]["calls"] == 1

    skipped = await closed_loop.run_closed_loop_eval(dsn="postgresql://fake", seed=False, review_demo=False)
    assert len(prepared) == 1  # seed=False 不再重建库
    assert skipped["review_demo"] == {"executed": False}
    assert skipped["cost"]["review_demo"] == {}


def test_run_async_executes_on_current_and_win32_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    async def one() -> int:
        return 1

    assert closed_loop._run_async(one()) == 1
    monkeypatch.setattr(closed_loop.sys, "platform", "win32")
    assert closed_loop._run_async(one()) == 1


def _payload() -> dict[str, Any]:
    summary = {
        "query_count": 2,
        "recall_at_k": {"1": 0.5, "3": 0.5, "5": 1.0},
        "mrr": 0.8,
        "ndcg_at_k": {"1": 0.5, "3": 0.5, "5": 1.0},
        "full_evidence_at_5_count": 1,
        "refusal_accuracy": 1.0,
        "false_refusal_count": 0,
        "citation_support_rate": 1.0,
        "rounds": {"mean": 1.5, "max": 2, "multi_round_count": 1},
        "latency_ms": {"p50": 10.0, "p95": 20.0},
        "by_question_type": {
            "multi_hop": {
                "query_count": 1,
                "full_evidence_at_5_count": 1,
                "recall_at_1": 1.0,
                "recall_at_3": 1.0,
                "recall_at_5": 1.0,
                "ndcg_at_5": 1.0,
            }
        },
    }
    return {
        "baseline": summary,
        "closed_loop": summary,
        "decision": {"keep": True, "improvements": ["x"], "regressions": []},
        "cost": {"main": {"total": {"calls": 1, "prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}},
        "review_demo": {"executed": False},
    }


def test_main_requires_dsn_and_handles_cli_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DOCQA_EVAL_PG_DSN", raising=False)
    assert closed_loop.main([]) == 2
    assert "DOCQA_EVAL_PG_DSN" in capsys.readouterr().err

    monkeypatch.setenv("DOCQA_EVAL_PG_DSN", "postgresql://fake")
    monkeypatch.setattr(closed_loop.live_eval, "write_run_record", lambda payload, runs_dir=None: tmp_path)
    seen_kwargs: list[dict[str, Any]] = []

    async def fake_run(**kwargs: Any) -> dict[str, Any]:
        seen_kwargs.append(kwargs)
        return _payload()

    monkeypatch.setattr(closed_loop, "run_closed_loop_eval", fake_run)

    assert closed_loop.main(["--no-seed", "--no-review-demo"]) == 0
    captured = capsys.readouterr()
    assert "run:" in captured.out
    assert "[baseline]" in captured.out and "[loop]" in captured.out
    assert "decision: keep=True" in captured.out
    assert "review_demo: executed=False" in captured.out
    assert seen_kwargs[-1]["seed"] is False
    assert seen_kwargs[-1]["review_demo"] is False

    assert closed_loop.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"]["keep"] is True

    assert closed_loop.main(["--enforce-decision"]) == 0

    async def not_keep(**kwargs: Any) -> dict[str, Any]:
        payload = _payload()
        payload["decision"]["keep"] = False
        return payload

    monkeypatch.setattr(closed_loop, "run_closed_loop_eval", not_keep)
    assert closed_loop.main(["--enforce-decision"]) == 1

    async def boom(**kwargs: Any) -> dict[str, Any]:
        raise closed_loop.ClosedLoopEvalError("缺 key")

    monkeypatch.setattr(closed_loop, "run_closed_loop_eval", boom)
    assert closed_loop.main([]) == 2
    assert "缺 key" in capsys.readouterr().err
