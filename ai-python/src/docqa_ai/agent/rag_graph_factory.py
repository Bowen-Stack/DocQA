"""RAG 臂工厂（agentic / langchain）：装配服务侧注入所需的组件.

设计纪律：
- LLM 连接沿用评测同源的 `DOCQA_ANSWER_*` 环境变量（与 closed_loop 完全一致），
  不碰生产 planner 的加密凭据体系；缺 key 时返回 None，服务侧按 mode fail-fast；
- retriever 把 `RetrievalService` 适配成 `RagRetriever` 协议，document_id/chunk_id
  直接用生产 chunk 的真实字段，不依赖评测 catalog 的 ref 映射；
- 工厂返回 `Callable[..., GraphPort]`，与 service 的 `graph_factories` 注入点对接。
"""

from __future__ import annotations

import os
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

ANSWER_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ANSWER_MODEL = "qwen-plus"


def _api_key() -> str:
    for name in ("DOCQA_ANSWER_API_KEY", "DASHSCOPE_API_KEY"):
        value = os.getenv(name, "")
        if value:
            return value
    return ""


class ProductionRagRetriever:
    """把 `RetrievalService` 适配成 RAG 图的 `RagRetriever` 协议（生产版）.

    与评测版 `_ServiceRetriever` 的差别：评测依赖 catalog 的 chunk_id 映射以对齐
    golden set 的引用口径；生产直接用检索结果里的真实 document_id / chunk_index /
    chunk_id，不改排序、阈值与 top_k。
    """

    def __init__(self, retrieval: Any, scopes: Sequence[Any], *, deadline: Any = None) -> None:
        self._retrieval = retrieval
        self._scopes = tuple(scopes)
        self._deadline = deadline

    async def retrieve(self, query: str) -> Sequence[RagEvidence]:
        result = await self._retrieval.retrieve(query, self._scopes, deadline=self._deadline)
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


def _build_chat(api_key: str) -> DashScopeChat:
    client = httpx.AsyncClient(timeout=60.0)
    return DashScopeChat(client, api_key=api_key, base_url=ANSWER_BASE_URL, model=ANSWER_MODEL)


def build_agentic_factory() -> Callable[..., GraphPort] | None:
    """构造 agentic 臂 factory；缺 API key 返回 None（不阻断应用启动）。"""
    key = _api_key()
    if not key:
        return None
    chat = _build_chat(key)

    def factory(*, request, deadline, prepared, settings, retrieval, checkpointer, answer_sink, budget, tracer, **kw):
        rag_retriever = ProductionRagRetriever(retrieval, request.document_scopes, deadline=deadline)
        graph = AgenticRagGraph(
            retriever=rag_retriever,
            analyzer=LLMQueryAnalyzer(chat),
            rewriter=LLMQueryRewriter(chat),
            answerer=LLMAnswerer(chat, tag="loop_answer"),
            max_rounds=2,
            support_threshold=0.72,
            top_k=5,
            on_insufficient="answer",
            checkpointer=checkpointer,
        )
        return RAGGraphAdapter(graph, usage_source=chat)

    return factory


def build_langchain_factory() -> Callable[..., GraphPort] | None:
    """构造 langchain 臂 factory；缺 API key 返回 None。"""
    key = _api_key()
    if not key:
        return None
    chat = _build_chat(key)

    def factory(*, request, deadline, prepared, settings, retrieval, checkpointer, answer_sink, budget, tracer, **kw):
        # 图内 retriever 必须与 agentic 臂同协议（RagEvidence），保证两臂检索口径一致；
        # LangChain 组件层的体现落在 analyzer/rewriter/answerer 的 prompt 与 parser，
        # 以及生产检索的 BaseRetriever 适配（langchain_components.ProductionRetriever，独立可用）。
        lc_retriever = ProductionRagRetriever(retrieval, request.document_scopes, deadline=deadline)
        graph = build_langchain_rag_graph(
            retriever=lc_retriever,
            analyzer=LCQueryAnalyzer(chat),
            rewriter=LCQueryRewriter(chat),
            answerer=LCAnswerer(chat, tag="langchain_answer"),
            max_rounds=2,
            support_threshold=0.72,
            top_k=5,
            on_insufficient="answer",
            checkpointer=checkpointer,
        )
        return RAGGraphAdapter(graph, usage_source=chat)

    return factory


def build_graph_factories() -> dict[str, Callable[..., GraphPort]]:
    """供 lifespan 注入 service 的完整工厂表（baseline 由 service 内置，不在此）。"""
    factories: dict[str, Callable[..., GraphPort]] = {}
    agentic = build_agentic_factory()
    if agentic is not None:
        factories["agentic"] = agentic
    langchain = build_langchain_factory()
    if langchain is not None:
        factories["langchain"] = langchain
    return factories
