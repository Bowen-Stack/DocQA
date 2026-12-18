"""内部鉴权 HMAC 签名请求与一次性 nonce 存储。

版本 1（缺头兼容）使用六行 canonical：method / path / 原始 query / 时间戳 /
nonce / body 的 SHA-256 摘要。版本 1.1 在这六行前增加 ASCII ``1.1\n``，把
算法版本本身纳入签名，避免跨版本重解释；未知版本是明确的协议错误。

nonce 去重经 NonceStore 抽象：运行时有 Redis 时默认 RedisNonceStore（SET NX）。
Redis 故障时在兼容窗口内降级到进程内实现并记录 WARN；这只保护当前进程，部署方
仍需尽快恢复 Redis，不能把降级当成多副本防重放的等价替代。
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import logging
import threading
import time
from typing import Protocol

TIMESTAMP_HEADER = "x-internal-timestamp"
SIGNATURE_HEADER = "x-internal-signature"
NONCE_HEADER = "x-internal-nonce"
HMAC_VERSION_HEADER = "x-docqa-hmac-version"
HMAC_VERSION_LEGACY = "1"
HMAC_VERSION_CURRENT = "1.1"
MAX_SKEW_SECONDS = 60
LOGGER = logging.getLogger(__name__)


class HmacVersionError(ValueError):
    """网关与数据面的 HMAC 版本无法协商。"""


class NonceStoreUnavailable(RuntimeError):
    """nonce 存储不可用且配置了 fail-closed（拒绝而不是退化到进程内去重）。"""


class NonceStore(Protocol):
    """原子占位：返回 True 表示首次见到该 nonce，False 表示已存在（重复/重放）。"""

    def claim(self, nonce: str, ttl_s: float) -> bool: ...


class AsyncNonceStore(Protocol):
    """异步 nonce 占位，供 FastAPI 中间件使用。"""

    async def claim_async(self, nonce: str, ttl_s: float) -> bool: ...


class InProcessNonceStore:
    """进程内实现（单实例/降级窗口）；过期条目惰性清理。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}

    def claim(self, nonce: str, ttl_s: float) -> bool:
        cutoff = time.time() - ttl_s
        with self._lock:
            for k, t in list(self._seen.items()):
                if t < cutoff:
                    del self._seen[k]
            if nonce in self._seen:
                return False
            self._seen[nonce] = time.time()
            return True

    async def claim_async(self, nonce: str, ttl_s: float) -> bool:
        return self.claim(nonce, ttl_s)


class RedisNonceStore:
    """多副本实现：SET key 1 NX EX ttl；故障时告警并降级进程内去重。

    同步 ``claim`` 保留给原有同步调用方，异步 Redis 客户端必须走 ``claim_async``。
    两种入口共用同一个 fallback，因此一次故障后重放检查仍有进程内连续性。
    """

    def __init__(
        self,
        client: object,
        *,
        key_prefix: str = "docqa:internal:nonce:",
        fail_closed: bool = False,
    ) -> None:
        self._client = client
        self._prefix = key_prefix
        self._fail_closed = fail_closed
        self._fallback = InProcessNonceStore()

    def _degrade(self, nonce: str, ttl_s: float, error: Exception) -> bool:
        if self._fail_closed:
            # 多副本部署：Redis 不可用时拒绝签名请求，避免退化到单实例去重后重放窗口打开。
            LOGGER.error(
                "Redis nonce store unavailable and fail-closed is enabled: %s",
                type(error).__name__,
            )
            raise NonceStoreUnavailable("internal nonce store unavailable")
        LOGGER.warning(
            "Redis nonce store unavailable; using in-process nonce store: %s",
            type(error).__name__,
        )
        return self._fallback.claim(nonce, ttl_s)

    def claim(self, nonce: str, ttl_s: float) -> bool:
        try:
            result = self._client.set(f"{self._prefix}{nonce}", 1, nx=True, ex=max(1, int(ttl_s)))  # type: ignore[attr-defined]
            if inspect.isawaitable(result):
                # 关闭未 await 的协程，避免调用方把协程对象 bool() 成 True 而放过重放。
                close = getattr(result, "close", None)
                if close is not None:
                    close()
                raise TypeError("async Redis client requires claim_async")
            return bool(result)
        except Exception as exc:  # noqa: BLE001 - Redis 客户端异常类型不统一
            return self._degrade(nonce, ttl_s, exc)

    async def claim_async(self, nonce: str, ttl_s: float) -> bool:
        try:
            result = self._client.set(f"{self._prefix}{nonce}", 1, nx=True, ex=max(1, int(ttl_s)))  # type: ignore[attr-defined]
            if not inspect.isawaitable(result):
                raise TypeError("claim_async requires an async Redis client")
            return bool(await result)
        except Exception as exc:  # noqa: BLE001 - 按需求降级，异常细节不进响应
            return self._degrade(nonce, ttl_s, exc)


_default_nonce_store: InProcessNonceStore = InProcessNonceStore()


def _version(version: str | None) -> str:
    # 只有真正缺头才走旧版；空字符串或其他值都必须明确拒绝。
    normalized = HMAC_VERSION_LEGACY if version is None else version
    if normalized not in (HMAC_VERSION_LEGACY, HMAC_VERSION_CURRENT):
        raise HmacVersionError(f"unsupported HMAC version {normalized!r}; expected 1 or 1.1")
    return normalized


def canonical(
    method: str,
    path: str,
    query: str,
    timestamp: str,
    nonce: str,
    body: bytes,
    *,
    version: str | None = HMAC_VERSION_LEGACY,
) -> bytes:
    """签名输入：1.1 在旧六行 canonical 前增加版本行，旧版逐字节不变。"""
    body_hash = hashlib.sha256(body).hexdigest().encode("ascii")
    legacy = b"\n".join(
        (
            method.upper().encode("utf-8"),
            path.encode("utf-8"),
            query.encode("utf-8"),
            timestamp.encode("ascii"),
            nonce.encode("ascii"),
            body_hash,
        )
    )
    return legacy if _version(version) == HMAC_VERSION_LEGACY else b"1.1\n" + legacy


def sign(
    secret: str,
    method: str,
    path: str,
    body: bytes = b"",
    *,
    query: str = "",
    timestamp: int | None = None,
    nonce: str | None = None,
    version: str = HMAC_VERSION_LEGACY,
) -> dict[str, str]:
    """生成签名头；默认旧版供存量调用方使用，新网关显式传 ``version='1.1'``。"""
    import uuid

    selected = _version(version)
    issued_at = str(int(time.time()) if timestamp is None else timestamp)
    n = nonce or uuid.uuid4().hex
    digest = hmac.new(
        secret.encode("utf-8"),
        canonical(method, path, query, issued_at, n, body, version=selected),
        hashlib.sha256,
    ).hexdigest()
    headers = {TIMESTAMP_HEADER: issued_at, SIGNATURE_HEADER: digest, NONCE_HEADER: n}
    if selected == HMAC_VERSION_CURRENT:
        headers[HMAC_VERSION_HEADER] = selected
    return headers


def _signature_is_valid(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: str,
    signature: str,
    nonce: str,
    query: str,
    now: float | None,
    version: str | None,
) -> bool:
    selected = _version(version)
    try:
        issued_at = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - issued_at) > MAX_SKEW_SECONDS:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        canonical(method, path, query, timestamp, nonce, body, version=selected),
        hashlib.sha256,
    ).hexdigest()
    return bool(nonce and signature and hmac.compare_digest(signature, expected))


def verify(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: str,
    signature: str,
    nonce: str = "",
    *,
    query: str = "",
    now: float | None = None,
    nonce_store: NonceStore | None = None,
    version: str | None = None,
) -> bool:
    """同步兼容入口：校验时间戳、版本化签名与 nonce 一次性。"""
    if not _signature_is_valid(secret, method, path, body, timestamp, signature, nonce, query, now, version):
        return False
    store = nonce_store or _default_nonce_store
    return store.claim(nonce, MAX_SKEW_SECONDS)


async def verify_async(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: str,
    signature: str,
    nonce: str = "",
    *,
    query: str = "",
    now: float | None = None,
    nonce_store: AsyncNonceStore | None = None,
    version: str | None = None,
) -> bool:
    """异步入口：真实 Redis 的协程必须 await，不能经 bool() 变成恒成功。"""
    if not _signature_is_valid(secret, method, path, body, timestamp, signature, nonce, query, now, version):
        return False
    store = nonce_store or _default_nonce_store
    return await store.claim_async(nonce, MAX_SKEW_SECONDS)
