"""DashScopeChat 的无门禁错误路径：失败入账、脱敏报错与响应解析。"""

from __future__ import annotations

import httpx
import pytest

from docqa_ai.agent.errors import DeadlineExceeded
from docqa_ai.agent.rag_llm import DashScopeChat, RagLLMError
from docqa_ai.governance.budget import Deadline


def _chat(handler, *, api_key: str = "sk-test", governor=None) -> DashScopeChat:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return DashScopeChat(client, api_key=api_key, base_url="https://llm.example/v1", model="m", governor=governor)


def test_missing_api_key_is_rejected() -> None:
    with pytest.raises(RagLLMError, match="缺少 LLM API key"):
        _chat(lambda request: httpx.Response(200), api_key="")


async def test_transport_error_records_failure_without_governor() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    chat = _chat(fail)
    with pytest.raises(RagLLMError, match="chat 请求失败"):
        await chat.complete(system="s", user="u", max_tokens=8, tag="t")
    assert chat.usage["t"].failures == 1
    assert chat.usage["t"].calls == 0
    await chat.aclose()


async def test_http_error_records_failure_without_governor() -> None:
    chat = _chat(lambda request: httpx.Response(503, text="busy"))
    with pytest.raises(RagLLMError, match="chat 调用失败 http=503"):
        await chat.complete(system="s", user="u", max_tokens=8, tag="t")
    assert chat.usage["t"].failures == 1
    await chat.aclose()


async def test_malformed_success_body_records_failure_without_governor() -> None:
    chat = _chat(lambda request: httpx.Response(200, json={"choices": []}))
    with pytest.raises(RagLLMError, match="chat 响应无法解析"):
        await chat.complete(system="s", user="u", max_tokens=8, tag="t")
    assert chat.usage["t"].failures == 1
    await chat.aclose()


async def test_success_without_usage_defaults_to_zero() -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "答"}}]})

    chat = _chat(ok)
    assert await chat.complete(system="s", user="u", max_tokens=8, tag="t") == "答"
    assert chat.usage["t"].calls == 1
    assert chat.usage["t"].prompt_tokens == 0
    assert chat.usage["t"].completion_tokens == 0
    assert chat.model == "m"
    await chat.aclose()


async def test_effective_timeout_takes_min_of_config_and_request_deadline() -> None:
    now = [0.0]
    deadline = Deadline(1000, clock=lambda: now[0])
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    chat = DashScopeChat(
        client,
        api_key="sk-test",
        base_url="https://llm.example/v1",
        model="m",
        timeout_s=10.0,
        deadline=deadline,
    )
    assert chat._effective_timeout(None) == pytest.approx(1.0)
    assert chat._effective_timeout(0.25) == pytest.approx(0.25)
    now[0] = 0.75
    assert chat._effective_timeout(None) == pytest.approx(0.25)
    now[0] = 1.0
    with pytest.raises(DeadlineExceeded):
        chat._effective_timeout(None)
    await chat.aclose()


async def test_expired_deadline_refuses_call_before_http_or_governor() -> None:
    now = [0.0]
    deadline = Deadline(100, clock=lambda: now[0])
    now[0] = 1.0

    class Governor:
        calls = 0

        async def authorize(self, reserved: int) -> bool:
            Governor.calls += 1
            return True

        async def settle(self, reserved: int, actual: int) -> bool:  # pragma: no cover
            return False

        async def release(self, reserved: int) -> None:  # pragma: no cover
            return None

    seen: list[httpx.Request] = []
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: seen.append(request) or httpx.Response(200))
    )
    chat = DashScopeChat(
        client,
        api_key="sk-test",
        base_url="https://llm.example/v1",
        model="m",
        governor=Governor(),
        deadline=deadline,
    )
    with pytest.raises(DeadlineExceeded):
        await chat.complete(system="s", user="u", max_tokens=8, tag="t")
    assert Governor.calls == 0
    assert seen == []
    await chat.aclose()
