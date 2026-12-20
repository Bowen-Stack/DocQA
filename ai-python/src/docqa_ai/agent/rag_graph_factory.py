"""RAG 臂工厂（agentic / langchain）：装配服务侧注入所需的组件.

设计纪律：
- LLM 连接复用生产 `Settings` 的 `DOCQA_AI_LLM_*`（与 planner 同一套 provider 配置，
  不再私读评测面的 `DOCQA_ANSWER_*`）；`Settings.validate_consistency` 在启动期保证
  `agent_graph_mode != baseline` 时 `llm_provider=openai` 且 key 非空；
- 每次请求单独构造 `DashScopeChat` + `httpx.AsyncClient`，并按本次请求的 trace_id
  绑定 `LLMCallGovernor`：每次真实外呼前向实验账本与每请求 token 预算占额，
  成功后按真实 usage 结算，失败退回——RAG 两臂不会绕过 baseline 的额度门禁；
- 闭环参数（阈值/轮数/top_k）来自 `Settings` 的 `DOCQA_AI_AGENT_GRAPH_*`，不写死在工厂里；
- retriever 把 `RetrievalService` 适配成 `RagRetriever` 协议，document_id/chunk_id
  直接用生产 chunk 的真实字段，不依赖评测 catalog 的 ref 映射；
- 工厂返回 `Callable[..., GraphPort]`，与 service 的 `graph_factories` 注入点对接。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import httpx

from docqa_ai.agent.adapters import RAGGraphAdapter
from docqa_ai.agent.graph_port import GraphPort
from docqa_ai.agent.langchain_graph import (
    LCAnswerer,
    LCQueryAnalyzer,
    LCQueryRewriter,
    build_langchain_rag_graph,
)
from docqa_ai.agent.rag_graph import AgenticRagGraph, RagEvidence
from docqa_ai.agent.rag_llm import DashScopeChat, LLMAnswerer, LLMQueryAnalyzer, LLMQueryRewriter
from docqa_ai.config import Settings
from docqa_ai.governance.budget import BudgetStore
from docqa_ai.governance.pinned_http import PinnedAsyncHTTPTransport


class ProductionRagRetriever:
    """把 `RetrievalService` 适配成 RAG 图的 `RagRetriever` 协议（生产版）.

    与评测版 `_ServiceRetriever` 的差别：评测依赖 catalog 的 chunk_id 映射以对齐
    golden set 的引用口径；生产直接用检索结果里的真实 document_id / chunk_index /
    chunk_id，不改排序、阈值与 top_k。
    """

    def __init__(
        self,
        retrieval: Any,
        scopes: Sequence[Any],
        *,
        deadline: Any = None,
        tenant_id: object | None = None,
    ) -> None:
        self._retrieval = retrieval
        self._scopes = tuple(scopes)
        self._deadline = deadline
        self._tenant_id = tenant_id
        self._rerank_tokens = 0

    @property
    def rerank_tokens(self) -> int:
        return self._rerank_tokens

    async def retrieve(self, query: str) -> Sequence[RagEvidence]:
        # 严格模式（生产装配 require_tenant_id=True）下缺租户标识会直接 503，
        # 因此必须把请求里的 tenantId 原样传给检索服务；兼容不接收该参数的测试替身。
        if self._tenant_id is not None:
            result = await self._retrieval.retrieve(
                query,
                self._scopes,
                deadline=self._deadline,
                tenant_id=self._tenant_id,
            )
        else:
            result = await self._retrieval.retrieve(query, self._scopes, deadline=self._deadline)
        raw_tokens = getattr(result, "rerank_tokens", 0)
        if isinstance(raw_tokens, int) and not isinstance(raw_tokens, bool):
            self._rerank_tokens += max(0, raw_tokens)
        evidences: list[RagEvidence] = []
        for position, chunk in enumerate(result.chunks, start=1):
            chunk_id = str(getattr(chunk, "chunk_id", "")) or (
                f"{getattr(chunk, 'document_id', '')}:{getattr(chunk, 'chunk_index', position - 1)}"
            )
            evidences.append(
                RagEvidence(
                    chunk_id=chunk_id,
                    document_id=str(getattr(chunk, "document_id", "")),
                    chunk_index=int(getattr(chunk, "chunk_index", position - 1)),
                    content=str(getattr(chunk, "content", "")),
                    score=float(getattr(chunk, "score", 0.0)),
                    rank=position,
                )
            )
        return tuple(evidences)


class BudgetedCallGovernor:
    """把单次 RAG LLM 外呼接入实验账本（全局）与每请求 token 预算（trace 级）.

    语义与 baseline `AgentGraph._plan` 一致：
    - 先 `experiment.authorize_call`（全局额度），再 `budget.reserve_tokens`（每轮/每请求预算）；
    - `reserve_tokens` 被拒时退回刚占的实验调用额度（外呼没发生，不能白吃一份）；
    - 成功后 `budget.settle_tokens` 用真实 token 对账，`experiment.settle_call` 同步真实 usage；
    - 外呼未发生（连接失败/HTTP 非 200）时 `release` 退预订与调用数。
    """

    def __init__(self, budget: BudgetStore, experiment: Any, trace_id: str) -> None:
        self._budget = budget
        self._experiment = experiment
        self._trace_id = trace_id

    async def authorize(self, reserved: int) -> bool:
        if self._experiment is not None and not await self._experiment.authorize_call(reserved):
            return False
        try:
            reserved_ok = await self._budget.reserve_tokens(self._trace_id, reserved)
        except BaseException:
            if self._experiment is not None:
                await self._experiment.release_call(reserved)
            raise
        if not reserved_ok:
            if self._experiment is not None:
                await self._experiment.release_call(reserved)
            return False
        return True

    async def settle(self, reserved: int, actual: int) -> bool:
        try:
            settlement = await self._budget.settle_tokens(self._trace_id, reserved, actual)
        finally:
            # 即使每请求预算结算失败，全局账本也必须按同一次终态结算，不留预占。
            if self._experiment is not None:
                await self._experiment.settle_call(reserved, actual)
        return bool(settlement.overrun)

    async def release(self, reserved: int) -> None:
        try:
            await self._budget.settle_tokens(self._trace_id, reserved, 0)
        finally:
            if self._experiment is not None:
                await self._experiment.release_call(reserved)


def _resolved_endpoint(
    settings: Settings,
    prepared: Any,
) -> tuple[str, str, str, Any]:
    """按请求解析出的模型连接优先，缺失时才回退到 env Settings（与 baseline 图臂一致）。"""

    resolved = getattr(prepared, "resolved", None)
    if resolved is not None:
        planner = getattr(resolved, "planner", None)
        base_url = getattr(resolved, "base_url", "") or getattr(planner, "_base_url", "")
        api_key = getattr(resolved, "api_key", "") or getattr(planner, "_api_key", "")
        model = getattr(resolved, "model", "") or getattr(planner, "model", "") or settings.llm_model
        if base_url:
            return (
                str(base_url),
                str(api_key),
                str(model),
                getattr(resolved, "target", None),
            )
    return (
        settings.llm_base_url,
        settings.llm_api_key.get_secret_value(),
        settings.llm_model,
        None,
    )


def _build_chat(
    settings: Settings,
    *,
    budget: BudgetStore,
    experiment: Any,
    trace_id: str,
    prepared: Any,
    deadline: Any,
) -> DashScopeChat:
    base_url, api_key, model, target = _resolved_endpoint(settings, prepared)
    timeout_s = settings.llm_timeout_ms / 1000.0
    transport = PinnedAsyncHTTPTransport(target) if target is not None else None
    client = httpx.AsyncClient(timeout=timeout_s, transport=transport)
    governor = BudgetedCallGovernor(budget, experiment, trace_id)
    return DashScopeChat(
        client,
        api_key=api_key,
        base_url=base_url,
        model=model,
        governor=governor,
        timeout_s=timeout_s,
        deadline=deadline,
    )


def build_agentic_factory(settings: Settings) -> Callable[..., GraphPort]:
    """按当前 Settings 构造 agentic 臂 factory（配置一致性已由 Settings 启动期校验）。"""

    def factory(
        *,
        request,
        deadline,
        prepared,
        settings,
        retrieval,
        checkpointer,
        answer_sink,
        budget,
        tracer,
        experiment=None,
        **kw,
    ):
        chat = _build_chat(
            settings,
            budget=budget,
            experiment=experiment,
            trace_id=request.trace_id,
            prepared=prepared,
            deadline=deadline,
        )
        rag_retriever = ProductionRagRetriever(
            retrieval,
            request.document_scopes,
            deadline=deadline,
            tenant_id=getattr(request, "tenant_id", None),
        )
        requested_rounds = int(getattr(request, "max_rounds", settings.agent_graph_max_rounds))
        graph = AgenticRagGraph(
            retriever=rag_retriever,
            analyzer=LLMQueryAnalyzer(chat),
            rewriter=LLMQueryRewriter(chat),
            answerer=LLMAnswerer(chat, tag="loop_answer"),
            max_rounds=max(1, min(settings.agent_graph_max_rounds, requested_rounds)),
            support_threshold=settings.agent_graph_support_threshold,
            top_k=settings.agent_graph_top_k,
            on_insufficient="answer",
            checkpointer=checkpointer,
            deadline=deadline,
        )
        return RAGGraphAdapter(
            graph,
            usage_source=chat,
            aclose=chat.aclose,
            rerank_token_source=lambda: rag_retriever.rerank_tokens,
        )

    return factory


def build_langchain_factory(settings: Settings) -> Callable[..., GraphPort]:
    """按当前 Settings 构造 langchain 臂 factory（配置一致性已由 Settings 启动期校验）。"""

    def factory(
        *,
        request,
        deadline,
        prepared,
        settings,
        retrieval,
        checkpointer,
        answer_sink,
        budget,
        tracer,
        experiment=None,
        **kw,
    ):
        chat = _build_chat(
            settings,
            budget=budget,
            experiment=experiment,
            trace_id=request.trace_id,
            prepared=prepared,
            deadline=deadline,
        )
        # 图内 retriever 必须与 agentic 臂同协议（RagEvidence），保证两臂检索口径一致；
        # LangChain 组件层的体现落在 analyzer/rewriter/answerer 的 prompt 与 parser，
        # 以及生产检索的 BaseRetriever 适配（langchain_components.ProductionRetriever，独立可用）。
        lc_retriever = ProductionRagRetriever(
            retrieval,
            request.document_scopes,
            deadline=deadline,
            tenant_id=getattr(request, "tenant_id", None),
        )
        requested_rounds = int(getattr(request, "max_rounds", settings.agent_graph_max_rounds))
        graph = build_langchain_rag_graph(
            retriever=lc_retriever,
            analyzer=LCQueryAnalyzer(chat),
            rewriter=LCQueryRewriter(chat),
            answerer=LCAnswerer(chat, tag="langchain_answer"),
            max_rounds=max(1, min(settings.agent_graph_max_rounds, requested_rounds)),
            support_threshold=settings.agent_graph_support_threshold,
            top_k=settings.agent_graph_top_k,
            on_insufficient="answer",
            checkpointer=checkpointer,
            deadline=deadline,
        )
        return RAGGraphAdapter(
            graph,
            usage_source=chat,
            aclose=chat.aclose,
            rerank_token_source=lambda: lc_retriever.rerank_tokens,
        )

    return factory


def build_graph_factories(settings: Settings) -> dict[str, Callable[..., GraphPort]]:
    """供 lifespan 注入 service 的工厂表（只装配当前选中的臂；baseline 由 service 内置）。"""
    if settings.agent_graph_mode == "baseline":
        return {}
    factories: dict[str, Callable[..., GraphPort]] = {}
    if settings.agent_graph_mode == "agentic":
        factories["agentic"] = build_agentic_factory(settings)
    elif settings.agent_graph_mode == "langchain":
        factories["langchain"] = build_langchain_factory(settings)
    return factories
