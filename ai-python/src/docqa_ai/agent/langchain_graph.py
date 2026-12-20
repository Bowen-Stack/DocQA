"""LangChain 臂：复用 AgenticRagGraph 编排，组件层换成 LangChain（第 4 步）.

设计（关键结论）：
- 编排层 100% 复用 `AgenticRagGraph`（StateGraph + interrupt + checkpointer），
  agentic 与 langchain 两臂的图结构、路由、证据评价逐字相同；
- 唯一变量是组件层：analyzer/rewriter/answerer 的 prompt 用 `ChatPromptTemplate`
  承载、JSON 解析用 `JsonOutputParser`（经 `parse_json_object`）、retriever 用
  `ProductionRetriever`（BaseRetriever 适配）；
- 因此两臂对照是纯粹的"组件层差异"，公平且可解释。

说明：三个组件的字段校验 / fallback / retry 逻辑与 `rag_llm.py` 的 LLM* 组件
逐字一致，只有"prompt 承载形式"和"parser"两处换成 LangChain——这是有意的，
让收益差异只能来自 LangChain 组件本身，不混入解析口径变化。
"""

from __future__ import annotations

from collections.abc import Sequence

from docqa_ai.agent.langchain_components import (
    ANSWER_PROMPT,
    REWRITE_PROMPT,
    UNDERSTAND_PROMPT,
    parse_json_object,
)
from docqa_ai.agent.rag_graph import (
    EVIDENCE_TOP_K,
    MAX_ROUNDS,
    SUPPORT_THRESHOLD,
    AgenticRagGraph,
    QueryAnalysis,
    SynthesizedAnswer,
)
from docqa_ai.agent.rag_llm import DashScopeChat, RagLLMError
from docqa_ai.agent.rag_prompts import build_answer_prompt, build_rewrite_prompt


class LCQueryAnalyzer:
    """LangChain 版查询理解：ChatPromptTemplate + JsonOutputParser。"""

    def __init__(self, chat: DashScopeChat, *, max_tokens: int = 256) -> None:
        self._chat = chat
        self._max_tokens = max_tokens
        self.fallbacks = 0

    async def analyze(self, question: str) -> QueryAnalysis:
        messages = UNDERSTAND_PROMPT.format_messages(question=question)
        try:
            content = await self._chat.complete(
                system=messages[0].content,
                user=messages[1].content,
                max_tokens=self._max_tokens,
                tag="understand",
            )
        except RagLLMError as exc:
            if exc.upstream_error_kind is not None:
                raise
            self.fallbacks += 1
            return QueryAnalysis(sub_queries=(question,), needs_decomposition=False)
        try:
            payload = parse_json_object(content)
            needs = payload.get("needs_decomposition")
            raw_queries = payload.get("sub_queries")
            if not isinstance(needs, bool) or not isinstance(raw_queries, list):
                raise RagLLMError("analyze 输出缺字段")
            queries = tuple(" ".join(item.split()) for item in raw_queries if isinstance(item, str) and item.strip())[
                :3
            ]
            if needs and not queries:
                raise RagLLMError("needs_decomposition=true 但 sub_queries 为空")
            if not needs:
                return QueryAnalysis(sub_queries=(question,), needs_decomposition=False)
            return QueryAnalysis(sub_queries=queries, needs_decomposition=True)
        except RagLLMError:
            self.fallbacks += 1
            return QueryAnalysis(sub_queries=(question,), needs_decomposition=False)


class LCQueryRewriter:
    """LangChain 版查询改写：ChatPromptTemplate + JsonOutputParser。"""

    def __init__(self, chat: DashScopeChat, *, max_tokens: int = 256) -> None:
        self._chat = chat
        self._max_tokens = max_tokens
        self.fallbacks = 0

    async def rewrite(
        self,
        *,
        question: str,
        attempted: Sequence[str],
        missing: Sequence[str],
        round_number: int,
        evidence: Sequence[str] = (),
    ) -> tuple[str, ...]:
        raw_prompt = build_rewrite_prompt(question, attempted, missing, round_number, evidence)
        messages = REWRITE_PROMPT.format_messages(prompt=raw_prompt)
        try:
            content = await self._chat.complete(
                system=messages[0].content,
                user=messages[1].content,
                max_tokens=self._max_tokens,
                tag="rewrite",
            )
            payload = parse_json_object(content)
            raw_queries = payload.get("queries")
            if not isinstance(raw_queries, list):
                raise RagLLMError("rewrite 输出缺 queries 字段")
            return tuple(" ".join(item.split()) for item in raw_queries if isinstance(item, str) and item.strip())[:2]
        except RagLLMError as exc:
            if exc.upstream_error_kind is not None:
                raise
            self.fallbacks += 1
            return ()


class LCAnswerer:
    """LangChain 版作答：ChatPromptTemplate + JsonOutputParser（字段校验与 LLMAnswerer 逐字一致）。"""

    def __init__(
        self,
        chat: DashScopeChat,
        *,
        tag: str = "answer",
        max_tokens: int = 512,
        json_retry: int = 1,
    ) -> None:
        self._chat = chat
        self._tag = tag
        self._max_tokens = max_tokens
        self._json_retry = json_retry

    async def answer(self, question: str, chunks: Sequence[str]) -> SynthesizedAnswer:
        raw_prompt = build_answer_prompt(question, chunks)
        messages = ANSWER_PROMPT.format_messages(prompt=raw_prompt)
        last_error: Exception | None = None
        for attempt in range(self._json_retry + 1):
            try:
                content = await self._chat.complete(
                    system=messages[0].content,
                    user=messages[1].content,
                    max_tokens=self._max_tokens,
                    tag=self._tag,
                )
                payload = parse_json_object(content)
                refused = payload.get("refused")
                if not isinstance(refused, bool):
                    raise RagLLMError("refused 字段缺失或不是布尔值")
                raw_citations = payload.get("citations", [])
                if not isinstance(raw_citations, list) or not all(
                    isinstance(item, int) and not isinstance(item, bool) for item in raw_citations
                ):
                    raise RagLLMError("citations 必须是整数数组")
                return SynthesizedAnswer(
                    answer=str(payload.get("answer", "")),
                    citations=tuple(raw_citations),
                    refused=refused,
                )
            except (RagLLMError, ValueError) as exc:
                last_error = exc
                if isinstance(exc, RagLLMError) and exc.upstream_error_kind is not None:
                    raise
                if attempt >= self._json_retry:
                    break
        if isinstance(last_error, RagLLMError) and last_error.upstream_error_kind is not None:
            raise last_error
        raise RagLLMError(f"作答输出解析失败: {last_error}")


def build_langchain_rag_graph(
    *,
    retriever,
    analyzer: LCQueryAnalyzer,
    rewriter: LCQueryRewriter | None,
    answerer: LCAnswerer,
    max_rounds: int = MAX_ROUNDS,
    support_threshold: float = SUPPORT_THRESHOLD,
    top_k: int = EVIDENCE_TOP_K,
    on_insufficient="answer",
    checkpointer=None,
    deadline=None,
) -> AgenticRagGraph:
    """构造 LangChain 臂：编排仍是 `AgenticRagGraph`，组件是 LC* 三件套。

    返回类型与 agentic 臂同为 `AgenticRagGraph`，因此 service 侧可共用
    `RAGGraphAdapter`，无需第三套调用路径。
    """
    return AgenticRagGraph(
        retriever=retriever,
        analyzer=analyzer,
        rewriter=rewriter,
        answerer=answerer,
        max_rounds=max_rounds,
        support_threshold=support_threshold,
        top_k=top_k,
        on_insufficient=on_insufficient,
        checkpointer=checkpointer,
        deadline=deadline,
    )


__all__ = [
    "LCQueryAnalyzer",
    "LCQueryRewriter",
    "LCAnswerer",
    "build_langchain_rag_graph",
]
