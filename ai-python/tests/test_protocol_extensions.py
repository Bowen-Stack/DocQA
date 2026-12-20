"""Java 网关对接扩展：引用定位、重排 token、模型错误分类与独立审批续跑。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from docqa_ai.agent.rag_llm import DashScopeChat, LLMAnswerer, RagLLMError
from docqa_ai.agent.service import AgentAskService
from docqa_ai.governance.budget import BudgetSnapshot, InMemoryBudgetStore
from docqa_ai.governance.kill_switch import StaticKillSwitch
from docqa_ai.protocol.errors import AgentError, model_call_failed, model_error_code
from docqa_ai.protocol.models import AgentAskResponse, Citation
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider, OpenAIEmbeddingProvider
from docqa_ai.providers.planner import (
    OfflinePlanner,
    OpenAIPlanner,
    PlanContext,
    PlannerOutput,
    PlannerStreamEvent,
    PlannerUnavailable,
)
from docqa_ai.providers.rerank import RerankedItem, RerankedItems
from docqa_ai.providers.upstream import classify_model_error
from docqa_ai.rag.repository import ChunkRecord, InMemoryVectorRepository
from docqa_ai.rag.service import RetrievalService
from docqa_ai.tools.calculator import CalculatorTool
from docqa_ai.tools.registry import ToolRegistry
from tests.conftest import DOCUMENT_ID, TENANT_ID, make_request, make_settings

CONTENT = "Python 的 GIL 是什么？Python 的 GIL 是全局解释器锁。"


def budget_store() -> InMemoryBudgetStore:
    return InMemoryBudgetStore(
        BudgetSnapshot(
            tokens_used=0,
            tool_calls_made=0,
            rounds_used=0,
            token_budget=8000,
            max_tool_calls=2,
            max_rounds=2,
            deadline_at="2026-10-27T10:00:10Z",
        )
    )


async def retrieval_with(
    content: str = CONTENT, *, metadata: dict[str, object] | None = None, reranker: object | None = None
) -> RetrievalService:
    embedder = OfflineEmbeddingProvider()
    vector = (await embedder.embed([content], 1.0))[0]
    meta: dict[str, object] = {"index_version": "v1"}
    meta.update(metadata or {})
    repository = InMemoryVectorRepository(
        [
            ChunkRecord(
                vector_id=uuid.uuid4(),
                document_id=DOCUMENT_ID,
                chunk_index=0,
                content=content,
                embedding=tuple(vector),
                metadata=meta,
                tenant_id=str(TENANT_ID),
            )
        ]
    )
    return RetrievalService(
        repository,
        embedder,
        min_score=0.0,
        reranker=reranker,  # type: ignore[arg-type]
    )


def service_with(planner: object, *, retrieval: RetrievalService | None = None) -> AgentAskService:
    return AgentAskService(
        make_settings(low_confidence_threshold=0.0),
        budget_store(),
        StaticKillSwitch(False),
        retrieval or RetrievalService(InMemoryVectorRepository(), OfflineEmbeddingProvider()),
        planner,  # type: ignore[arg-type]
        ToolRegistry([CalculatorTool()]),
    )


class _RerankWithTokens:
    model = "token-rerank"

    def __init__(self, tokens: int) -> None:
        self.tokens = tokens

    async def rerank(self, query: str, documents: list[str], timeout_s: float) -> list[RerankedItem]:
        return RerankedItems(
            [RerankedItem(index, float(len(documents) - index)) for index in range(len(documents))],
            total_tokens=self.tokens,
        )


class _FailingPlanner:
    model = "failing"

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def plan(self, context: PlanContext, timeout_s: float) -> PlannerOutput:
        raise self.error


class _FailingStreamPlanner:
    model = "failing-stream"

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def plan(self, context: PlanContext, timeout_s: float) -> PlannerOutput:
        raise AssertionError("stream must use astream")

    async def astream(self, context: PlanContext, timeout_s: float) -> AsyncIterator[PlannerStreamEvent]:
        raise self.error
        yield  # pragma: no cover


def _plan_context() -> PlanContext:
    return PlanContext(
        question="问题",
        history=(),
        context_blocks=(),
        observations=(),
        allowed_tools=(),
        round_number=1,
        max_rounds=2,
        max_output_tokens=64,
        model="test-model",
    )


def _payload_bytes(text: str) -> bytes:
    return text.encode("utf-8")


# ── 引用定位与协议字段 ──────────────────────────────────────────────────────


def test_citation_extensions_validate_and_serialize() -> None:
    citation = Citation(
        document_id=DOCUMENT_ID,
        chunk_index=0,
        score=0.9,
        snippet="片段",
        pageNo=7,
        location="第三章",
    )
    dumped = citation.model_dump(mode="json", by_alias=True)
    assert dumped["pageNo"] == 7
    assert dumped["location"] == "第三章"
    with pytest.raises(ValidationError):
        Citation(document_id=DOCUMENT_ID, chunk_index=0, score=0.9, snippet="x", pageNo=0)
    with pytest.raises(ValidationError):
        Citation(document_id=DOCUMENT_ID, chunk_index=0, score=0.9, snippet="x", location="长" * 201)


def test_response_rerank_tokens_default_and_non_negative() -> None:
    from datetime import UTC, datetime

    from docqa_ai.governance.audit import new_event
    from docqa_ai.protocol.models import PROTOCOL_VERSION

    response = AgentAskResponse(
        protocol_version=PROTOCOL_VERSION,
        trace_id="a" * 32,
        answer="ok",
        confidence=0.9,
        budget_status="OK",
        token_used=1,
        tool_calls_made=0,
        rounds_used=1,
        audit_events=[new_event("AGENT_COMPLETED", "agent_service", tokenCount=1)],
        finished_at=datetime.now(UTC),
    )
    assert response.model_dump(mode="json", by_alias=True)["rerankTokens"] == 0
    with pytest.raises(ValidationError):
        AgentAskResponse.model_validate({**response.model_dump(by_alias=True), "rerankTokens": -1})


async def test_sync_and_stream_map_citation_metadata_to_page_and_location() -> None:
    retrieval = await retrieval_with(metadata={"page_no": 7, "location": "第三章 第二节", "file_name": "notes.pdf"})
    service = service_with(OfflinePlanner(), retrieval=retrieval)
    request = make_request()
    response = await service.ask(request)
    assert response.citations
    citation = response.citations[0]
    assert citation.page_no == 7
    assert citation.location == "第三章 第二节"

    events = [event async for event in service.ask_stream(request)]
    done = events[-1]
    assert done.kind == "done" and done.response is not None
    assert done.response.citations[0].page_no == 7
    assert done.response.citations[0].location == "第三章 第二节"
    dumped = done.response.model_dump(mode="json", by_alias=True)
    assert dumped["citations"][0]["pageNo"] == 7
    assert dumped["citations"][0]["location"] == "第三章 第二节"


async def test_missing_location_falls_back_to_page_description() -> None:
    service = service_with(
        OfflinePlanner(),
        retrieval=await retrieval_with(metadata={"page_no": 4}),
    )
    response = await service.ask(make_request())
    assert response.citations[0].page_no == 4
    assert response.citations[0].location == "第 4 页"


# ── 重排 token 用量 ────────────────────────────────────────────────────────


async def test_rerank_usage_tokens_flow_to_sync_and_stream_responses() -> None:
    retrieval = await retrieval_with(reranker=_RerankWithTokens(57))
    service = service_with(OfflinePlanner(), retrieval=retrieval)
    response = await service.ask(make_request())
    assert response.rerank_tokens == 57

    events = [event async for event in service.ask_stream(make_request())]
    done = events[-1]
    assert done.kind == "done" and done.response is not None
    assert done.response.rerank_tokens == 57
    assert done.response.model_dump(mode="json", by_alias=True)["rerankTokens"] == 57


async def test_provider_reports_usage_tokens_without_changing_item_equality() -> None:
    items = RerankedItems([RerankedItem(0, 0.9)], total_tokens=79)
    assert items == [RerankedItem(0, 0.9)]
    assert items.total_tokens == 79

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"output": {"results": [{"index": 0, "relevance_score": 0.9}]}, "usage": {"total_tokens": 79}},
        )

    from docqa_ai.providers.rerank import DashScopeRerankProvider

    provider = DashScopeRerankProvider(
        "https://rerank.test/path",
        "key",
        "gte-rerank-v2",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    result = await provider.rerank("q", ["doc"], timeout_s=1.0)
    assert getattr(result, "total_tokens", None) == 79


# ── 模型错误分类 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, "", "AUTH_FAILED"),
        (403, "", "AUTH_FAILED"),
        (402, "", "INSUFFICIENT_QUOTA"),
        (404, "", "MODEL_NOT_FOUND"),
        (429, "", "RATE_LIMITED"),
        (429, '{"error":"insufficient quota"}', "INSUFFICIENT_QUOTA"),
        (429, '{"error":"rate limit exceeded"}', "RATE_LIMITED"),
        (400, '{"code":"Arrearage"}', "INSUFFICIENT_QUOTA"),
        (400, '{"error":"invalid api key"}', "AUTH_FAILED"),
        (400, '{"error":"bad request"}', None),
        (500, "internal error", None),
    ],
)
def test_classify_model_error(status: int, body: str, expected: str | None) -> None:
    assert classify_model_error(status, body) == expected


@pytest.mark.parametrize(
    ("status", "body", "expected_kind"),
    [
        (401, "SECRET-UPSTREAM-MARKER", "AUTH_FAILED"),
        (403, "SECRET-UPSTREAM-MARKER", "AUTH_FAILED"),
        (402, "SECRET-UPSTREAM-MARKER", "INSUFFICIENT_QUOTA"),
        (404, "SECRET-UPSTREAM-MARKER", "MODEL_NOT_FOUND"),
        (429, "insufficient quota SECRET-UPSTREAM-MARKER", "INSUFFICIENT_QUOTA"),
        (429, "SECRET-UPSTREAM-MARKER", "RATE_LIMITED"),
    ],
)
async def test_openai_planner_sync_classifies_upstream_errors(status: int, body: str, expected_kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body)

    planner = OpenAIPlanner(
        "https://llm.test/v1",
        "key",
        "test-model",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(PlannerUnavailable) as captured:
        await planner.plan(_plan_context(), 1.0)
    assert captured.value.upstream_status == status
    assert captured.value.upstream_error_kind == expected_kind
    assert "SECRET-UPSTREAM-MARKER" not in str(captured.value)


async def test_openai_planner_stream_classifies_auth_and_rate_limit() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, text="SECRET-UPSTREAM-MARKER")

    planner = OpenAIPlanner(
        "https://llm.test/v1",
        "key",
        "test-model",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(PlannerUnavailable) as captured:
        _ = [event async for event in planner.astream(_plan_context(), 1.0)]
    assert captured.value.upstream_status == 401
    assert captured.value.upstream_error_kind == "AUTH_FAILED"
    assert calls == 1  # 鉴权失败不重试
    assert "SECRET-UPSTREAM-MARKER" not in str(captured.value)


async def test_openai_planner_stream_rate_limit_retries_then_classifies() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, text="rate limit SECRET-UPSTREAM-MARKER")

    planner = OpenAIPlanner(
        "https://llm.test/v1",
        "key",
        "test-model",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(PlannerUnavailable) as captured:
        _ = [event async for event in planner.astream(_plan_context(), 1.0)]
    assert captured.value.upstream_status == 429
    assert captured.value.upstream_error_kind == "RATE_LIMITED"
    assert calls == 3
    assert "SECRET-UPSTREAM-MARKER" not in str(captured.value)


@pytest.mark.parametrize(
    ("kind", "expected_code"),
    [
        ("AUTH_FAILED", "AGT-MODEL-001"),
        ("INSUFFICIENT_QUOTA", "AGT-MODEL-002"),
        ("RATE_LIMITED", "AGT-MODEL-003"),
        ("MODEL_NOT_FOUND", "AGT-UPSTREAM-001"),
    ],
)
async def test_service_maps_model_errors_to_sanitized_problem(kind: str, expected_code: str) -> None:
    planner = _FailingPlanner(
        PlannerUnavailable(
            "upstream body SECRET-UPSTREAM-MARKER",
            upstream_status=401,
            upstream_error_kind=kind,
        )
    )
    with pytest.raises(AgentError) as captured:
        await service_with(planner).ask(make_request())
    error = captured.value
    assert error.code == expected_code
    assert error.status == 503
    assert error.upstream_error_kind == kind
    assert "SECRET-UPSTREAM-MARKER" not in error.detail
    assert "SECRET-UPSTREAM-MARKER" not in json.dumps(
        [event.payloadRedacted for event in error.audit_events], default=str
    )
    assert any(
        event.eventType == "AGENT_FAILED" and event.payloadRedacted.get("errorCode") == expected_code
        for event in error.audit_events
    )
    problem = error.to_problem()
    assert problem.upstreamErrorKind == kind
    assert "SECRET-UPSTREAM-MARKER" not in json.dumps(problem.as_dict(), default=str)


async def test_stream_path_maps_model_errors_same_as_sync() -> None:
    planner = _FailingStreamPlanner(
        PlannerUnavailable(
            "upstream body SECRET-UPSTREAM-MARKER",
            upstream_status=402,
            upstream_error_kind="INSUFFICIENT_QUOTA",
        )
    )
    with pytest.raises(AgentError) as captured:
        _ = [event async for event in service_with(planner).ask_stream(make_request())]
    assert captured.value.code == "AGT-MODEL-002"
    assert captured.value.upstream_error_kind == "INSUFFICIENT_QUOTA"


async def test_embedding_provider_errors_are_classified_through_retrieval() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="SECRET-UPSTREAM-MARKER")

    embedder = OpenAIEmbeddingProvider(
        "https://embed.test/v1",
        "key",
        "text-embedding-v3",
        1024,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    retrieval = RetrievalService(InMemoryVectorRepository(), embedder, min_score=0.0)
    with pytest.raises(AgentError) as captured:
        await service_with(OfflinePlanner(), retrieval=retrieval).ask(make_request())
    assert captured.value.code == "AGT-MODEL-001"
    assert captured.value.upstream_error_kind == "AUTH_FAILED"
    assert "SECRET-UPSTREAM-MARKER" not in captured.value.detail


async def test_rag_chat_errors_keep_kind_and_sanitize_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, text="SECRET-UPSTREAM-MARKER")

    chat = DashScopeChat(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        api_key="key",
        base_url="https://llm.test/v1",
        model="qwen-plus",
    )
    with pytest.raises(RagLLMError) as captured:
        await chat.complete(system="s", user="u", max_tokens=16, tag="answer")
    assert captured.value.upstream_status == 402
    assert captured.value.upstream_error_kind == "INSUFFICIENT_QUOTA"
    assert "SECRET-UPSTREAM-MARKER" not in str(captured.value)

    answerer = LLMAnswerer(chat, json_retry=0)
    with pytest.raises(RagLLMError) as captured_answer:
        await answerer.answer("q", ["chunk"])
    assert captured_answer.value.upstream_error_kind == "INSUFFICIENT_QUOTA"
    assert "SECRET-UPSTREAM-MARKER" not in str(captured_answer.value)


def test_model_error_code_mapping() -> None:
    assert model_error_code("AUTH_FAILED") == "AGT-MODEL-001"
    assert model_error_code("INSUFFICIENT_QUOTA") == "AGT-MODEL-002"
    assert model_error_code("RATE_LIMITED") == "AGT-MODEL-003"
    assert model_call_failed("AUTH_FAILED").upstream_error_kind == "AUTH_FAILED"


# ── 独立审批模式：Python 只需按 Java 透传的 resumeApproved 续跑 ───────────────


async def test_resume_approved_boolean_continues_pending_checkpoint() -> None:
    class _ToolThenFinal:
        model = "scripted-approval"

        def __init__(self) -> None:
            self.calls = 0

        async def plan(self, context: PlanContext, timeout_s: float) -> PlannerOutput:
            self.calls += 1
            if self.calls == 1:
                return PlannerOutput(kind="tool", tool_name="calculator", tool_input="1+1", token_in=1, token_out=1)
            return PlannerOutput(kind="final", answer="结果是 2", citation_indexes=(), token_in=1, token_out=1)

    saver = InMemorySaver()
    redis = FakeRedis(decode_responses=True)
    settings = make_settings(
        low_confidence_threshold=0.0,
        checkpoint_enabled=True,
        checkpoint_dsn="postgresql://checkpoint:test@127.0.0.1:5432/docqa_vec",
        tool_approval_enabled=True,
        high_risk_tools="calculator",
    )
    planner = _ToolThenFinal()
    service = AgentAskService(
        settings,
        budget_store(),
        StaticKillSwitch(False),
        RetrievalService(InMemoryVectorRepository(), OfflineEmbeddingProvider()),
        planner,  # type: ignore[arg-type]
        ToolRegistry([CalculatorTool()]),
        checkpointer=saver,
        redis=redis,
    )
    request = make_request(allowedTools=["calculator"], maxToolCalls=2, maxRounds=2)
    pending = await service.ask(request)
    assert pending.budget_status == "PENDING_APPROVAL"
    assert pending.pending_approval is not None

    resumed = await service.ask(
        make_request(allowedTools=["calculator"], maxToolCalls=2, maxRounds=2, resumeApproved=True)
    )
    assert resumed.pending_approval is None
    assert resumed.answer == "结果是 2"
    assert any(event.eventType == "TOOL_EXECUTED" for event in resumed.audit_events)
    assert resumed.budget_status in ("OK", "LOW_CONFIDENCE")
