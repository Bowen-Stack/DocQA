"""生成层评测脚本（answers.py）：解析容错、重试、拒答/引用指标与门禁的离线回归。

生成层指标直接决定「会不会乱答」的硬门禁，脚本本身写错会把整个评测结论带偏；
这里用替身检索与替身模型覆盖无块、解析失败重试、无效引用、拒答、空题集等分支。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from docqa_ai.eval import answers


def test_parse_verdict_accepts_fences_and_minimal_objects() -> None:
    parsed = answers.parse_verdict('```json\n{"refused": false, "citations": [1, 2], "answer": "第一段"}\n```')
    assert parsed == {"answer": "第一段", "citations": [1, 2], "refused": False}
    assert answers.parse_verdict('前缀 {"refused": true} 后缀') == {
        "answer": "",
        "citations": [],
        "refused": True,
    }
    # 以 ``` 开头但整段没有花括号：仍应报「未返回 JSON」而不是静默通过。
    with pytest.raises(answers.AnswerEvalError, match="未返回 JSON"):
        answers.parse_verdict("```json\nnot a json\n```")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("no braces at all", "未返回 JSON"),
        ("[1, 2]", "未返回 JSON"),
        ('{"refused": "yes"}', "refused"),
        ('{"refused": false, "citations": "1"}', "citations"),
        ('{"refused": false, "citations": [1, "x"]}', "citations"),
    ],
)
def test_parse_verdict_rejects_malformed_payloads(content: str, message: str) -> None:
    with pytest.raises(answers.AnswerEvalError, match=message):
        answers.parse_verdict(content)


def test_api_key_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCQA_ANSWER_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    assert answers._api_key() == ""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-dash")
    assert answers._api_key() == "sk-dash"
    monkeypatch.setenv("DOCQA_ANSWER_API_KEY", "sk-answer")
    assert answers._api_key() == "sk-answer"


async def test_call_llm_maps_success_and_http_error() -> None:
    seen: dict[str, Any] = {}

    def ok(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"refused": false}'}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as client:
        raw = await answers._call_llm(client, "问题", ["块一"], "sk-test")
    assert raw["content"] == '{"refused": false}'
    assert raw["prompt_tokens"] == 11
    assert raw["completion_tokens"] == 3
    assert raw["latency_ms"] >= 0.0
    assert seen["url"].endswith("/chat/completions")
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["temperature"] == 0

    def fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream broke")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(answers.AnswerEvalError, match="chat 调用失败"):
            await answers._call_llm(client, "问题", ["块一"], "sk-test")


class _Chunk:
    def __init__(self, document_id: str, chunk_index: int) -> None:
        self.document_id = document_id
        self.chunk_index = chunk_index


class _Retrieved:
    def __init__(self, chunks: list[_Chunk]) -> None:
        self.chunks = chunks


def _run_catalog() -> dict[str, Any]:
    def query(query_id: str, **extra: Any) -> dict[str, Any]:
        base = {
            "query_id": query_id,
            "question": f"问题-{query_id}",
            "gold_answer": "第一段",
            "human_label": True,
            "label_status": "human_verified",
        }
        base.update(extra)
        return base

    return {
        "version": "test-answers",
        "queries": [
            query("q1"),
            query("q2"),
            query("q3"),
            query("q4", citation_check=False),
            query("q5"),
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


def _install_answers_fakes(monkeypatch: pytest.MonkeyPatch, *, seed_allowed: bool = True) -> None:
    catalog = _run_catalog()
    rows = [
        {
            "chunk_id": "c1",
            "document_uuid": "doc-1",
            "chunk_index": 0,
            "content": "第一段 100 元",
        },
        {
            "chunk_id": "c2",
            "document_uuid": "doc-1",
            "chunk_index": 1,
            "content": "第二段 200 元",
        },
    ]
    prepared: list[bool] = []

    async def fake_prepare(*args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        prepared.append(True)
        return 0, {}

    async def fake_retrieve(service: Any, question: str, scopes: Any) -> tuple[_Retrieved, int]:
        if question == "问题-q1":
            return _Retrieved([_Chunk("doc-1", 0)]), 0
        if question == "问题-q2":
            return _Retrieved([_Chunk("doc-x", 9)]), 0
        if question == "问题-q3":
            return _Retrieved([_Chunk("doc-1", 1)]), 0
        if question == "问题-q4":
            return _Retrieved([_Chunk("doc-1", 0), _Chunk("doc-1", 1)]), 1
        if question == "问题-q5":
            return _Retrieved([_Chunk("doc-1", 0)]), 0
        return _Retrieved([_Chunk("doc-1", 0)]), 0

    llm_calls: dict[str, int] = {}

    async def fake_call_llm(client: Any, question: str, chunks: list[str], api_key: str) -> dict[str, Any]:
        llm_calls[question] = llm_calls.get(question, 0) + 1
        if question == "问题-q1":
            if llm_calls[question] == 1:
                raise answers.AnswerEvalError("first attempt bad")
            return {
                "content": '{"refused": false, "citations": [1], "answer": "第一段"}',
                "latency_ms": 12.0,
                "prompt_tokens": 10,
                "completion_tokens": 4,
            }
        if question == "问题-q2":
            return {"content": "{}", "latency_ms": 1.0, "prompt_tokens": 1, "completion_tokens": 1}
        if question == "问题-q3":
            return {"content": "not json", "latency_ms": 2.0, "prompt_tokens": 1, "completion_tokens": 1}
        if question == "问题-q4":
            return {
                "content": '{"refused": false, "citations": [1], "answer": "答"}',
                "latency_ms": 3.0,
                "prompt_tokens": 2,
                "completion_tokens": 2,
            }
        if question == "问题-q5":
            return {
                "content": '{"refused": true, "citations": [2], "answer": ""}',
                "latency_ms": 4.0,
                "prompt_tokens": 3,
                "completion_tokens": 0,
            }
        return {
            "content": '{"refused": true, "citations": [], "answer": ""}',
            "latency_ms": 5.0,
            "prompt_tokens": 1,
            "completion_tokens": 0,
        }

    monkeypatch.setattr(answers, "_api_key", lambda: "sk-test" if seed_allowed else "")
    monkeypatch.setattr(answers, "load_catalog", lambda path: catalog)
    monkeypatch.setattr(answers, "iter_chunks", lambda cat: rows)
    monkeypatch.setattr(answers, "_build_embedder", lambda: object())
    monkeypatch.setattr(answers, "_build_reranker", lambda: object())
    monkeypatch.setattr(answers, "prepare_store", fake_prepare)
    monkeypatch.setattr(answers, "build_service", lambda *args: object())
    monkeypatch.setattr(answers, "document_scopes", lambda cat: ["scope"])
    monkeypatch.setattr(answers, "retrieve_with_retry", fake_retrieve)
    monkeypatch.setattr(answers, "_call_llm", fake_call_llm)


async def test_run_answers_requires_key_when_seeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answers, "_api_key", lambda: "")
    with pytest.raises(answers.AnswerEvalError, match="DOCQA_ANSWER_API_KEY"):
        await answers.run_answers(dsn="postgresql://fake", seed=True)


async def test_run_answers_reports_all_outcome_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_answers_fakes(monkeypatch, seed_allowed=True)
    payload = await answers.run_answers(dsn="postgresql://fake", top_k=5, seed=True)

    assert payload["suite"] == "answers"
    assert payload["query_count"] == 5
    assert payload["negative_query_count"] == 1
    assert payload["refusal_accuracy"] == 1.0
    assert payload["false_refusal_rate"] == 0.4
    assert payload["false_refusal_ids"] == ["q2", "q5"]
    assert payload["missed_negative_ids"] == []
    # q1 引用有效且被正文支持；q4 citation_check=false 不计入；q5 拒答不计入。
    assert payload["gold_answer_citation_checked_count"] == 1
    assert payload["citation_support_rate"] == 1.0
    assert payload["invalid_citation_ids"] == ["q3", "q5"]
    assert payload["cost"]["prompt_tokens"] > 0
    assert payload["latency_ms"]["p50"] > 0
    records = {row["query_id"]: row for row in payload["_records"]}
    assert records["q2"]["refused_because_no_chunk"] is True
    assert records["q3"]["parse_error"]
    assert records["q1"]["answer"] == "第一段"
    assert records["n1"]["refused"] is True
    assert records["q4"]["retrieved"] == 2


async def test_run_answers_allows_seedless_run_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared: list[bool] = []

    async def fail_prepare(*args: Any, **kwargs: Any) -> None:
        prepared.append(True)

    monkeypatch.setattr(answers, "prepare_store", fail_prepare)
    _install_answers_fakes(monkeypatch, seed_allowed=False)
    payload = await answers.run_answers(dsn="postgresql://fake", seed=False)
    assert prepared == []
    assert payload["query_count"] == 5


async def test_run_answers_empty_catalog_avoids_division_by_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = {"version": "empty", "queries": [], "negative_queries": []}
    monkeypatch.setattr(answers, "_api_key", lambda: "sk-test")
    monkeypatch.setattr(answers, "load_catalog", lambda path: empty)
    monkeypatch.setattr(answers, "iter_chunks", lambda cat: [])
    monkeypatch.setattr(answers, "_build_embedder", lambda: object())
    monkeypatch.setattr(answers, "_build_reranker", lambda: object())
    monkeypatch.setattr(answers, "build_service", lambda *args: object())
    monkeypatch.setattr(answers, "document_scopes", lambda cat: [])
    payload = await answers.run_answers(dsn="postgresql://fake", seed=False)
    assert payload["query_count"] == 0
    assert payload["negative_query_count"] == 0
    assert payload["refusal_accuracy"] == 0.0
    assert payload["false_refusal_rate"] == 0.0
    assert payload["citation_support_rate"] == 0.0


def _gates() -> dict[str, Any]:
    return {
        "answers": {
            "refusal_accuracy": {"min": 0.8},
            "false_refusal_rate": {"max": 0.1},
            "citation_support_rate": {"min": 0.8},
        }
    }


def test_answer_gate_violations_checks_both_bounds() -> None:
    passing = {
        "refusal_accuracy": 0.9,
        "false_refusal_rate": 0.05,
        "citation_support_rate": 0.85,
    }
    assert answers.answer_gate_violations(passing, _gates()) == []
    failing = {
        "refusal_accuracy": 0.5,
        "false_refusal_rate": 0.2,
        "citation_support_rate": 0.4,
    }
    violations = answers.answer_gate_violations(failing, _gates())
    assert len(violations) == 3
    assert any("min" in item for item in violations)
    assert any("max" in item for item in violations)


def _main_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "qwen-plus",
        "query_count": 3,
        "negative_query_count": 1,
        "refusal_accuracy": 1.0,
        "false_refusal_rate": 0.0,
        "citation_support_rate": 0.8,
        "latency_ms": {"p50": 1.0, "p95": 2.0},
        "cost": {"total_tokens": 100},
        "invalid_citation_ids": [],
        "missed_negative_ids": ["n1"],
    }
    payload.update(overrides)
    return payload


def test_answers_main_requires_dsn(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("DOCQA_EVAL_PG_DSN", raising=False)
    assert answers.main([]) == 2
    assert "DOCQA_EVAL_PG_DSN" in capsys.readouterr().err


def test_answers_main_reports_errors_and_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DOCQA_EVAL_PG_DSN", "postgresql://fake")
    monkeypatch.setattr(answers, "write_run_record", lambda payload: tmp_path)
    monkeypatch.setattr(answers, "load_gates", _gates)

    async def ok(**kwargs: Any) -> dict[str, Any]:
        return _main_payload()

    monkeypatch.setattr(answers, "run_answers", ok)
    assert answers.main([]) == 0
    out = capsys.readouterr().out
    assert "未拒答" in out
    assert "run:" in out and "latency p50" in out

    assert answers.main(["--json"]) == 0
    assert '"model": "qwen-plus"' in capsys.readouterr().out

    async def raises(**kwargs: Any) -> dict[str, Any]:
        raise answers.AnswerEvalError("boom")

    monkeypatch.setattr(answers, "run_answers", raises)
    assert answers.main([]) == 2
    assert "boom" in capsys.readouterr().err

    async def low_score(**kwargs: Any) -> dict[str, Any]:
        return _main_payload(refusal_accuracy=0.1, missed_negative_ids=[])

    monkeypatch.setattr(answers, "run_answers", low_score)
    assert answers.main(["--gate"]) == 1
    captured = capsys.readouterr()
    assert "GATE FAIL" in captured.err
    assert "未拒答" not in captured.out

    async def passing(**kwargs: Any) -> dict[str, Any]:
        return _main_payload()

    monkeypatch.setattr(answers, "run_answers", passing)
    assert answers.main(["--gate"]) == 0
