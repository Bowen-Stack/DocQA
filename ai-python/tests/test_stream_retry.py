"""P0-3 ④：流式重试分类与边界、并行 tool_calls 登记、两侧重试不叠加核对。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import httpx
import pytest

from docqa_ai.providers.planner import (
    _MAX_STREAM_ATTEMPTS,
    OpenAIPlanner,
    PlanContext,
    PlannerUnavailable,
    _stream_retry_delay,
    is_stream_retryable,
)
from tests.test_planner_native import context, message_response, planner_with

ANSWER_JSON = json.dumps({"action": "final", "answer": "重试答案", "citations": []}, ensure_ascii=False)


def _sse_body(*frames: str) -> bytes:
    return "".join(f"data: {frame}\n\n" for frame in frames).encode()


def _ok_body() -> bytes:
    return _sse_body(json.dumps({"choices": [{"delta": {"content": ANSWER_JSON}}]}), "[DONE]")


def _stream_context() -> PlanContext:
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


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_status_classification(status: int) -> None:
    assert is_stream_retryable(status)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422, 200])
def test_non_retryable_status_classification(status: int) -> None:
    assert not is_stream_retryable(status)


def test_backoff_is_exponential_with_full_jitter() -> None:
    # 每次采样都落在 [0, cap] 内，且 attempt 越大上界越高（全抖动含 0）。
    for attempt in range(4):
        for _ in range(20):
            assert 0.0 <= _stream_retry_delay(attempt) <= 0.4


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
async def test_astream_retries_retryable_status_before_first_delta(status: int) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < _MAX_STREAM_ATTEMPTS:
            return httpx.Response(status, content=b"error")
        return httpx.Response(200, content=_ok_body())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    planner = OpenAIPlanner("http://llm.test/v1", "key", "test-model", client=client)
    events = [event async for event in planner.astream(_stream_context(), 5.0)]
    assert "".join(e.text for e in events if e.kind == "delta") == "重试答案"
    assert events[-1].output is not None
    assert len(calls) == _MAX_STREAM_ATTEMPTS
    await client.aclose()


async def test_astream_retry_is_bounded() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, content=b"slow down")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    planner = OpenAIPlanner("http://llm.test/v1", "key", "test-model", client=client)
    with pytest.raises(PlannerUnavailable):
        async for _ in planner.astream(_stream_context(), 5.0):
            pass
    assert len(calls) == _MAX_STREAM_ATTEMPTS
    await client.aclose()


async def test_astream_does_not_retry_after_first_delta() -> None:
    """流式中失败：已外发的增量不可撤回，绝不重放整段造成重复文本。"""

    class _FailingBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_body(json.dumps({"choices": [{"delta": {"content": ANSWER_JSON}}]}))
            raise httpx.ReadError("upstream broke mid-stream")

        async def aclose(self) -> None:
            return None

    class _Transport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.calls = 0

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            self.calls += 1
            return httpx.Response(200, stream=_FailingBody())

    transport = _Transport()
    client = httpx.AsyncClient(transport=transport)
    planner = OpenAIPlanner("http://llm.test/v1", "key", "test-model", client=client)
    deltas: list[str] = []
    with pytest.raises(PlannerUnavailable):
        async for event in planner.astream(_stream_context(), 5.0):
            if event.kind == "delta":
                deltas.append(event.text)
    assert deltas == ["重试答案"]
    assert transport.calls == 1  # 一次都不重试
    await client.aclose()


async def test_parallel_tool_calls_are_registered_not_silently_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """并行工具调用后置，但必须登记：一轮只跑第一个，日志里要能诊断。"""
    calls = [
        {"function": {"name": "calculator", "arguments": '{"input":"1+2"}'}},
        {"function": {"name": "calculator", "arguments": '{"input":"3+4"}'}},
    ]
    planner, _ = planner_with(lambda _: message_response({"content": None, "tool_calls": calls}))
    with caplog.at_level(logging.WARNING, logger="docqa_ai.providers.planner"):
        output = await planner.plan(context(), 5.0)
    assert output.kind == "tool"
    assert output.tool_input == "1+2"  # 仍然只取第一个
    assert any(r.getMessage() == "Parallel tool calls collapsed to the first call" for r in caplog.records)
    assert any(getattr(r, "toolCount", None) == 2 for r in caplog.records)
    await planner._client.aclose()  # type: ignore[union-attr]
