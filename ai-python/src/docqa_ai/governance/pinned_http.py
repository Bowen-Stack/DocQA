"""HTTP transport that binds every connection to pre-validated IP addresses.

The request origin deliberately remains the validated hostname.  Only the TCP
backend substitutes an approved address, preserving the HTTP Host header and
TLS SNI/certificate hostname while preventing a second, attacker-controlled
DNS answer from selecting the actual peer.
"""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator, Iterable
from typing import Any

import httpcore
import httpx

from docqa_ai.tools.web.urls import TargetUrl


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Resolve no names: connect only to the immutable preflight address set."""

    def __init__(self, target: TargetUrl, backend: httpcore.AsyncNetworkBackend | None = None) -> None:
        addresses = tuple(dict.fromkeys(target.addresses))
        if not addresses:
            raise ValueError("pinned HTTP transport requires at least one validated address")
        self._host = target.host
        self._port = target.port
        self._addresses = addresses
        self._backend = backend or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - required by httpcore's backend interface
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if host.rstrip(".").lower() != self._host or port != self._port:
            raise httpcore.ConnectError("request origin does not match the validated model endpoint")
        last_error: httpcore.HTTPError | None = None
        for address in self._addresses:
            try:
                # ``address`` is always an IP literal returned by validate_url;
                # the underlying backend therefore has no hostname to resolve.
                return await self._backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        raise httpcore.ConnectError("no validated model endpoint address is reachable") from last_error

    async def connect_unix_socket(self, path: str, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix sockets are not valid model endpoint targets")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: Any) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                yield chunk
        except httpcore.HTTPError as exc:
            raise _httpx_error(exc) from exc

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            await self._stream.aclose()


def _httpx_error(exc: httpcore.HTTPError) -> httpx.HTTPError:
    if isinstance(exc, httpcore.TimeoutException):
        return httpx.TimeoutException(str(exc))
    if isinstance(exc, httpcore.ConnectError):
        return httpx.ConnectError(str(exc))
    if isinstance(exc, httpcore.ReadError):
        return httpx.ReadError(str(exc))
    if isinstance(exc, httpcore.WriteError):
        return httpx.WriteError(str(exc))
    return httpx.NetworkError(str(exc))


class PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """Minimal async transport backed by an origin-restricted httpcore pool."""

    def __init__(self, target: TargetUrl, backend: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._target = target
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            max_connections=20,
            max_keepalive_connections=10,
            network_backend=PinnedNetworkBackend(target, backend),
        )

    def _check_origin(self, url: httpx.URL) -> None:
        port = url.port or (443 if url.scheme == "https" else 80)
        if url.scheme != self._target.scheme or (url.host or "").rstrip(".").lower() != self._target.host:
            raise httpx.ConnectError("request origin does not match the validated model endpoint")
        if port != self._target.port:
            raise httpx.ConnectError("request port does not match the validated model endpoint")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._check_origin(request.url)
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            core_response = await self._pool.handle_async_request(core_request)
        except httpcore.HTTPError as exc:
            raise _httpx_error(exc) from exc
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_ResponseStream(core_response.stream),
            extensions=core_response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()
