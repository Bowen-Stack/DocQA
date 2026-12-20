"""三臂适配器：把现有两张图（及第三臂）包成统一 `GraphPort`。

设计纪律：
- `BaselineAdapter` 对 `AgentGraph` 的调用与返回**逐字段等价**于 service 现状，
  默认臂接它时行为字节级不变；
- `AgenticAdapter` / `RAGGraphAdapter` 把 RAG 结果映射到同一 `GraphOutput`，
  `pending_review` 归一为 `pending_approval`（service 的挂起语义）；
- RAG 两臂的 token 从注入的 usage 账本取真实 delta（`_usage_snapshot` 同源口径），
  没有账本时填 0 并如实标注，不估算；
- adapter 不做治理、不做重试、不改 prompt，只做形状转换。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from docqa_ai.agent.graph import BUDGET_FALLBACK_ANSWER, AgentGraph, GraphResult
from docqa_ai.agent.graph_port import GraphInput, GraphOutput
from docqa_ai.agent.rag_graph import AgenticRagGraph, RagResult
from docqa_ai.agent.rag_llm import RagBudgetExceeded
from docqa_ai.providers.planner import PlanContext


class UsageSource(Protocol):
    """能提供 usage 快照的对象（`DashScopeChat` 满足此协议）。"""

    @property
    def usage(self) -> dict[str, Any]: ...


def _snapshot(source: UsageSource | None) -> dict[str, tuple[int, int]]:
    """取 usage 快照：tag -> (prompt_tokens, completion_tokens)。"""
    if source is None:
        return {}
    return {str(tag): (int(u.prompt_tokens), int(u.completion_tokens)) for tag, u in source.usage.items()}


def _token_delta(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> tuple[int, int]:
    """两快照间的 token delta（按 tag 求差后求和），与 closed_loop 的 usage_delta 同口径。"""
    tags = set(before) | set(after)
    prompt = sum(after.get(t, (0, 0))[0] - before.get(t, (0, 0))[0] for t in tags)
    completion = sum(after.get(t, (0, 0))[1] - before.get(t, (0, 0))[1] for t in tags)
    return max(0, prompt), max(0, completion)


def _from_graph_result(result: GraphResult) -> GraphOutput:
    """baseline 结果 → 统一输出：四字段逐字保留，RAG 字段填中性值。"""
    return GraphOutput(
        answer=result.answer,
        citation_indexes=result.citation_indexes,
        token_in=result.token_in,
        token_out=result.token_out,
        budget_exhausted=result.budget_exhausted,
        pending_approval=result.pending_approval,
        tool_executions=result.tool_executions,
    )


def _rag_citation_indexes(result: RagResult, plan_context: PlanContext) -> tuple[int, ...]:
    """把 RAG 图的 1-based 证据序号映射到上下文块索引。

    RAG 图的作答提示按 1..N 编号证据，返回的是「证据列表中的第几条」；而
    `build_agent_response` 用 `ContextBlock.index`（检索结果里的 0-based 位置）做引用
    查找。逐条按 `(document_id, chunk_index)` 对齐到本次请求的上下文块，不能假设
    两者恰好差 1：多跳检索/证据重排后证据顺序与初始上下文块顺序不一定一致。
    """
    blocks = tuple(getattr(plan_context, "context_blocks", ()))
    if not blocks:
        # 轻量替身/无上下文的单测保持原样，行为与改造前一致。
        return result.citations
    by_key = {(str(block.document_id), int(block.chunk_index)): block.index for block in blocks}
    mapped: list[int] = []
    for citation in result.citations:
        position = int(citation) - 1
        if 0 <= position < len(result.evidence):
            evidence = result.evidence[position]
            block_index = by_key.get((str(evidence.document_id), int(evidence.chunk_index)))
            if block_index is not None and block_index not in mapped:
                mapped.append(block_index)
    return tuple(mapped)


def _from_rag_result(
    result: RagResult,
    token_in: int = 0,
    token_out: int = 0,
    citation_indexes: tuple[int, ...] | None = None,
    rerank_tokens: int = 0,
) -> GraphOutput:
    """RAG 结果 → 统一输出。

    `pending_review` 是 RAG 图 interrupt() 的挂起载荷，映射到 service 的
    `pending_approval`；baseline 特有字段填中性值。token 由调用方从 usage
    账本算好后传入，不在此处估算。
    """
    return GraphOutput(
        answer=result.answer,
        citation_indexes=result.citations if citation_indexes is None else citation_indexes,
        token_in=token_in,
        token_out=token_out,
        # RAG 图不走 plan/tool 的预算停止；预算在 service 外壳硬停，这里恒 False。
        budget_exhausted=False,
        pending_approval=result.pending_review,
        refused=result.refused,
        sufficient=result.sufficient,
        top_score=result.top_score,
        rounds=result.rounds,
        sub_queries=result.sub_queries,
        dropped_citations=result.dropped_citations,
        rerank_tokens=max(0, rerank_tokens),
        extra={
            "sufficient": result.sufficient,
            "evidence_count": len(result.evidence),
            "evidence": result.evidence,
            "history": result.history,
        },
    )


class BaselineAdapter:
    """包装 `AgentGraph`（现有两节点图），默认臂。"""

    def __init__(self, graph: AgentGraph) -> None:
        self._graph = graph

    async def run(self, inp: GraphInput) -> GraphOutput:
        result: GraphResult = await self._graph.run(
            inp.plan_context,
            thread_id=inp.thread_id,
            resume=inp.resume,
            resume_value=inp.resume_value,
        )
        return _from_graph_result(result)


class AgenticAdapter:
    """包装 `AgenticRagGraph`（六节点 RAG 闭环），agentic 臂。

    `usage_source` 注入 `DashScopeChat`，用于取真实 token delta；不注入则 token 记 0。
    """

    def __init__(
        self,
        graph: AgenticRagGraph,
        usage_source: UsageSource | None = None,
        *,
        rerank_token_source: Callable[[], int] | None = None,
    ) -> None:
        self._graph = graph
        self._usage = usage_source
        self._rerank_token_source = rerank_token_source

    async def run(self, inp: GraphInput) -> GraphOutput:
        before = _snapshot(self._usage)
        result: RagResult = await self._graph.run(
            inp.question,
            thread_id=inp.thread_id,
            resume=inp.resume,
            resume_value=inp.resume_value,
        )
        token_in, token_out = _token_delta(before, _snapshot(self._usage))
        rerank_tokens = self._rerank_token_source() if self._rerank_token_source is not None else 0
        return _from_rag_result(
            result,
            token_in,
            token_out,
            _rag_citation_indexes(result, inp.plan_context),
            rerank_tokens,
        )


class RAGGraphAdapter:
    """包装任何 `run(question, ...) -> RagResult` 的图（agentic 与 langchain 共用）。

    与 `AgenticAdapter` 语义相同，独立命名是为了让第三臂在类型上显式可辨。
    """

    def __init__(
        self,
        graph: Any,
        usage_source: UsageSource | None = None,
        *,
        aclose: Any = None,
        rerank_token_source: Callable[[], int] | None = None,
    ) -> None:
        self._graph = graph
        self._usage = usage_source
        self._aclose = aclose
        self._rerank_token_source = rerank_token_source

    async def run(self, inp: GraphInput) -> GraphOutput:
        try:
            before = _snapshot(self._usage)
            try:
                result: RagResult = await self._graph.run(
                    inp.question,
                    thread_id=inp.thread_id,
                    resume=inp.resume,
                    resume_value=inp.resume_value,
                )
            except RagBudgetExceeded:
                # 额度门禁拒绝：与 baseline 的预算停止同形（零引用、预算耗尽标记）；
                # 已发生的真实 usage 已记入 chat 账本，按 delta 带出 token 计数。
                token_in, token_out = _token_delta(before, _snapshot(self._usage))
                rerank_tokens = self._rerank_token_source() if self._rerank_token_source is not None else 0
                return GraphOutput(
                    answer=BUDGET_FALLBACK_ANSWER,
                    citation_indexes=(),
                    token_in=token_in,
                    token_out=token_out,
                    budget_exhausted=True,
                    tool_executions=(),
                    rerank_tokens=max(0, rerank_tokens),
                )
            token_in, token_out = _token_delta(before, _snapshot(self._usage))
            rerank_tokens = self._rerank_token_source() if self._rerank_token_source is not None else 0
            return _from_rag_result(
                result,
                token_in,
                token_out,
                _rag_citation_indexes(result, inp.plan_context),
                rerank_tokens,
            )
        finally:
            # 生产工厂每次请求构造独立的 DashScopeChat/httpx client；终态/异常都要关闭。
            if self._aclose is not None:
                await self._aclose()
