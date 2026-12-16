"""LangChain 组件层等价单测（S5 升级第 3 步）.

验收（方案 §4.5）：
- `grep from langchain` 有真实命中（本文件与被测模块即为证据）；
- parser 结果与 rag_llm._extract_json_object 逐字等价（含代码块容错）；
- prompt system 文本逐字等于原常量（不删句不改写）；
- ProductionRetriever 只做接口适配，检索语义（top_k/score/顺序）不变。
"""

from __future__ import annotations

import pytest

from docqa_ai.agent.langchain_components import (
    ANSWER_PROMPT,
    REWRITE_PROMPT,
    UNDERSTAND_PROMPT,
    ProductionRetriever,
    parse_json_object,
)
from docqa_ai.agent.rag_llm import RagLLMError, _extract_json_object
from docqa_ai.agent.rag_prompts import (
    ANSWER_SYSTEM_PROMPT,
    QUERY_REWRITE_SYSTEM_PROMPT,
    QUERY_UNDERSTAND_SYSTEM_PROMPT,
)


@pytest.mark.parametrize(
    "content",
    [
        '{"answer": "x", "citations": [1,2], "refused": false}',
        '前置说明 {"needs_decomposition": false, "sub_queries": ["q"]} 后置说明',
        '{"queries": ["a", "b"], "extra": 1}',
        '{ \n "a": 1, \n "b": [true, null] \n }',
    ],
)
def test_parser_matches_legacy_extractor(content: str) -> None:
    assert parse_json_object(content) == _extract_json_object(content)


def test_parser_handles_code_fence_like_legacy() -> None:
    fenced = '```json\n{"queries": ["a"]}\n```'
    assert parse_json_object(fenced) == _extract_json_object(fenced)


@pytest.mark.parametrize(
    "content",
    [
        "没有 JSON",
        "乱码 {not json}",
        "[1,2,3]",  # 不是对象
    ],
)
def test_parser_failure_shape_matches_legacy(content: str) -> None:
    with pytest.raises(RagLLMError):
        parse_json_object(content)
    with pytest.raises(RagLLMError):
        _extract_json_object(content)


def test_system_prompts_verbatim() -> None:
    assert UNDERSTAND_PROMPT.format_messages(question="q")[0].content == QUERY_UNDERSTAND_SYSTEM_PROMPT
    assert REWRITE_PROMPT.format_messages(prompt="p")[0].content == QUERY_REWRITE_SYSTEM_PROMPT
    assert ANSWER_PROMPT.format_messages(prompt="p")[0].content == ANSWER_SYSTEM_PROMPT


def test_human_variables_rendered() -> None:
    assert UNDERSTAND_PROMPT.format_messages(question="问题X")[1].content == "用户问题：问题X"
    assert REWRITE_PROMPT.format_messages(prompt="提示Y")[1].content == "提示Y"
    assert ANSWER_PROMPT.format_messages(prompt="提示Z")[1].content == "提示Z"


def test_langchain_is_really_imported() -> None:
    """保证这不是空依赖：被测模块必须真的 import langchain_core。"""
    import inspect

    from docqa_ai.agent import langchain_components as lc

    source = inspect.getsource(lc)
    assert "from langchain_core" in source
    assert "ChatPromptTemplate" in source
    assert "JsonOutputParser" in source
    assert "BaseRetriever" in source


class _FakeChunk:
    def __init__(self, doc_id: str, idx: int, content: str, score: float) -> None:
        self.document_id = doc_id
        self.chunk_index = idx
        self.content = content
        self.score = score


class _FakeRetrieval:
    def __init__(self, chunks: list[_FakeChunk]) -> None:
        self._chunks = chunks
        self.calls: list[tuple] = []

    async def retrieve(self, query, scopes, *, deadline=None, top_k=None):
        self.calls.append((query, tuple(scopes), deadline, top_k))
        from docqa_ai.rag.service import RetrievalResult

        return RetrievalResult(
            chunks=tuple(self._chunks),
            top_score=max((c.score for c in self._chunks), default=0.0),
            masked_chunks=0,
            pii_categories=(),
        )


@pytest.mark.asyncio
async def test_production_retriever_preserves_semantics() -> None:
    chunks = [_FakeChunk("d1", 0, "正文一", 0.9), _FakeChunk("d2", 3, "正文二", 0.8)]
    fake = _FakeRetrieval(chunks)
    retriever = ProductionRetriever(fake, (), top_k=5)
    docs = await retriever._aget_relevant_documents("问题")
    assert [d.page_content for d in docs] == ["正文一", "正文二"]
    assert [d.metadata["score"] for d in docs] == [0.9, 0.8]
    assert [d.metadata["chunk_index"] for d in docs] == [0, 3]
    # 适配层只透传 top_k，不改检索本身
    assert fake.calls[0][3] == 5
