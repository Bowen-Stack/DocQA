"""Agentic RAG 闭环的真实 LLM 组件（DashScope OpenAI 兼容 chat）。

三个组件各自只做一件事，全部 temperature=0，并把真实 usage 记到 `DashScopeChat.usage`：

- `LLMQueryAnalyzer`：查询理解（是否分解、分解出的检索式）；
- `LLMQueryRewriter`：证据不足时改写检索式；
- `LLMAnswerer`：基于证据块作答/拒答（prompt 与 `eval/answers.py` 共用 `rag_prompts.py`）。

解析失败一律记 fallback/抛错，不猜内容：分析失败退回「单跳原问题」（最保守、不改检索行为），
改写失败返回空（闭环收口到不足分支），作答失败抛 `RagLLMError` 由评测记录为解析失败题。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from docqa_ai.agent.errors import DeadlineExceeded
from docqa_ai.agent.rag_graph import QueryAnalysis, SynthesizedAnswer
from docqa_ai.agent.rag_prompts import (
    ANSWER_SYSTEM_PROMPT,
    QUERY_REWRITE_SYSTEM_PROMPT,
    QUERY_UNDERSTAND_SYSTEM_PROMPT,
    build_answer_prompt,
    build_rewrite_prompt,
)
from docqa_ai.governance.budget import BudgetError, Deadline
from docqa_ai.providers.tokens import estimate_tokens
from docqa_ai.providers.upstream import classify_model_error


class RagLLMError(Exception):
    """LLM 调用失败或输出不符合约定。"""

    def __init__(
        self,
        message: str = "",
        *,
        upstream_status: int | None = None,
        upstream_error_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.upstream_status = upstream_status
        self.upstream_error_kind = upstream_error_kind


class RagBudgetExceeded(BudgetError):
    """实验账本或每请求 token 预算拒绝本次 LLM 外呼（fail-closed，零外呼）。"""


class LLMCallGovernor(Protocol):
    """单次 LLM 外呼的账本门禁：调用前占额，成功后按真实 usage 结算，失败退回。"""

    async def authorize(self, reserved: int) -> bool: ...

    async def settle(self, reserved: int, actual: int) -> bool:
        """结算并返回是否已越过每请求 token 预算。"""
        ...

    async def release(self, reserved: int) -> None: ...


@dataclass
class LLMUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    failures: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "failures": self.failures,
        }


class DashScopeChat:
    """最小 chat 客户端：一个共享的 httpx 客户端 + 分角色 usage 账本."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        base_url: str,
        model: str,
        governor: LLMCallGovernor | None = None,
        timeout_s: float | None = None,
        deadline: Deadline | None = None,
    ) -> None:
        if not api_key:
            raise RagLLMError("缺少 LLM API key（DOCQA_ANSWER_API_KEY / DASHSCOPE_API_KEY）")
        self._client = client
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._governor = governor
        self._timeout_s = timeout_s
        self._deadline = deadline
        self.usage: dict[str, LLMUsage] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    @property
    def model(self) -> str:
        return self._model

    def _ledger(self, tag: str) -> LLMUsage:
        return self.usage.setdefault(tag, LLMUsage())

    def _effective_timeout(self, timeout_s: float | None) -> float | None:
        """配置超时与请求剩余时间取较小值；到期直接拒绝发起外呼。"""

        if self._deadline is not None and self._deadline.expired():
            raise DeadlineExceeded("deadline expired before model call")
        timeout = self._timeout_s
        if timeout_s is not None:
            timeout = timeout_s if timeout is None else min(timeout, timeout_s)
        if self._deadline is not None:
            remaining = self._deadline.remaining_seconds()
            timeout = remaining if timeout is None else min(timeout, remaining)
        if timeout is not None and timeout <= 0:
            raise DeadlineExceeded("deadline expired before model call")
        return timeout

    async def complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
        tag: str,
        temperature: float = 0.0,
        timeout_s: float | None = None,
    ) -> str:
        effective_timeout = self._effective_timeout(timeout_s)
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"}
        reserved = estimate_tokens(system) + estimate_tokens(user) + max_tokens
        governor = self._governor
        if governor is not None and not await governor.authorize(reserved):
            # 未外呼被拒：不创建 usage 账本项（既不是成功调用也不是外呼失败）。
            raise RagBudgetExceeded("experiment or per-request budget denied the LLM call")
        ledger = self._ledger(tag)
        started = time.perf_counter()
        settled = False

        async def release_once() -> None:
            nonlocal settled
            if governor is None or settled:
                return
            settled = True
            await governor.release(reserved)

        async def settle_once(actual: int) -> bool:
            nonlocal settled
            if governor is None or settled:
                return False
            settled = True
            return await governor.settle(reserved, actual)

        try:
            post_kwargs: dict[str, object] = {"json": payload, "headers": headers}
            if effective_timeout is not None:
                post_kwargs["timeout"] = httpx.Timeout(max(0.01, effective_timeout))
            try:
                response = await self._client.post(f"{self._base_url}/chat/completions", **post_kwargs)  # type: ignore[arg-type]
            except httpx.HTTPError as exc:
                ledger.failures += 1
                await release_once()
                raise RagLLMError(f"chat 请求失败: {type(exc).__name__}") from exc
            if response.status_code != 200:
                ledger.failures += 1
                await release_once()
                kind = classify_model_error(response.status_code, response.text)
                raise RagLLMError(
                    f"chat 调用失败 http={response.status_code}",
                    upstream_status=response.status_code,
                    upstream_error_kind=kind,
                )
            try:
                body = response.json()
                usage = body.get("usage", {})
                prompt_tokens = int(usage.get("prompt_tokens", 0))
                completion_tokens = int(usage.get("completion_tokens", 0))
                content = str(body["choices"][0]["message"]["content"])
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                ledger.failures += 1
                # HTTP 200 已可能产生费用：按预订上界保守入账，不免费放行。
                await settle_once(reserved)
                raise RagLLMError(f"chat 响应无法解析: {type(exc).__name__}") from exc
            actual = prompt_tokens + completion_tokens
            # 真实 usage 先入账，再结算门禁；即使本次触发超限/拒绝，delta 也能如实带出。
            ledger.calls += 1
            ledger.prompt_tokens += prompt_tokens
            ledger.completion_tokens += completion_tokens
            if await settle_once(actual):
                # 记账已如实入账；停止继续外呼，由 RAGGraphAdapter 映射为预算耗尽响应。
                raise RagBudgetExceeded("per-request token budget was exceeded by this LLM call")
            _ = time.perf_counter() - started  # 预留耗时观测，当前只由评测端到端统计
            return content
        except asyncio.CancelledError:
            # 取消也必须退还（或按 0 结算）预占，然后原样抛出取消信号。
            await release_once()
            raise
        except BaseException:
            # 任何未预期异常都不能把预占留在账本里；已结算路径由旗标保证不重复。
            if governor is not None and not settled:
                await release_once()
            raise


def _extract_json_object(content: str) -> dict[str, object]:
    """只做「剥代码块 + 取第一个 JSON 对象」，不猜内容（与 eval/answers.py 同口径）."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :] if "{" in text else text
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise RagLLMError(f"模型未返回 JSON: {content[:160]}")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise RagLLMError(f"模型返回的 JSON 无法解析: {content[:160]}") from exc
    if not isinstance(payload, dict):
        raise RagLLMError("模型返回的 JSON 不是对象")
    return payload


class LLMQueryAnalyzer:
    def __init__(self, chat: DashScopeChat, *, max_tokens: int = 256) -> None:
        self._chat = chat
        self._max_tokens = max_tokens
        self.fallbacks = 0

    async def analyze(self, question: str) -> QueryAnalysis:
        try:
            content = await self._chat.complete(
                system=QUERY_UNDERSTAND_SYSTEM_PROMPT,
                user=f"用户问题：{question}",
                max_tokens=self._max_tokens,
                tag="understand",
            )
        except RagLLMError as exc:
            if exc.upstream_error_kind is not None:
                raise
            self.fallbacks += 1
            return QueryAnalysis(sub_queries=(question,), needs_decomposition=False)
        try:
            payload = _extract_json_object(content)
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


class LLMQueryRewriter:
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
        prompt = build_rewrite_prompt(question, attempted, missing, round_number, evidence)
        try:
            content = await self._chat.complete(
                system=QUERY_REWRITE_SYSTEM_PROMPT,
                user=prompt,
                max_tokens=self._max_tokens,
                tag="rewrite",
            )
            payload = _extract_json_object(content)
            raw_queries = payload.get("queries")
            if not isinstance(raw_queries, list):
                raise RagLLMError("rewrite 输出缺 queries 字段")
            return tuple(" ".join(item.split()) for item in raw_queries if isinstance(item, str) and item.strip())[:2]
        except RagLLMError as exc:
            if exc.upstream_error_kind is not None:
                raise
            self.fallbacks += 1
            return ()


class LLMAnswerer:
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
        prompt = build_answer_prompt(question, chunks)
        last_error: Exception | None = None
        for attempt in range(self._json_retry + 1):
            try:
                content = await self._chat.complete(
                    system=ANSWER_SYSTEM_PROMPT,
                    user=prompt,
                    max_tokens=self._max_tokens,
                    tag=self._tag,
                )
                payload = _extract_json_object(content)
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
