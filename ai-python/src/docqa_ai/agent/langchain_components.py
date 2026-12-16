"""LangChain 组件层（S5 升级第三臂使用）.

目标：让 LangChain 从"只有依赖声明"变成真实可运行组件，且不改变 S3/S4
已冻结的生成层口径。三处真实使用 `langchain_core`（1.x）：

1. `ChatPromptTemplate`：承载 `rag_prompts.py` 的 system/user 文本（逐字复用常量）；
2. `JsonOutputParser`：替换手写 JSON 提取的 json.loads 那一步，前面保留原函数的
   "剥代码块 + 取第一个 {}" 预处理——因为 LangChain parser 不接受代码块包裹，
   而模型实际会返回 ```json ... ```，去掉预处理会改变 fallback 行为；
3. `BaseRetriever`：把生产 `RetrievalService` 适配成 LangChain 标准检索器接口。

设计纪律：
- 只依赖 langchain-core（已声明），不引入 langchain 主包、不引 Agent 框架；
- prompt 文本逐字来自 rag_prompts，不删句不改写；
- retriever 只做接口适配，排序/阈值/top_k 全走原服务，不改检索语义；
- 所有解析失败沿用 rag_llm 的 RagLLMError 口径，由调用方决定 fallback。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.documents import Document
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from pydantic import Field as PydanticField

from docqa_ai.agent.rag_llm import RagLLMError
from docqa_ai.agent.rag_prompts import (
    ANSWER_SYSTEM_PROMPT,
    QUERY_REWRITE_SYSTEM_PROMPT,
    QUERY_UNDERSTAND_SYSTEM_PROMPT,
)
from docqa_ai.governance.budget import Deadline
from docqa_ai.protocol.models import DocumentScope
from docqa_ai.rag.service import RetrievalService

# ---------------------------------------------------------------------------
# ① ChatPromptTemplate：逐字复用 rag_prompts 常量
# ---------------------------------------------------------------------------

# 用 mustache 而非 f-string：system 文本里含 JSON 示例 {"key": ...}，
# f-string 会把 {key} 误当模板变量导致 KeyError；mustache 只认 {{var}}，
# system 文本因此逐字保留（有单测断言 == 原常量）。
UNDERSTAND_PROMPT = ChatPromptTemplate.from_messages(
    [("system", QUERY_UNDERSTAND_SYSTEM_PROMPT), ("human", "用户问题：{{question}}")],
    template_format="mustache",
)
REWRITE_PROMPT = ChatPromptTemplate.from_messages(
    [("system", QUERY_REWRITE_SYSTEM_PROMPT), ("human", "{{prompt}}")],
    template_format="mustache",
)
ANSWER_PROMPT = ChatPromptTemplate.from_messages(
    [("system", ANSWER_SYSTEM_PROMPT), ("human", "{{prompt}}")],
    template_format="mustache",
)


# ---------------------------------------------------------------------------
# ② JsonOutputParser：保留容错预处理，json.loads 交给 LangChain
# ---------------------------------------------------------------------------

_JSON_PARSER = JsonOutputParser()


def parse_json_object(content: str) -> dict[str, object]:
    """LangChain JsonOutputParser + 原容错预处理，输出与 rag_llm 逐字等价.

    预处理与 `rag_llm._extract_json_object` 一致（剥代码块 + 取第一个 {...}），
    真正的反序列化交给 LangChain 的 `JsonOutputParser.parse`；异常统一映射回
    `RagLLMError`，保持调用方 fallback 语义不变。
    """
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :] if "{" in text else text
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise RagLLMError(f"模型未返回 JSON: {content[:160]}")
    try:
        payload = _JSON_PARSER.parse(text[start : end + 1])
    except Exception as exc:  # noqa: BLE001 - LangChain 抛 OutputParserException，统一映射
        raise RagLLMError(f"模型返回的 JSON 无法解析: {content[:160]}") from exc
    if not isinstance(payload, dict):
        raise RagLLMError("模型返回的 JSON 不是对象")
    return payload


# ---------------------------------------------------------------------------
# ③ BaseRetriever：把 RetrievalService 适配成 LangChain 标准检索器
# ---------------------------------------------------------------------------


class ProductionRetriever(BaseRetriever):
    """LangChain BaseRetriever 适配层：invoke(query) -> RetrievalService.retrieve.

    字段用私有名 + Pydantic Field 声明，避免与 BaseRetriever 的公共字段冲突。
    `chunk_id` 放 metadata，document 的 page_content 用明文正文（已在检索服务里脱敏）。
    """

    # Pydantic v2 不允许下划线开头字段名，用正常名 + exclude 避免进序列化。
    # retrieval 用 Any：适配层只依赖 .retrieve 协议，生产 RetrievalService 与测试替身都可注入。
    retrieval: Any = PydanticField(exclude=True)
    scopes: tuple[DocumentScope, ...] = PydanticField(exclude=True)
    deadline: Deadline | None = PydanticField(default=None, exclude=True)
    top_k: int | None = PydanticField(default=None, exclude=True)

    def __init__(
        self,
        retrieval: RetrievalService,
        scopes: Sequence[DocumentScope],
        *,
        deadline: Deadline | None = None,
        top_k: int | None = None,
    ) -> None:
        super().__init__(
            retrieval=retrieval,
            scopes=tuple(scopes),
            deadline=deadline,
            top_k=top_k,
        )

    def _get_relevant_documents(self, query: str, *, run_manager: Any = None) -> list[Document]:
        """标准接口：同步外壳调用异步检索（本适配层在 async 上下文由 aretrieve 使用）。"""
        import asyncio

        return asyncio.get_event_loop().run_until_complete(self._get_relevant_documents_async(query))

    async def _get_relevant_documents_async(self, query: str) -> list[Document]:
        result = await self.retrieval.retrieve(
            query,
            self.scopes,
            deadline=self.deadline,
            top_k=self.top_k,
        )
        docs: list[Document] = []
        for chunk in result.chunks:
            docs.append(
                Document(
                    page_content=str(getattr(chunk, "content", "")),
                    metadata={
                        "chunk_id": str(getattr(chunk, "chunk_id", "")),
                        "document_id": str(getattr(chunk, "document_id", "")),
                        "chunk_index": int(getattr(chunk, "chunk_index", 0)),
                        "score": float(getattr(chunk, "score", 0.0)),
                    },
                )
            )
        return docs

    async def _aget_relevant_documents(self, query: str, *, run_manager: Any = None) -> list[Document]:
        return await self._get_relevant_documents_async(query)


__all__ = [
    "UNDERSTAND_PROMPT",
    "REWRITE_PROMPT",
    "ANSWER_PROMPT",
    "parse_json_object",
    "ProductionRetriever",
]
