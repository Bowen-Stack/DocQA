"""人在回路：高风险工具 interrupt 挂起 / 批准续跑 / 拒绝续跑 / 关闭时行为不变。"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver

from docqa_ai.agent.graph import TOOL_LOOP_FALLBACK_ANSWER, AgentGraph
from docqa_ai.governance.budget import Deadline
from docqa_ai.providers.planner import PlannerOutput, build_user_prompt
from docqa_ai.tools.calculator import CalculatorTool
from docqa_ai.tools.registry import ToolRegistry
from tests.conftest import TRACE_ID
from tests.test_agent_graph import SCOPE, ScriptedPlanner, budget_store, context, retrieval


def _graph(planner: ScriptedPlanner, *, approval: bool, saver: MemorySaver) -> AgentGraph:
    return AgentGraph(
        planner,
        ToolRegistry([CalculatorTool()]),
        budget_store(max_tools=2),
        Deadline(5000),
        TRACE_ID,
        max_output_tokens=64,
        planner_name="offline",
        scopes=(SCOPE,),
        retrieval=retrieval(),
        checkpointer=saver,
        approval_check=(lambda name: True) if approval else None,
    )


def _tool_then_final() -> ScriptedPlanner:
    return ScriptedPlanner(
        PlannerOutput(kind="tool", tool_name="calculator", tool_input="1+1"),
        PlannerOutput(kind="final", answer="42", citation_indexes=()),
    )


@pytest.mark.asyncio
async def test_high_risk_tool_interrupts_and_keeps_thread() -> None:
    saver = MemorySaver()
    graph = _graph(_tool_then_final(), approval=True, saver=saver)
    result = await graph.run(context(allowed_tools=("calculator",)), thread_id="t-approval")
    assert result.pending_approval == {"tool": "calculator", "input": "1+1"}
    assert result.tool_executions == ()
    assert saver.get_tuple({"configurable": {"thread_id": "t-approval"}}) is not None


@pytest.mark.asyncio
async def test_resume_approved_executes_tool_then_final() -> None:
    saver = MemorySaver()
    graph = _graph(_tool_then_final(), approval=True, saver=saver)
    await graph.run(context(allowed_tools=("calculator",)), thread_id="t-ok")
    result = await graph.run(
        context(allowed_tools=("calculator",)),
        thread_id="t-ok",
        resume=True,
        resume_value={"approved": True},
    )
    assert result.pending_approval is None
    assert result.answer == "42"
    assert len(result.tool_executions) == 1
    assert result.tool_executions[0].success


@pytest.mark.asyncio
async def test_resume_denied_skips_tool_and_plans_final() -> None:
    saver = MemorySaver()
    graph = _graph(_tool_then_final(), approval=True, saver=saver)
    await graph.run(context(allowed_tools=("calculator",)), thread_id="t-no")
    result = await graph.run(
        context(allowed_tools=("calculator",)),
        thread_id="t-no",
        resume=True,
        resume_value={"approved": False},
    )
    assert result.pending_approval is None
    assert result.answer == "42"
    assert result.tool_executions == ()


@pytest.mark.asyncio
async def test_approval_disabled_executes_immediately() -> None:
    saver = MemorySaver()
    graph = _graph(_tool_then_final(), approval=False, saver=saver)
    result = await graph.run(context(allowed_tools=("calculator",)), thread_id="t-off")
    assert result.pending_approval is None
    assert len(result.tool_executions) == 1
    assert result.answer == "42"


@pytest.mark.asyncio
async def test_resume_exposes_approved_tool_result_to_the_next_round() -> None:
    saver = MemorySaver()
    planner = _tool_then_final()
    graph = _graph(planner, approval=True, saver=saver)
    await graph.run(context(allowed_tools=("calculator",)), thread_id="t-visible")
    result = await graph.run(
        context(allowed_tools=("calculator",)),
        thread_id="t-visible",
        resume=True,
        resume_value={"approved": True},
    )

    assert result.pending_approval is None
    assert result.answer == "42"
    assert len(planner.calls) == 2
    second_round = planner.calls[1]
    assert second_round.round_number == 2
    assert second_round.observations == ("计算结果是 2",)
    assert second_round.executed_tool_calls == (("calculator", "1+1"),)
    prompt = build_user_prompt(second_round)
    assert "已获批或已执行完成" in prompt
    assert "calculator(1+1)" in prompt
    assert "计算结果是 2" in prompt


@pytest.mark.asyncio
async def test_resume_repeated_tool_call_falls_back_to_existing_result_not_dead_end() -> None:
    saver = MemorySaver()
    planner = ScriptedPlanner(
        PlannerOutput(kind="tool", tool_name="calculator", tool_input="1+1"),
        PlannerOutput(kind="tool", tool_name="calculator", tool_input="1+1"),
        PlannerOutput(kind="final", answer="must not run"),
    )
    graph = _graph(planner, approval=True, saver=saver)
    first = await graph.run(context(allowed_tools=("calculator",)), thread_id="t-repeat")
    assert first.pending_approval == {"tool": "calculator", "input": "1+1"}

    result = await graph.run(
        context(allowed_tools=("calculator",)),
        thread_id="t-repeat",
        resume=True,
        resume_value={"approved": True},
    )

    assert result.pending_approval is None
    assert result.answer != TOOL_LOOP_FALLBACK_ANSWER
    assert result.answer == "根据工具结果：计算结果是 2"
    assert result.budget_exhausted is False
    assert len(result.tool_executions) == 1
    assert result.tool_executions[0].success is True
    assert len(planner.calls) == 2
    assert planner.calls[1].observations == ("计算结果是 2",)
    assert planner.calls[1].executed_tool_calls == (("calculator", "1+1"),)
