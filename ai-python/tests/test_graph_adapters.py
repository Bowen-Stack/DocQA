"""GraphPort 适配器单测（S5 LangGraph/LangChain 升级，第 1 步）.

覆盖：
- baseline 结果逐字段等价（默认臂字节级不变的核心保证）；
- RAG 结果映射（挂起态归一、token delta、RAG 字段带出）；
- token delta 与 closed_loop 的 usage_delta 同口径。
"""

from __future__ import annotations

import dataclasses

import pytest

from docqa_ai.agent.adapters import (
    _from_graph_result,
    _from_rag_result,
    _snapshot,
    _token_delta,
)
from docqa_ai.agent.graph import GraphResult, ToolExecution
from docqa_ai.agent.graph_port import GraphOutput
from docqa_ai.agent.rag_graph import RagEvidence, RagResult


def test_baseline_mapping_is_field_for_field_identical() -> None:
    result = GraphResult(
        answer="答案",
        citation_indexes=(0, 2),
        token_in=123,
        token_out=45,
        budget_exhausted=True,
        tool_executions=(ToolExecution("search", True, 0, ()),),
        pending_approval={"kind": "tool", "name": "refund"},
    )
    out = _from_graph_result(result)
    assert out.answer == result.answer
    assert out.citation_indexes == result.citation_indexes
    assert out.token_in == result.token_in
    assert out.token_out == result.token_out
    assert out.budget_exhausted == result.budget_exhausted
    assert out.pending_approval == result.pending_approval
    # RAG 字段必须是中性值，不能污染 baseline 对外形态
    assert out.refused is False
    assert out.sufficient is False
    assert out.rounds == 0
    assert out.sub_queries == ()


def test_rag_mapping_normalizes_pending_review_and_carries_fields() -> None:
    evidence = RagEvidence("c1", "d1", 0, "正文", 0.9, 1)
    result = RagResult(
        question="q",
        answer="a",
        citations=(0,),
        refused=False,
        sufficient=True,
        top_score=0.91,
        rounds=2,
        sub_queries=("s1", "s2"),
        evidence=(evidence,),
        history=(),
        pending_review={"kind": "review", "approved": None},
        dropped_citations=1,
    )
    out = _from_rag_result(result, token_in=77, token_out=23)
    assert out.answer == "a"
    assert out.citation_indexes == (0,)
    assert out.pending_approval == result.pending_review
    assert out.refused is False
    assert out.sufficient is True
    assert out.top_score == 0.91
    assert out.rounds == 2
    assert out.sub_queries == ("s1", "s2")
    assert out.dropped_citations == 1
    assert out.token_in == 77 and out.token_out == 23
    assert out.budget_exhausted is False  # RAG 图不做预算停止
    assert out.extra["evidence_count"] == 1


class _FakeUsage:
    """模拟 DashScopeChat.usage 账本：tag -> 对象(prompt_tokens, completion_tokens)."""

    def __init__(self, data: dict[str, tuple[int, int]]) -> None:
        class _U:
            def __init__(self, p: int, c: int) -> None:
                self.prompt_tokens = p
                self.completion_tokens = c

        self.usage = {tag: _U(p, c) for tag, (p, c) in data.items()}


def test_token_delta_matches_closed_loop_semantics() -> None:
    before = _snapshot(_FakeUsage({"understand": (100, 20), "loop_answer": (50, 10)}))
    after = _snapshot(_FakeUsage({"understand": (130, 25), "loop_answer": (50, 10), "rewrite": (40, 8)}))
    tin, tout = _token_delta(before, after)
    # understand +30p/+5c, loop +0, rewrite 新增 +40p/+8c
    assert (tin, tout) == (70, 13)


def test_token_delta_never_negative() -> None:
    before = _snapshot(_FakeUsage({"t": (100, 100)}))
    after = _snapshot(_FakeUsage({"t": (10, 10)}))
    assert _token_delta(before, after) == (0, 0)


def test_graph_output_is_frozen_dataclass() -> None:
    out = GraphOutput(answer="a", citation_indexes=())
    with pytest.raises(dataclasses.FrozenInstanceError):
        out.answer = "b"  # type: ignore[misc]
