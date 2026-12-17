"""LangChain 臂组件等价单测（第 4 步）.

验收：
- LC* 三组件与 rag_llm 的 LLM* 组件对同一模型输出给出相同结果；
- fallback / retry 语义一致；
- 两臂共用 AgenticRagGraph 编排（build_langchain_rag_graph 返回同类型）。
"""

from __future__ import annotations

import pytest

from docqa_ai.agent.langchain_graph import (
    LCAnswerer,
    LCQueryAnalyzer,
    LCQueryRewriter,
    build_langchain_rag_graph,
)
from docqa_ai.agent.rag_graph import AgenticRagGraph
from docqa_ai.agent.rag_llm import LLMAnswerer, LLMQueryAnalyzer, LLMQueryRewriter


class _StubChat:
    """假 chat：按 tag 返回预置内容，记录 system/user，不联网。"""

    def __init__(self, replies: dict[str, str]) -> None:
        self._replies = replies
        self.seen: list[tuple[str, str, str]] = []
        self.usage: dict = {}

    async def complete(self, *, system, user, max_tokens, tag, temperature=0.0):
        self.seen.append((tag, system, user))
        seq = self._replies.get(tag, [])
        if isinstance(seq, list):
            content = seq.pop(0) if seq else ""
        else:
            content = seq
        return content

    @property
    def model(self) -> str:
        return "stub"


@pytest.mark.asyncio
async def test_analyzer_equivalence() -> None:
    reply = '{"needs_decomposition": true, "sub_queries": ["原问题", "补充检索式"]}'
    lc = LCQueryAnalyzer(_StubChat({"understand": reply}))
    legacy = LLMQueryAnalyzer(_StubChat({"understand": reply}))
    lc_r = await lc.analyze("原问题")
    lg_r = await legacy.analyze("原问题")
    assert lc_r == lg_r
    assert lc_r.needs_decomposition is True


@pytest.mark.asyncio
async def test_analyzer_fallback_equivalence() -> None:
    lc = LCQueryAnalyzer(_StubChat({"understand": "不是 JSON"}))
    legacy = LLMQueryAnalyzer(_StubChat({"understand": "不是 JSON"}))
    lc_r = await lc.analyze("问题")
    lg_r = await legacy.analyze("问题")
    assert lc_r == lg_r == type(lg_r)(sub_queries=("问题",), needs_decomposition=False)
    assert lc.fallbacks == legacy.fallbacks == 1


@pytest.mark.asyncio
async def test_rewriter_equivalence() -> None:
    reply = '{"queries": [" 检索式一 ", "检索式二"]}'
    lc = LCQueryRewriter(_StubChat({"rewrite": reply}))
    legacy = LLMQueryRewriter(_StubChat({"rewrite": reply}))
    kwargs = dict(question="q", attempted=(), missing=("缺口",), round_number=1)
    assert await lc.rewrite(**kwargs) == await legacy.rewrite(**kwargs) == ("检索式一", "检索式二")


@pytest.mark.asyncio
async def test_answerer_equivalence() -> None:
    reply = '{"answer": "答案", "citations": [1,2], "refused": false}'
    lc = LCAnswerer(_StubChat({"answer": reply}))
    legacy = LLMAnswerer(_StubChat({"answer": reply}))
    lc_r = await lc.answer("q", ("块一", "块二"))
    lg_r = await legacy.answer("q", ("块一", "块二"))
    assert lc_r == lg_r


@pytest.mark.asyncio
async def test_answerer_retry_equivalence() -> None:
    # 第一次坏 JSON，第二次合法 —— 两臂都靠 retry 成功
    replies = ["坏 JSON", '{"answer": "ok", "citations": [], "refused": false}']
    lc = LCAnswerer(_StubChat({"answer": list(replies)}))
    legacy = LLMAnswerer(_StubChat({"answer": list(replies)}))
    lc_r = await lc.answer("q", ())
    lg_r = await legacy.answer("q", ())
    assert lc_r == lg_r
    assert lc_r.answer == "ok"


def test_build_returns_same_graph_type() -> None:
    # 两臂共用 AgenticRagGraph 编排：返回类型相同是"唯组件层差异"的结构保证
    graph = build_langchain_rag_graph(
        retriever=object(),  # 只验证构造分派，不跑图
        analyzer=LCQueryAnalyzer(_StubChat({})),
        rewriter=None,
        answerer=LCAnswerer(_StubChat({})),
    )
    assert isinstance(graph, AgenticRagGraph)


@pytest.mark.asyncio
async def test_lc_prompt_goes_through_template() -> None:
    """确认 LC 组件真的用了 ChatPromptTemplate 生成 system/user（非空依赖证据）。"""
    chat = _StubChat({"understand": '{"needs_decomposition": false, "sub_queries": []}'})
    await LCQueryAnalyzer(chat).analyze("问题X")
    tag, system, user = chat.seen[0]
    assert tag == "understand"
    assert "只输出一个 JSON 对象" in system  # 来自 QUERY_UNDERSTAND_SYSTEM_PROMPT
    assert user == "用户问题：问题X"  # 来自 UNDERSTAND_PROMPT 的 human 模板


# ---------------------------------------------------------------------------
# 字段校验与重试耗尽：与编排侧的口径必须一致
# ---------------------------------------------------------------------------


async def test_analyzer_rejects_malformed_fields_and_filters_queries() -> None:
    bad_needs = LCQueryAnalyzer(_StubChat({"understand": '{"needs_decomposition": "yes", "sub_queries": []}'}))
    result = await bad_needs.analyze("问题")
    assert result.sub_queries == ("问题",)
    assert result.needs_decomposition is False
    assert bad_needs.fallbacks == 1

    missing_queries = LCQueryAnalyzer(_StubChat({"understand": '{"needs_decomposition": true, "sub_queries": []}'}))
    await missing_queries.analyze("问题")
    assert missing_queries.fallbacks == 1

    mixed = LCQueryAnalyzer(
        _StubChat({"understand": '{"needs_decomposition": true, "sub_queries": [" 甲  乙 ", 3, "   ", "丙"]}'})
    )
    parsed = await mixed.analyze("问题")
    assert parsed == type(parsed)(sub_queries=("甲 乙", "丙"), needs_decomposition=True)
    assert mixed.fallbacks == 0


async def test_rewriter_rejects_non_list_and_filters_items() -> None:
    bad = LCQueryRewriter(_StubChat({"rewrite": '{"queries": "不是数组"}'}))
    assert await bad.rewrite(question="q", attempted=(), missing=(), round_number=1) == ()
    assert bad.fallbacks == 1

    mixed = LCQueryRewriter(_StubChat({"rewrite": '{"queries": [" 检索式一 ", 7, "  ", "检索式二", "多余"]}'}))
    assert await mixed.rewrite(question="q", attempted=(), missing=(), round_number=1) == ("检索式一", "检索式二")
    assert mixed.fallbacks == 0


async def test_answerer_rejects_invalid_fields_and_exhausts_retry() -> None:
    from docqa_ai.agent.rag_llm import RagLLMError

    bad_refused = LCAnswerer(_StubChat({"answer": '{"refused": "no", "citations": []}'}), json_retry=0)
    with pytest.raises(RagLLMError, match="作答输出解析失败"):
        await bad_refused.answer("q", ())

    bad_citations = LCAnswerer(
        _StubChat({"answer": ['{"refused": false, "citations": [true]}', '{"refused": false, "citations": "x"}']}),
        json_retry=1,
    )
    with pytest.raises(RagLLMError, match="作答输出解析失败"):
        await bad_citations.answer("q", ())
    assert len(bad_citations._chat.seen) == 2
