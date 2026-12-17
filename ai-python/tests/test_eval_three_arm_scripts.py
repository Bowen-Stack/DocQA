"""三臂对照评测脚本（three_arm_eval.py）的离线回归：装配、判定规则与 CLI。

三臂需要真实 PG + 模型；这里用替身图/替身臂验证脚本能正确把
「langchain 臂主终点不回归、R@5 不回归、误拒≤0.10」的判定写进报告，
并覆盖缺 key、无需重建库、回归判定与两种输出格式。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from docqa_ai.eval import closed_loop as cl
from docqa_ai.eval import three_arm_eval


def _catalog() -> dict[str, Any]:
    return {
        "version": "test-arms",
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
            }
        ],
        "negative_queries": [
            {
                "query_id": "n1",
                "question": "无答案",
                "human_label": True,
                "label_status": "human_verified",
            }
        ],
    }


class _Dummy:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs
        self.fallbacks = 0


class _DummyCheckpointer:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


def _arm(*, full: bool, refused: bool = False, supported: bool | None = True) -> dict[str, Any]:
    return {
        "refused": refused,
        "citations_valid": True,
        "citation_supported": supported,
        "error": "",
        "latency_ms": 10.0,
        "rounds": 1,
        "sufficient": True,
        "retrieval_latency_ms": 2.0,
        "recall_at_k": {"1": 1.0 if full else 0.0, "3": 1.0 if full else 0.0, "5": 1.0 if full else 0.0},
        "mrr": 1.0 if full else 0.0,
        "ndcg_at_k": {"1": 1.0 if full else 0.0, "3": 1.0 if full else 0.0, "5": 1.0 if full else 0.0},
        "full_evidence_at_5": full,
        "dropped_citations": 0,
    }


async def test_three_arm_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cl, "_api_key", lambda: "")
    with pytest.raises(cl.ClosedLoopEvalError, match="DOCQA_ANSWER_API_KEY"):
        await three_arm_eval.run_three_arm_eval(dsn="postgresql://fake")


async def test_three_arm_eval_keep_and_regression_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _catalog()
    state = {"langchain_bad": False}
    monkeypatch.setattr(cl, "_api_key", lambda: "sk-test")
    monkeypatch.setattr(cl, "_build_embedder", lambda: object())
    monkeypatch.setattr(cl, "_build_reranker", lambda: object())
    prepared: list[str] = []

    async def fake_prepare(dsn: str, table: str, cat: dict[str, Any], embedder: Any) -> None:
        prepared.append(table)

    monkeypatch.setattr(cl.live_eval, "load_catalog", lambda path: catalog)
    monkeypatch.setattr(cl.live_eval, "prepare_store", fake_prepare)
    monkeypatch.setattr(cl.live_eval, "build_service", lambda *args: object())
    monkeypatch.setattr(cl.live_eval, "document_scopes", lambda cat: ["scope"])
    monkeypatch.setattr(cl.live_eval, "verification_summary", lambda cat: {"verified": 2, "total": 2})
    monkeypatch.setattr(cl.live_eval, "_git_sha", lambda: "abc1234")
    monkeypatch.setattr(
        three_arm_eval,
        "build_checkpointer",
        lambda settings: _DummyCheckpointer(),
    )
    closed_flags: list[bool] = []

    async def fake_setup(cp: Any) -> None:
        return None

    async def fake_close(cp: Any) -> None:
        closed_flags.append(True)

    monkeypatch.setattr(three_arm_eval, "setup_checkpointer", fake_setup)
    monkeypatch.setattr(three_arm_eval, "close_checkpointer", fake_close)
    monkeypatch.setattr(three_arm_eval, "DashScopeChat", _Dummy)
    monkeypatch.setattr(three_arm_eval, "LLMAnswerer", _Dummy)
    monkeypatch.setattr(three_arm_eval, "LLMQueryAnalyzer", _Dummy)
    monkeypatch.setattr(three_arm_eval, "LLMQueryRewriter", _Dummy)
    monkeypatch.setattr(three_arm_eval, "AgenticRagGraph", _Dummy)
    monkeypatch.setattr(three_arm_eval, "build_langchain_rag_graph", lambda **kwargs: _Dummy(**kwargs))
    monkeypatch.setattr(three_arm_eval, "LCAnswerer", _Dummy)
    monkeypatch.setattr(three_arm_eval, "LCQueryAnalyzer", _Dummy)
    monkeypatch.setattr(three_arm_eval, "LCQueryRewriter", _Dummy)
    monkeypatch.setattr(cl, "_usage_snapshot", lambda chat: {"by_tag": {}, "total": {"calls": 0}})

    async def fake_baseline(item: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if item.unanswerable:
            return _arm(full=False, refused=True, supported=None), {"total_ms": 1.0}
        return _arm(full=False), {"total_ms": 1.0}

    async def fake_loop(item: Any, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        prefix = str(kwargs.get("thread_prefix", ""))
        if "langchain" in prefix and state["langchain_bad"] and not item.unanswerable:
            return _arm(full=False, refused=True), {"total_ms": 1.0}
        if item.unanswerable:
            return _arm(full=False, refused=True, supported=None), {"total_ms": 1.0}
        return _arm(full=True), {"total_ms": 1.0}

    monkeypatch.setattr(cl, "_run_baseline", fake_baseline)
    monkeypatch.setattr(cl, "_run_loop", fake_loop)

    payload = await three_arm_eval.run_three_arm_eval(dsn="postgresql://fake", seed=True)
    assert prepared == [cl.live_eval.REAL_TABLE]
    assert closed_flags == [True]
    assert payload["suite"] == "three_arm"
    assert payload["decision"]["keep_langchain"] is True
    assert payload["decision"]["regressions"] == []
    assert payload["comparison_baseline_vs_agentic"]["primary_improved"] is True
    assert payload["agentic"]["full_evidence_at_5_count"] == 1
    assert payload["cost"] == {"by_tag": {}, "total": {"calls": 0}}

    state["langchain_bad"] = True
    bad = await three_arm_eval.run_three_arm_eval(dsn="postgresql://fake", seed=False)
    assert len(prepared) == 1
    decision = bad["decision"]
    assert decision["keep_langchain"] is False
    text = "\n".join(decision["regressions"])
    assert "multi_hop full-evidence@5" in text
    assert "overall R@5" in text
    assert "false_refusal_rate" in text


def _summary() -> dict[str, Any]:
    return {
        "query_count": 1,
        "recall_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
        "ndcg_at_k": {"1": 1.0, "3": 1.0, "5": 1.0},
        "full_evidence_at_5_count": 1,
        "false_refusal_count": 0,
        "citation_support_rate": 1.0,
        "by_question_type": {"multi_hop": {"full_evidence_at_5_count": 1}},
    }


def _payload() -> dict[str, Any]:
    return {
        "baseline": _summary(),
        "agentic": _summary(),
        "langchain": _summary(),
        "decision": {"keep_langchain": True, "regressions": []},
    }


def test_three_arm_main_cli_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DOCQA_EVAL_PG_DSN", raising=False)
    assert three_arm_eval.main([]) == 2
    assert "DOCQA_EVAL_PG_DSN" in capsys.readouterr().err

    monkeypatch.setenv("DOCQA_EVAL_PG_DSN", "postgresql://fake")
    monkeypatch.setattr(cl.live_eval, "write_run_record", lambda payload, runs_dir=None: tmp_path)
    seen: list[dict[str, Any]] = []

    async def fake_run(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return _payload()

    monkeypatch.setattr(three_arm_eval, "run_three_arm_eval", fake_run)

    assert three_arm_eval.main(["--no-seed"]) == 0
    out = capsys.readouterr().out
    assert "run:" in out
    assert "[baseline]" in out and "[langchain]" in out
    assert "decision: keep_langchain=True" in out
    assert seen[-1]["seed"] is False

    assert three_arm_eval.main(["--json", "--runs-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["decision"]["keep_langchain"] is True
    assert seen[-1]["seed"] is True
