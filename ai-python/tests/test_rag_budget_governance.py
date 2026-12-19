"""RAG 两臂（agentic / langchain）的真实外呼门禁单测.

覆盖：RAG 生产路径不绕过实验账本/每请求 token 预算，且门禁拒绝与外呼失败时
fail-closed（零外呼或按预订上界保守入账）并正确映射为预算耗尽响应形态。

- `BudgetedCallGovernor`：实验调用额度 + 每请求 token 预算的预订/结算/退回顺序；
- `DashScopeChat`：门禁拒绝零 HTTP 外呼；成功按真实 usage 结算；HTTP 失败退回；
  响应解析失败按预订上界保守结算；
- `RAGGraphAdapter`：`RagBudgetExceeded` 映射为与 baseline 同形的预算耗尽输出，
  带出已发生的真实 token delta，且无论终态/异常都关闭每次请求构造的 chat client；
- 工厂装配：参数来自 Settings（而非硬编码），只装配当前选中的臂。
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from docqa_ai.agent.adapters import RAGGraphAdapter
from docqa_ai.agent.graph import BUDGET_FALLBACK_ANSWER
from docqa_ai.agent.graph_port import GraphInput
from docqa_ai.agent.rag_graph_factory import (
    BudgetedCallGovernor,
    ProductionRagRetriever,
    build_agentic_factory,
    build_graph_factories,
    build_langchain_factory,
)
from docqa_ai.agent.rag_llm import DashScopeChat, RagBudgetExceeded, RagLLMError
from docqa_ai.config import Settings
from docqa_ai.governance.budget import BudgetError, Deadline
from docqa_ai.providers.planner import PlanContext
from docqa_ai.providers.tokens import estimate_tokens


class _FakeBudget:
    """记录 reserve/settle 调用的每请求预算账本。"""

    def __init__(self, *, reserve_ok: bool = True, overrun: bool = False, settle_error: Exception | None = None):
        self.reserve_ok = reserve_ok
        self.overrun = overrun
        self.settle_error = settle_error
        self.reserve_calls: list[tuple[str, int]] = []
        self.settle_calls: list[tuple[str, int, int]] = []

    async def reserve_tokens(self, trace_id: str, amount: int) -> bool:
        self.reserve_calls.append((trace_id, amount))
        return self.reserve_ok

    async def settle_tokens(self, trace_id: str, reserved: int, actual: int):
        self.settle_calls.append((trace_id, reserved, actual))
        if self.settle_error is not None:
            raise self.settle_error
        return SimpleNamespace(overrun=self.overrun)


class _FakeExperiment:
    """记录 authorize/settle/release 调用的全局实验账本。"""

    def __init__(self, *, authorize_ok: bool = True):
        self.authorize_ok = authorize_ok
        self.authorize_calls: list[int] = []
        self.settle_calls: list[tuple[int, int]] = []
        self.release_calls: list[int] = []

    async def authorize_call(self, estimated: int) -> bool:
        self.authorize_calls.append(estimated)
        return self.authorize_ok

    async def settle_call(self, reserved: int, actual: int):
        self.settle_calls.append((reserved, actual))
        return SimpleNamespace()

    async def release_call(self, reserved: int):
        self.release_calls.append(reserved)
        return SimpleNamespace()


def _ok_transport(*, seen: list[httpx.Request] | None = None, body: dict | None = None):
    payload = body or {
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        "choices": [{"message": {"content": "答案"}}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def _chat(
    transport: httpx.MockTransport,
    *,
    governor: object | None = None,
) -> DashScopeChat:
    client = httpx.AsyncClient(transport=transport)
    return DashScopeChat(
        client,
        api_key="test-key",
        base_url="https://llm.example.test/v1",
        model="test-model",
        governor=governor,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- governor


@pytest.mark.asyncio
async def test_governor_experiment_denied_does_not_touch_budget() -> None:
    budget = _FakeBudget()
    experiment = _FakeExperiment(authorize_ok=False)
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    assert await governor.authorize(123) is False
    assert experiment.authorize_calls == [123]
    assert budget.reserve_calls == []
    assert experiment.release_calls == []


@pytest.mark.asyncio
async def test_governor_budget_denied_releases_experiment_reservation() -> None:
    budget = _FakeBudget(reserve_ok=False)
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    assert await governor.authorize(123) is False
    assert experiment.authorize_calls == [123]
    assert budget.reserve_calls == [("trace-1", 123)]
    assert experiment.release_calls == [123]


@pytest.mark.asyncio
async def test_governor_authorize_settle_release_order() -> None:
    budget = _FakeBudget(overrun=True)
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    assert await governor.authorize(100) is True
    assert experiment.authorize_calls == [100]
    assert budget.reserve_calls == [("trace-1", 100)]
    assert await governor.settle(100, 30) is True
    assert budget.settle_calls == [("trace-1", 100, 30)]
    assert experiment.settle_calls == [(100, 30)]
    await governor.release(100)
    assert budget.settle_calls[-1] == ("trace-1", 100, 0)
    assert experiment.release_calls == [100]


@pytest.mark.asyncio
async def test_governor_without_experiment_only_uses_budget() -> None:
    budget = _FakeBudget()
    governor = BudgetedCallGovernor(budget, None, "trace-2")  # type: ignore[arg-type]
    assert await governor.authorize(50) is True
    assert await governor.settle(50, 20) is False
    await governor.release(50)
    assert budget.reserve_calls == [("trace-2", 50)]
    assert budget.settle_calls == [("trace-2", 50, 20), ("trace-2", 50, 0)]


# ---------------------------------------------------------------- DashScopeChat


@pytest.mark.asyncio
async def test_chat_denied_by_governor_makes_zero_http_calls() -> None:
    seen: list[httpx.Request] = []
    budget = _FakeBudget(reserve_ok=False)
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(_ok_transport(seen=seen), governor=governor)
    try:
        with pytest.raises(RagBudgetExceeded):
            await chat.complete(system="s", user="u", max_tokens=16, tag="understand")
        assert seen == []
        assert experiment.release_calls == [budget.reserve_calls[0][1]]
        # 拒绝发生在 settle 之前：预算只被预订请求过一次，无结算。
        assert budget.settle_calls == []
        assert "understand" not in chat.usage
    finally:
        await chat.aclose()


@pytest.mark.asyncio
async def test_chat_settles_actual_usage_and_updates_ledger() -> None:
    seen: list[httpx.Request] = []
    budget = _FakeBudget()
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(_ok_transport(seen=seen), governor=governor)
    try:
        content = await chat.complete(system="sys", user="hello", max_tokens=32, tag="understand")
    finally:
        await chat.aclose()
    assert content == "答案"
    assert len(seen) == 1
    reserved = estimate_tokens("sys") + estimate_tokens("hello") + 32
    assert budget.reserve_calls == [("trace-1", reserved)]
    assert budget.settle_calls == [("trace-1", reserved, 18)]
    assert experiment.settle_calls == [(reserved, 18)]
    usage = chat.usage["understand"]
    assert (usage.calls, usage.prompt_tokens, usage.completion_tokens, usage.failures) == (1, 11, 7, 0)


@pytest.mark.asyncio
async def test_chat_http_error_releases_reservation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    budget = _FakeBudget()
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(httpx.MockTransport(handler), governor=governor)
    try:
        with pytest.raises(RagLLMError, match="http=500"):
            await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    finally:
        await chat.aclose()
    reserved = budget.reserve_calls[0][1]
    assert budget.settle_calls == [("trace-1", reserved, 0)]
    assert experiment.release_calls == [reserved]
    assert chat.usage["answer"].calls == 0
    assert chat.usage["answer"].failures == 1


@pytest.mark.asyncio
async def test_chat_network_error_releases_reservation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    budget = _FakeBudget()
    experiment = _FakeExperiment()
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(httpx.MockTransport(handler), governor=governor)
    try:
        with pytest.raises(RagLLMError, match="ConnectError"):
            await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    finally:
        await chat.aclose()
    reserved = budget.reserve_calls[0][1]
    assert budget.settle_calls == [("trace-1", reserved, 0)]
    assert experiment.release_calls == [reserved]


@pytest.mark.asyncio
async def test_chat_unparseable_200_settles_conservatively_at_reserved() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    budget = _FakeBudget()
    governor = BudgetedCallGovernor(budget, None, "trace-1")  # type: ignore[arg-type]
    chat = _chat(httpx.MockTransport(handler), governor=governor)
    try:
        with pytest.raises(RagLLMError, match="响应无法解析"):
            await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    finally:
        await chat.aclose()
    reserved = budget.reserve_calls[0][1]
    assert budget.settle_calls == [("trace-1", reserved, reserved)]
    assert chat.usage["answer"].calls == 0
    assert chat.usage["answer"].failures == 1


@pytest.mark.asyncio
async def test_chat_overrun_raises_but_keeps_true_usage_in_ledger() -> None:
    budget = _FakeBudget(overrun=True)
    governor = BudgetedCallGovernor(budget, None, "trace-1")  # type: ignore[arg-type]
    chat = _chat(_ok_transport(), governor=governor)
    try:
        with pytest.raises(RagBudgetExceeded):
            await chat.complete(system="s", user="u", max_tokens=16, tag="loop_answer")
    finally:
        await chat.aclose()
    usage = chat.usage["loop_answer"]
    assert (usage.calls, usage.prompt_tokens, usage.completion_tokens) == (1, 11, 7)


@pytest.mark.asyncio
async def test_chat_without_governor_keeps_existing_behavior() -> None:
    chat = _chat(_ok_transport())
    try:
        assert await chat.complete(system="s", user="u", max_tokens=16, tag="answer") == "答案"
    finally:
        await chat.aclose()
    assert chat.usage["answer"].calls == 1
    assert issubclass(RagBudgetExceeded, BudgetError)


# ---------------------------------------------------------------- adapter


class _BudgetExhaustingGraph:
    """第一次外呼成功后把 chat 账本写成真实 usage，再以额度耗尽终止."""

    def __init__(self, chat: DashScopeChat) -> None:
        self._chat = chat

    async def run(self, question: str, **kw):
        # 超限时 `complete` 已把真实 usage 记入 chat 账本并抛出 `RagBudgetExceeded`。
        await self._chat.complete(system="s", user="u", max_tokens=16, tag="understand")


@pytest.mark.asyncio
async def test_adapter_maps_budget_exceeded_to_exhausted_output_with_usage_delta() -> None:
    budget = _FakeBudget(overrun=True)
    governor = BudgetedCallGovernor(budget, None, "trace-1")  # type: ignore[arg-type]
    chat = _chat(_ok_transport(), governor=governor)
    closed: list[bool] = []

    async def aclose() -> None:
        closed.append(True)
        await chat.aclose()

    graph = _BudgetExhaustingGraph(chat)
    adapter = RAGGraphAdapter(graph, usage_source=chat, aclose=aclose)
    inp = GraphInput(
        question="q",
        plan_context=PlanContext(
            question="q",
            history=(),
            context_blocks=(),
            observations=(),
            allowed_tools=(),
            round_number=0,
            max_rounds=2,
            max_output_tokens=100,
            model="stub",
        ),
    )
    out = await adapter.run(inp)
    assert out.answer == BUDGET_FALLBACK_ANSWER
    assert out.citation_indexes == ()
    assert out.budget_exhausted is True
    assert out.tool_executions == ()
    # 真实 usage 已入账，并按 delta 带出（11 + 7）。
    assert (out.token_in, out.token_out) == (11, 7)
    assert closed == [True]


@pytest.mark.asyncio
async def test_adapter_closes_on_normal_and_error_paths() -> None:
    closed: list[str] = []

    async def aclose() -> None:
        closed.append("closed")

    class _OkGraph:
        async def run(self, question: str, **kw):
            from docqa_ai.agent.rag_graph import RagResult

            return RagResult(
                question=question,
                answer="ok",
                citations=(0,),
                refused=False,
                sufficient=True,
                top_score=0.8,
                rounds=1,
                sub_queries=(question,),
                evidence=(),
                history=(),
            )

    class _BoomGraph:
        async def run(self, question: str, **kw):
            raise RuntimeError("boom")

    inp = GraphInput(
        question="q",
        plan_context=PlanContext(
            question="q",
            history=(),
            context_blocks=(),
            observations=(),
            allowed_tools=(),
            round_number=0,
            max_rounds=2,
            max_output_tokens=100,
            model="stub",
        ),
    )
    out = await RAGGraphAdapter(_OkGraph(), aclose=aclose).run(inp)
    assert out.answer == "ok" and out.token_in == 0
    with pytest.raises(RuntimeError):
        await RAGGraphAdapter(_BoomGraph(), aclose=aclose).run(inp)
    assert closed == ["closed", "closed"]


@pytest.mark.asyncio
async def test_adapter_maps_evidence_positions_to_context_block_indexes() -> None:
    """RAG 图按 1..N 编号证据，服务响应按 ContextBlock.index（0-based）查引用；适配层负责对齐。"""
    from docqa_ai.agent.rag_graph import RagEvidence, RagResult
    from docqa_ai.providers.planner import ContextBlock
    from tests.conftest import DOCUMENT_ID

    class _Graph:
        async def run(self, question: str, **kw):
            return RagResult(
                question=question,
                answer="ok",
                citations=(1,),
                refused=False,
                sufficient=True,
                top_score=0.9,
                rounds=1,
                sub_queries=(question,),
                evidence=(
                    RagEvidence(
                        chunk_id="c-9",
                        document_id=str(DOCUMENT_ID),
                        chunk_index=9,
                        content="alpha",
                        score=0.9,
                        rank=1,
                    ),
                ),
                history=(),
            )

    block = ContextBlock(
        index=3,
        document_id=DOCUMENT_ID,
        chunk_index=9,
        content="alpha",
        score=0.9,
    )
    inp = GraphInput(
        question="q",
        plan_context=PlanContext(
            question="q",
            history=(),
            context_blocks=(block,),
            observations=(),
            allowed_tools=(),
            round_number=1,
            max_rounds=2,
            max_output_tokens=100,
            model="stub",
        ),
    )
    out = await RAGGraphAdapter(_Graph()).run(inp)
    assert out.citation_indexes == (3,)


# ---------------------------------------------------------------- factory


def _settings(mode: str) -> Settings:
    return Settings(
        _env_file=None,
        agent_graph_mode=mode,
        agent_graph_support_threshold=0.5,
        agent_graph_max_rounds=3,
        agent_graph_top_k=7,
        llm_provider="openai",
        llm_model="prod-model",
        llm_base_url="https://llm.example.test/v1",
        llm_api_key="prod-key",
        experiment_budget=10,
        experiment_token_budget=1000,
    )


def test_build_graph_factories_only_builds_selected_arm() -> None:
    assert build_graph_factories(_settings("baseline")) == {}
    agentic = build_graph_factories(_settings("agentic"))
    langchain = build_graph_factories(_settings("langchain"))
    assert list(agentic) == ["agentic"]
    assert list(langchain) == ["langchain"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agentic", "langchain"])
async def test_factory_wires_settings_budget_experiment_and_closes_chat(mode: str) -> None:
    settings = _settings(mode)
    factory = build_agentic_factory(settings) if mode == "agentic" else build_langchain_factory(settings)
    budget = _FakeBudget()
    experiment = _FakeExperiment()
    deadline = Deadline(5000)
    request = SimpleNamespace(trace_id="trace-77", document_scopes=())
    prepared = SimpleNamespace()
    port = factory(
        request=request,
        deadline=deadline,
        prepared=prepared,
        settings=settings,
        retrieval=object(),
        checkpointer=None,
        answer_sink=None,
        budget=budget,
        tracer=object(),
        experiment=experiment,
    )
    assert isinstance(port, RAGGraphAdapter)
    graph = port._graph
    assert (graph._max_rounds, graph._support_threshold, graph._top_k) == (3, 0.5, 7)
    chat = port._usage
    assert chat.model == "prod-model"
    governor = chat._governor
    assert isinstance(governor, BudgetedCallGovernor)
    assert governor._trace_id == "trace-77"
    assert governor._budget is budget
    assert governor._experiment is experiment
    # 构造阶段不外呼、不占额。
    assert budget.reserve_calls == [] and experiment.authorize_calls == []
    await chat.aclose()


@pytest.mark.asyncio
async def test_production_rag_retriever_uses_real_chunk_fields() -> None:
    chunks = [
        SimpleNamespace(chunk_id="c-1", document_id="doc-1", chunk_index=2, content="正文一", score=0.9),
        SimpleNamespace(document_id="doc-2", chunk_index=0, content="正文二", score=0.4),
    ]
    seen: list[tuple[str, tuple, object]] = []

    class _Retrieval:
        async def retrieve(self, query: str, scopes, *, deadline=None):
            seen.append((query, tuple(scopes), deadline))
            return SimpleNamespace(chunks=chunks)

    deadline = Deadline(5000)
    scopes = (SimpleNamespace(document_id="doc-1"),)
    retriever = ProductionRagRetriever(_Retrieval(), scopes, deadline=deadline)
    evidences = await retriever.retrieve("问题")
    assert seen == [("问题", scopes, deadline)]
    assert [(e.chunk_id, e.document_id, e.chunk_index, e.content, e.score, e.rank) for e in evidences] == [
        ("c-1", "doc-1", 2, "正文一", 0.9, 1),
        ("doc-2:0", "doc-2", 0, "正文二", 0.4, 2),
    ]


@pytest.mark.asyncio
async def test_chat_cancellation_releases_experiment_reservation_once() -> None:
    import asyncio

    from docqa_ai.governance.experiment_budget import InMemoryExperimentBudgetStore

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise asyncio.CancelledError()

    budget = _FakeBudget()
    experiment = InMemoryExperimentBudgetStore(10, 100_000)
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(httpx.MockTransport(handler), governor=governor)
    try:
        with pytest.raises(asyncio.CancelledError):
            await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    finally:
        await chat.aclose()
    snapshot = await experiment.snapshot()
    assert calls == 1
    assert snapshot.calls_used == 0
    assert snapshot.tokens_used == 0
    assert len(budget.settle_calls) == 1


@pytest.mark.asyncio
async def test_chat_unexpected_exception_does_not_leak_reservation() -> None:
    from docqa_ai.governance.experiment_budget import InMemoryExperimentBudgetStore

    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("transport exploded")

    budget = _FakeBudget()
    experiment = InMemoryExperimentBudgetStore(10, 100_000)
    governor = BudgetedCallGovernor(budget, experiment, "trace-1")  # type: ignore[arg-type]
    chat = _chat(httpx.MockTransport(handler), governor=governor)
    try:
        with pytest.raises(RuntimeError, match="transport exploded"):
            await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    finally:
        await chat.aclose()
    snapshot = await experiment.snapshot()
    assert snapshot.calls_used == 0
    assert snapshot.tokens_used == 0
    assert budget.settle_calls == [("trace-1", budget.reserve_calls[0][1], 0)]


@pytest.mark.asyncio
async def test_production_retriever_forwards_tenant_to_strict_retrieval() -> None:
    from docqa_ai.protocol.models import DocumentScope
    from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
    from docqa_ai.rag.repository import ChunkRecord, InMemoryVectorRepository
    from docqa_ai.rag.service import RetrievalService, RetrievalUnavailable
    from tests.conftest import DOCUMENT_ID, TENANT_ID

    embedder = OfflineEmbeddingProvider()
    vector = (await embedder.embed(["alpha"], 1.0))[0]
    repository = InMemoryVectorRepository(
        [
            ChunkRecord(
                vector_id=__import__("uuid").uuid4(),
                document_id=DOCUMENT_ID,
                chunk_index=0,
                content="alpha",
                embedding=tuple(vector),
                metadata={"index_version": "v1"},
                tenant_id=str(TENANT_ID),
            )
        ]
    )
    retrieval = RetrievalService(repository, embedder, require_tenant_id=True)
    scopes = (DocumentScope(document_id=DOCUMENT_ID, index_version="v1"),)
    evidences = await ProductionRagRetriever(retrieval, scopes, tenant_id=TENANT_ID).retrieve("alpha")
    assert [item.content for item in evidences] == ["alpha"]
    with pytest.raises(RetrievalUnavailable, match="tenant_id is required"):
        await ProductionRagRetriever(retrieval, scopes).retrieve("alpha")


@pytest.mark.asyncio
async def test_agentic_arm_uses_strict_retrieval_with_tenant_id() -> None:
    """agentic 图臂在严格模式检索桩下也能真正执行检索（而不是 503）。"""
    from docqa_ai.agent.rag_graph import AgenticRagGraph, QueryAnalysis, SynthesizedAnswer
    from docqa_ai.protocol.models import DocumentScope
    from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
    from docqa_ai.rag.repository import ChunkRecord, InMemoryVectorRepository
    from docqa_ai.rag.service import RetrievalService
    from tests.conftest import DOCUMENT_ID, TENANT_ID

    embedder = OfflineEmbeddingProvider()
    vector = (await embedder.embed(["alpha"], 1.0))[0]
    repository = InMemoryVectorRepository(
        [
            ChunkRecord(
                vector_id=__import__("uuid").uuid4(),
                document_id=DOCUMENT_ID,
                chunk_index=0,
                content="alpha",
                embedding=tuple(vector),
                metadata={"index_version": "v1"},
                tenant_id=str(TENANT_ID),
            )
        ]
    )
    retrieval = RetrievalService(repository, embedder, require_tenant_id=True, min_score=0.0)
    scopes = (DocumentScope(document_id=DOCUMENT_ID, index_version="v1"),)

    class Analyzer:
        async def analyze(self, question: str) -> QueryAnalysis:
            return QueryAnalysis(sub_queries=(question,), needs_decomposition=False)

    class Answerer:
        async def answer(self, question: str, chunks):
            return SynthesizedAnswer(answer="ok", citations=(1,), refused=False)

    graph = AgenticRagGraph(
        retriever=ProductionRagRetriever(retrieval, scopes, tenant_id=TENANT_ID),
        analyzer=Analyzer(),
        rewriter=None,
        answerer=Answerer(),
    )
    result = await graph.run("alpha")
    assert result.answer == "ok"
    assert result.citations == (1,)
    assert result.evidence and result.evidence[0].content == "alpha"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["agentic", "langchain"])
async def test_factory_uses_resolved_connection_and_request_limits(mode: str) -> None:
    from docqa_ai.agent.rag_graph_factory import _resolved_endpoint
    from docqa_ai.governance.model_connection import ResolvedPlanner

    settings = _settings(mode)
    factory = build_agentic_factory(settings) if mode == "agentic" else build_langchain_factory(settings)
    deadline = Deadline(5000)
    request = SimpleNamespace(trace_id="trace-77", document_scopes=(), tenant_id="tenant-1", max_rounds=1)
    resolved = ResolvedPlanner(
        planner=object(),  # type: ignore[arg-type]
        model="tenant-model",
        provider="openai",
        base_url="https://tenant.example.test/v1",
        api_key="tenant-key",
    )
    prepared = SimpleNamespace(resolved=resolved)
    port = factory(
        request=request,
        deadline=deadline,
        prepared=prepared,
        settings=settings,
        retrieval=object(),
        checkpointer=None,
        answer_sink=None,
        budget=_FakeBudget(),
        tracer=object(),
        experiment=_FakeExperiment(),
    )
    graph = port._graph
    chat = port._usage
    assert chat.model == "tenant-model"
    assert chat._base_url == "https://tenant.example.test/v1"
    assert chat._api_key == "tenant-key"
    assert chat._deadline is deadline
    assert chat._timeout_s == settings.llm_timeout_ms / 1000.0
    assert graph._max_rounds == 1
    assert graph._deadline is deadline
    assert graph._retriever._tenant_id == "tenant-1"
    assert _resolved_endpoint(settings, prepared) == (
        "https://tenant.example.test/v1",
        "tenant-key",
        "tenant-model",
        None,
    )
    await chat.aclose()
