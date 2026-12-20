"""Pinned HTTP transport: every connection is bound to the pre-validated address set.

These tests exercise the backend and error-mapping branches directly with a fake
network backend, so no socket is opened and no name is resolved.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpcore
import httpx
import pytest

from docqa_ai.governance.pinned_http import (
    PinnedAsyncHTTPTransport,
    PinnedNetworkBackend,
    _httpx_error,
    _ResponseStream,
)
from docqa_ai.tools.web.urls import TargetUrl

PUBLIC_A = "93.184.216.34"
PUBLIC_B = "93.184.216.35"


def target(
    host: str = "example.com",
    port: int = 443,
    scheme: str = "https",
    addresses: tuple[str, ...] = (PUBLIC_A,),
) -> TargetUrl:
    return TargetUrl(
        url=f"{scheme}://{host}:{port}/page",
        scheme=scheme,
        host=host,
        port=port,
        addresses=addresses,
    )


class FakeStream(httpcore.AsyncNetworkStream):
    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109 - httpcore interface
        return b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109 - httpcore interface
        return None

    async def aclose(self) -> None:
        return None

    async def start_tls(  # noqa: ASYNC109
        self,
        ssl_context: Any,
        server_hostname: bytes | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore interface
    ) -> httpcore.AsyncNetworkStream:
        return self


class FakeBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, refused: tuple[str, ...] = ()) -> None:
        self.refused = refused
        self.tcp_attempts: list[tuple[str, int]] = []
        self.slept: list[float] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - required by httpcore's backend interface
        local_address: str | None = None,
        socket_options: Any | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.tcp_attempts.append((host, port))
        if host in self.refused:
            raise httpcore.ConnectError(f"{host} refused")
        return FakeStream()

    async def connect_unix_socket(self, path: str, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise AssertionError("unix sockets must never be reached through the pinned backend")

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


# --- PinnedNetworkBackend -----------------------------------------------------------------


def test_backend_requires_at_least_one_validated_address() -> None:
    with pytest.raises(ValueError, match="at least one validated address"):
        PinnedNetworkBackend(target(addresses=()))


async def test_backend_connects_to_the_validated_address_not_the_hostname() -> None:
    backend = FakeBackend()
    pinned = PinnedNetworkBackend(target(addresses=(PUBLIC_A,)), backend)

    stream = await pinned.connect_tcp("example.com", 443, timeout=1.5)

    assert isinstance(stream, FakeStream)
    # The hostname is never handed to the resolver; only the IP literal is.
    assert backend.tcp_attempts == [(PUBLIC_A, 443)]


async def test_backend_deduplicates_validated_addresses() -> None:
    backend = FakeBackend()
    pinned = PinnedNetworkBackend(target(addresses=(PUBLIC_A, PUBLIC_A)), backend)

    await pinned.connect_tcp("example.com", 443)

    assert backend.tcp_attempts == [(PUBLIC_A, 443)]


async def test_backend_accepts_host_with_a_trailing_dot_and_mixed_case() -> None:
    backend = FakeBackend()
    pinned = PinnedNetworkBackend(target(), backend)

    await pinned.connect_tcp("Example.COM.", 443)

    assert backend.tcp_attempts == [(PUBLIC_A, 443)]


@pytest.mark.parametrize(("host", "port"), [("other.example", 443), ("example.com", 8443)])
async def test_backend_rejects_a_request_origin_that_differs_from_the_validated_one(host: str, port: int) -> None:
    backend = FakeBackend()
    pinned = PinnedNetworkBackend(target(), backend)

    with pytest.raises(httpcore.ConnectError, match="does not match the validated endpoint"):
        await pinned.connect_tcp(host, port)

    assert backend.tcp_attempts == []


async def test_backend_falls_back_to_the_next_validated_address() -> None:
    backend = FakeBackend(refused=(PUBLIC_A,))
    pinned = PinnedNetworkBackend(target(addresses=(PUBLIC_A, PUBLIC_B)), backend)

    stream = await pinned.connect_tcp("example.com", 443)

    assert isinstance(stream, FakeStream)
    assert backend.tcp_attempts == [(PUBLIC_A, 443), (PUBLIC_B, 443)]


async def test_backend_connect_timeout_on_one_address_still_tries_the_rest() -> None:
    class TimingOutBackend(FakeBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,  # noqa: ASYNC109 - required by httpcore's backend interface
            local_address: str | None = None,
            socket_options: Any | None = None,
        ) -> httpcore.AsyncNetworkStream:
            self.tcp_attempts.append((host, port))
            if host == PUBLIC_A:
                raise httpcore.ConnectTimeout(f"{host} timed out")
            return FakeStream()

    backend = TimingOutBackend()
    pinned = PinnedNetworkBackend(target(addresses=(PUBLIC_A, PUBLIC_B)), backend)

    stream = await pinned.connect_tcp("example.com", 443)

    assert isinstance(stream, FakeStream)
    assert backend.tcp_attempts == [(PUBLIC_A, 443), (PUBLIC_B, 443)]


async def test_backend_reports_failure_when_no_validated_address_is_reachable() -> None:
    backend = FakeBackend(refused=(PUBLIC_A, PUBLIC_B))
    pinned = PinnedNetworkBackend(target(addresses=(PUBLIC_A, PUBLIC_B)), backend)

    with pytest.raises(httpcore.ConnectError, match="no validated endpoint address is reachable") as exc_info:
        await pinned.connect_tcp("example.com", 443)

    assert backend.tcp_attempts == [(PUBLIC_A, 443), (PUBLIC_B, 443)]
    assert isinstance(exc_info.value.__cause__, httpcore.ConnectError)


async def test_backend_refuses_unix_sockets() -> None:
    pinned = PinnedNetworkBackend(target(), FakeBackend())

    with pytest.raises(httpcore.ConnectError, match="Unix sockets are not valid"):
        await pinned.connect_unix_socket("/tmp/sock")


async def test_backend_sleep_is_delegated_to_the_underlying_backend() -> None:
    backend = FakeBackend()
    pinned = PinnedNetworkBackend(target(), backend)

    await pinned.sleep(0.25)

    assert backend.slept == [0.25]


# --- error mapping and response stream -----------------------------------------------------


@pytest.mark.parametrize(
    ("core_error", "httpx_error"),
    [
        (httpcore.ConnectTimeout("t"), httpx.ConnectTimeout),
        (httpcore.ReadTimeout("t"), httpx.ReadTimeout),
        (httpcore.ConnectError("c"), httpx.ConnectError),
        (httpcore.ReadError("r"), httpx.ReadError),
        (httpcore.WriteError("w"), httpx.WriteError),
        (httpcore.PoolTimeout("p"), httpx.TimeoutException),
        (httpcore.ProxyError("proxy"), httpx.NetworkError),
    ],
)
def test_core_errors_are_mapped_to_the_matching_httpx_error(
    core_error: httpcore.HTTPError, httpx_error: type[httpx.HTTPError]
) -> None:
    mapped = _httpx_error(core_error)

    assert isinstance(mapped, httpx_error)
    assert str(mapped) == str(core_error)


class _ChunkStream:
    def __init__(self, chunks: list[bytes], fail_with: Exception | None = None, closable: bool = True) -> None:
        self._chunks = chunks
        self._fail_with = fail_with
        self._closable = closable
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
        if self._fail_with is not None:
            raise self._fail_with

    async def aclose(self) -> None:
        self.closed = True


async def test_response_stream_yields_every_chunk_and_closes_the_underlying_stream() -> None:
    raw = _ChunkStream([b"ab", b"cd"])
    stream = _ResponseStream(raw)

    assert [chunk async for chunk in stream] == [b"ab", b"cd"]
    await stream.aclose()

    assert raw.closed is True


async def test_response_stream_wraps_core_read_errors_as_httpx_errors() -> None:
    stream = _ResponseStream(_ChunkStream([b"ok"], fail_with=httpcore.ReadError("reset")))

    received: list[bytes] = []
    with pytest.raises(httpx.ReadError, match="reset") as exc_info:
        async for chunk in stream:
            received.append(chunk)

    # Chunks read before the failure are delivered; the failure itself is translated.
    assert received == [b"ok"]
    assert isinstance(exc_info.value.__cause__, httpcore.ReadError)


async def test_response_stream_tolerates_streams_without_aclose() -> None:
    class BareStream:
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"x"

    stream = _ResponseStream(BareStream())

    assert [chunk async for chunk in stream] == [b"x"]
    # Must not raise when the underlying stream has no ``aclose``.
    await stream.aclose()


# --- PinnedAsyncHTTPTransport --------------------------------------------------------------


async def test_transport_accepts_a_request_for_the_validated_origin() -> None:
    transport = PinnedAsyncHTTPTransport(target())

    # No explicit port in the URL: the default for the scheme is assumed.
    transport._check_origin(httpx.URL("https://example.com/page?q=1"))
    transport._check_origin(httpx.URL("https://EXAMPLE.com.:443/page"))


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/page",
        "https://other.example/page",
        "https://example.com:8443/page",
    ],
)
async def test_transport_rejects_requests_outside_the_validated_origin(url: str) -> None:
    transport = PinnedAsyncHTTPTransport(target())

    with pytest.raises(httpx.ConnectError, match="does not match the validated endpoint"):
        transport._check_origin(httpx.URL(url))


async def test_transport_assumes_port_80_for_plain_http_targets() -> None:
    transport = PinnedAsyncHTTPTransport(target(scheme="http", port=80))

    transport._check_origin(httpx.URL("http://example.com/page"))

    with pytest.raises(httpx.ConnectError, match="request port does not match"):
        transport._check_origin(httpx.URL("http://example.com:8080/page"))


async def test_transport_origin_check_runs_before_any_connection_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FakeBackend()
    transport = PinnedAsyncHTTPTransport(target(), backend)
    monkeypatch.setattr(transport._pool, "handle_async_request", _unexpected_pool_call)

    with pytest.raises(httpx.ConnectError):
        await transport.handle_async_request(httpx.Request("GET", "https://evil.example/"))

    assert backend.tcp_attempts == []


async def _unexpected_pool_call(core_request: httpcore.Request) -> httpcore.Response:
    raise AssertionError("the pool must not be reached for an origin mismatch")


class _FakeCoreResponse:
    status = 200
    headers = [(b"content-type", b"text/plain"), (b"content-length", b"5")]
    extensions: dict[str, Any] = {}

    def __init__(self) -> None:
        self.stream = _ChunkStream([b"hello"])


async def test_transport_converts_the_request_and_response_between_httpx_and_httpcore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = PinnedAsyncHTTPTransport(target())
    seen: list[httpcore.Request] = []

    async def fake_pool_call(core_request: httpcore.Request) -> httpcore.Response:
        seen.append(core_request)
        return _FakeCoreResponse()  # type: ignore[return-value]

    monkeypatch.setattr(transport._pool, "handle_async_request", fake_pool_call)
    request = httpx.Request("POST", "https://example.com/page?q=1", content=b"body")

    response = await transport.handle_async_request(request)

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert await response.aread() == b"hello"
    assert len(seen) == 1
    # The request origin stays the validated hostname; only the TCP peer is pinned.
    assert seen[0].url.scheme == b"https"
    assert seen[0].url.host == b"example.com"
    assert seen[0].url.target == b"/page?q=1"
    assert seen[0].method == b"POST"


async def test_transport_maps_pool_errors_to_httpx_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = PinnedAsyncHTTPTransport(target())

    async def failing_pool_call(core_request: httpcore.Request) -> httpcore.Response:
        raise httpcore.ConnectTimeout("connect timed out")

    monkeypatch.setattr(transport._pool, "handle_async_request", failing_pool_call)

    with pytest.raises(httpx.ConnectTimeout, match="connect timed out"):
        await transport.handle_async_request(httpx.Request("GET", "https://example.com/page"))


async def test_transport_closes_the_underlying_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = PinnedAsyncHTTPTransport(target())
    closed: list[bool] = []

    async def fake_aclose() -> None:
        closed.append(True)

    monkeypatch.setattr(transport._pool, "aclose", fake_aclose)

    await transport.aclose()

    assert closed == [True]
