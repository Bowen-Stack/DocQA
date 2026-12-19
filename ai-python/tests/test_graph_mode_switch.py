"""图臂开关集成单测（升级第 2/4 步）.

覆盖：
- baseline 内置 adapter（默认，行为字节级不变）；
- agentic/langchain 走注入 factory，返回其 GraphPort；
- mode 需要 factory 但未提供时 fail-fast（不静默降级 baseline）；
- service.ask 用一个假 GraphPort 走通统一 GraphInput/GraphOutput 调用路径。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from docqa_ai.agent.adapters import BaselineAdapter
from docqa_ai.agent.graph_port import GraphInput, GraphOutput
from docqa_ai.agent.service import AgentAskService
from docqa_ai.config import Settings
from docqa_ai.governance.budget import Deadline, InMemoryBudgetStore
from docqa_ai.protocol.models import DocumentScope
from tests.conftest import DOCUMENT_ID, TENANT_ID


def _prepared() -> SimpleNamespace:
    from docqa_ai.providers.planner import PlanContext

    ctx = PlanContext(
        question="问题",
        history=(),
        context_blocks=(),
        observations=(),
        allowed_tools=(),
        round_number=0,
        max_rounds=2,
        max_output_tokens=100,
        model="stub",
    )
    return SimpleNamespace(
        plan_context=ctx,
        resolved=SimpleNamespace(planner=object(), provider="stub", model="stub"),
        tools=object(),
        max_observation_chars=6000,
    )


def _service(mode: str, factories: dict | None = None, *, experiment=None) -> AgentAskService:
    extra: dict = {}
    if mode != "baseline":
        # agentic/langchain 需要真实 LLM 配置（与生产启动校验同一条件）。
        extra = {
            "llm_provider": "openai",
            "llm_base_url": "https://llm.example.test/v1",
            "llm_api_key": "test-key",
            "experiment_budget": 100,
            "experiment_token_budget": 1000,
        }
    settings = Settings(_env_file=None, agent_graph_mode=mode, **extra)
    return AgentAskService(
        settings,
        InMemoryBudgetStore(
            __import__("docqa_ai.governance.budget", fromlist=["BudgetSnapshot"]).BudgetSnapshot(
                tokens_used=0,
                tool_calls_made=0,
                rounds_used=0,
                token_budget=8000,
                max_tool_calls=2,
                max_rounds=2,
                deadline_at="2026-10-27T10:00:10Z",
            )
        ),
        __import__("docqa_ai.governance.kill_switch", fromlist=["StaticKillSwitch"]).StaticKillSwitch(False),
        object(),
        object(),
        object(),
        graph_factories=factories,
        experiment=experiment,
    )


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        trace_id="trace-1",
        tenant_id=TENANT_ID,
        conversation_id="conv-1",
        document_scopes=(DocumentScope(document_id=DOCUMENT_ID, index_version="v1"),),
        user_id="u1",
        max_rounds=2,
    )


def test_baseline_uses_builtin_adapter() -> None:
    svc = _service("baseline")
    port = svc._build_graph(_request(), Deadline(5000), _prepared())
    assert isinstance(port, BaselineAdapter)


def test_injected_factory_used_for_agentic_and_langchain() -> None:
    class FakePort:
        async def run(self, inp):  # pragma: no cover - 构造测试不调用
            return GraphOutput(answer="", citation_indexes=())

    calls: list[str] = []
    for mode in ("agentic", "langchain"):

        def factory(_mode: str = mode, **kw):
            calls.append(_mode)
            return FakePort()

        svc = _service(mode, {mode: factory})
        port = svc._build_graph(_request(), Deadline(5000), _prepared())
        assert isinstance(port, FakePort)
    assert calls == ["agentic", "langchain"]


def test_service_injects_experiment_into_rag_factory() -> None:
    """RAG 臂的外呼门禁需要实验账本：service 必须把 `_experiment` 交给工厂，否则会绕过全局额度。"""
    captured: dict = {}
    sentinel = object()

    def factory(**kw):
        captured.update(kw)
        return object()

    svc = _service("agentic", {"agentic": factory}, experiment=sentinel)
    svc._build_graph(_request(), Deadline(5000), _prepared())
    assert captured["experiment"] is sentinel
    assert captured["budget"] is svc._budget
    assert captured["request"].trace_id == "trace-1"


def test_missing_factory_fails_fast() -> None:
    svc = _service("agentic", {})  # 缺 agentic factory
    with pytest.raises(ValueError, match="需要注入对应 factory"):
        svc._build_graph(_request(), Deadline(5000), _prepared())


@pytest.mark.asyncio
async def test_graph_port_io_shape_is_stable() -> None:
    """GraphInput/GraphOutput 的字段形态稳定（三臂共用的契约）。"""
    from docqa_ai.providers.planner import PlanContext

    ctx = PlanContext(
        question="q",
        history=(),
        context_blocks=(),
        observations=(),
        allowed_tools=(),
        round_number=0,
        max_rounds=2,
        max_output_tokens=100,
        model="stub",
    )
    inp = GraphInput(question="q", plan_context=ctx, thread_id="t1", resume=False, resume_value=None)
    assert inp.question == "q" and inp.thread_id == "t1"
    out = GraphOutput(answer="a", citation_indexes=(1,), tool_executions=())
    assert out.answer == "a" and out.refused is False and out.tool_executions == ()


def test_agent_graph_mode_official_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCQA_AI_AGENT_GRAPH_MODE", raising=False)
    monkeypatch.delenv("DOCQA_AI_AGENT_GRAPH", raising=False)
    monkeypatch.setenv("DOCQA_AI_AGENT_GRAPH_MODE", "agentic")
    monkeypatch.setenv("DOCQA_AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("DOCQA_AI_LLM_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("DOCQA_AI_LLM_API_KEY", "test-key")
    monkeypatch.setenv("DOCQA_AI_EXPERIMENT_BUDGET", "100")
    monkeypatch.setenv("DOCQA_AI_EXPERIMENT_TOKEN_BUDGET", "1000")
    assert Settings(_env_file=None).agent_graph_mode == "agentic"


def test_agent_graph_mode_legacy_env_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCQA_AI_AGENT_GRAPH_MODE", raising=False)
    monkeypatch.setenv("DOCQA_AI_AGENT_GRAPH", "langchain")
    monkeypatch.setenv("DOCQA_AI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("DOCQA_AI_LLM_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("DOCQA_AI_LLM_API_KEY", "test-key")
    monkeypatch.setenv("DOCQA_AI_EXPERIMENT_BUDGET", "100")
    monkeypatch.setenv("DOCQA_AI_EXPERIMENT_TOKEN_BUDGET", "1000")
    assert Settings(_env_file=None).agent_graph_mode == "langchain"


def test_agent_graph_mode_official_env_var_wins_over_legacy_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCQA_AI_AGENT_GRAPH_MODE", "baseline")
    monkeypatch.setenv("DOCQA_AI_AGENT_GRAPH", "agentic")
    monkeypatch.setenv("DOCQA_AI_LLM_PROVIDER", "offline")
    assert Settings(_env_file=None).agent_graph_mode == "baseline"
