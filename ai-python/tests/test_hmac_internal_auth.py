"""方案 4.2 步 3：HMAC 内部鉴权 + /metrics 独立内网端口的回归用例。"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from docqa_ai.api.internal_auth import (
    HMAC_VERSION_HEADER,
    MAX_SKEW_SECONDS,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    HmacVersionError,
    InProcessNonceStore,
    RedisNonceStore,
    sign,
    verify,
    verify_async,
)
from docqa_ai.api.main import build_metrics_app, create_app
from docqa_ai.business_metrics import BusinessMetrics
from docqa_ai.config import Settings
from tests.conftest import make_settings, request_payload

SECRET = "unit-test-hmac-secret"
TOKEN = "unit-test-internal-token"


def _hmac_app() -> object:
    return create_app(
        make_settings(internal_token=SecretStr(TOKEN), internal_hmac_secret=SecretStr(SECRET)),
        agent_service=object(),  # type: ignore[arg-type]
    )


def _client(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")  # type: ignore[arg-type]


# ── 签名规范串：时间戳 + method + path + body ────────────────────────────────


def test_sign_verify_roundtrip() -> None:
    headers = sign(SECRET, "POST", "/agent/ask", b'{"question":"x"}')
    assert verify(
        SECRET,
        "POST",
        "/agent/ask",
        b'{"question":"x"}',
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers.get(NONCE_HEADER, ""),
    )


def test_hmac_v11_roundtrip_and_legacy_compatibility() -> None:
    body = b'{"question":"versioned"}'
    current = sign(SECRET, "POST", "/agent/ask", body, version="1.1")
    assert current[HMAC_VERSION_HEADER] == "1.1"
    assert verify(
        SECRET,
        "POST",
        "/agent/ask",
        body,
        current[TIMESTAMP_HEADER],
        current[SIGNATURE_HEADER],
        current[NONCE_HEADER],
        version=current[HMAC_VERSION_HEADER],
    )
    # 兼容窗口：缺头与显式 1 都使用旧六行 canonical。
    legacy = sign(SECRET, "POST", "/agent/ask", body, version="1")
    assert HMAC_VERSION_HEADER not in legacy
    for version in (None, "1"):
        assert verify(
            SECRET,
            "POST",
            "/agent/ask",
            body,
            legacy[TIMESTAMP_HEADER],
            legacy[SIGNATURE_HEADER],
            legacy[NONCE_HEADER],
            version=version,
            nonce_store=InProcessNonceStore(),
        )
    # 同一份旧签名不能用 1.1 重解释，防止降级/跨版本重放。
    assert not verify(
        SECRET,
        "POST",
        "/agent/ask",
        body,
        legacy[TIMESTAMP_HEADER],
        legacy[SIGNATURE_HEADER],
        legacy[NONCE_HEADER],
        version="1.1",
        nonce_store=InProcessNonceStore(),
    )


def test_verify_rejects_unknown_hmac_version_with_explicit_error() -> None:
    headers = sign(SECRET, "GET", "/openapi.json")
    with pytest.raises(HmacVersionError, match="unsupported HMAC version"):
        verify(
            SECRET,
            "GET",
            "/openapi.json",
            b"",
            headers[TIMESTAMP_HEADER],
            headers[SIGNATURE_HEADER],
            headers[NONCE_HEADER],
            version="2.0",
        )


async def test_hmac_v11_guard_and_unknown_version_protocol_error() -> None:
    current = sign(SECRET, "GET", "/openapi.json", version="1.1")
    async with _client(_hmac_app()) as client:
        assert (await client.get("/openapi.json", headers=current)).status_code == 200
        legacy = sign(SECRET, "GET", "/openapi.json", version="1")
        assert (await client.get("/openapi.json", headers=legacy)).status_code == 200
        unknown = sign(SECRET, "GET", "/openapi.json", version="1.1")
        unknown[HMAC_VERSION_HEADER] = "2.0"
        response = await client.get("/openapi.json", headers=unknown)
    assert response.status_code == 400
    assert response.json()["code"] == "AGT-AUTH-003"
    assert "version" in response.json()["detail"].lower()


async def test_redis_nonce_store_is_default_and_falls_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class AvailableRedis:
        def __init__(self) -> None:
            self.values: set[str] = set()

        async def set(self, key: str, value: int, *, nx: bool, ex: int) -> bool:
            assert nx is True and ex > 0 and value == 1
            if key in self.values:
                return False
            self.values.add(key)
            return True

    redis = AvailableRedis()
    store = RedisNonceStore(redis)
    assert await store.claim_async("nonce-redis", 60) is True
    assert await store.claim_async("nonce-redis", 60) is False

    class BrokenRedis:
        async def set(self, *args: object, **kwargs: object) -> bool:
            raise OSError("redis down")

    fallback = RedisNonceStore(BrokenRedis())
    with caplog.at_level("WARNING", logger="docqa_ai.api.internal_auth"):
        assert await fallback.claim_async("nonce-local", 60) is True
        assert await fallback.claim_async("nonce-local", 60) is False
    assert any("in-process" in record.getMessage() for record in caplog.records)

    # 同一组签名走异步中间件校验路径时也必须使用 Redis，而非把协程直接 bool() 恒判 True。
    headers = sign(SECRET, "GET", "/openapi.json")
    args = (
        SECRET,
        "GET",
        "/openapi.json",
        b"",
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers[NONCE_HEADER],
    )
    redis_store = RedisNonceStore(AvailableRedis())
    assert await verify_async(*args, nonce_store=redis_store) is True
    assert await verify_async(*args, nonce_store=redis_store) is False


async def test_redis_nonce_store_fail_closed_refuses_instead_of_degrading() -> None:
    """fail_closed=True 时 Redis 故障必须抛 NonceStoreUnavailable，不得退化。"""
    from docqa_ai.api.internal_auth import NonceStoreUnavailable

    class BrokenRedis:
        async def set(self, *args: object, **kwargs: object) -> bool:
            raise OSError("redis down")

    store = RedisNonceStore(BrokenRedis(), fail_closed=True)
    with pytest.raises(NonceStoreUnavailable):
        await store.claim_async("nonce-fail-closed", 60)


def test_verify_rejects_stale_timestamp() -> None:
    stale = sign(SECRET, "GET", "/openapi.json", timestamp=int(time.time()) - MAX_SKEW_SECONDS - 10)
    assert not verify(
        SECRET,
        "GET",
        "/openapi.json",
        b"",
        stale[TIMESTAMP_HEADER],
        stale[SIGNATURE_HEADER],
        stale.get(NONCE_HEADER, ""),
    )


def test_verify_rejects_tampered_body() -> None:
    headers = sign(SECRET, "POST", "/agent/ask", b'{"amount":1}')
    assert not verify(
        SECRET,
        "POST",
        "/agent/ask",
        b'{"amount":2}',
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers.get(NONCE_HEADER, ""),
    )


def test_signature_covers_method_and_path() -> None:
    headers = sign(SECRET, "GET", "/docs")
    assert not verify(
        SECRET,
        "GET",
        "/openapi.json",
        b"",
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers.get(NONCE_HEADER, ""),
    )


def test_signature_covers_raw_query_string() -> None:
    headers = sign(SECRET, "GET", "/internal/memories", query="tenantId=t1&userId=u1")
    # 篡改 query 必须失败；签名正确但 query 不同不能放行。
    assert not verify(
        SECRET,
        "GET",
        "/internal/memories",
        b"",
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers[NONCE_HEADER],
        query="tenantId=t1&userId=u2",
    )
    # 参数顺序也是原始 query 的一部分：重排不等于原签名。
    assert not verify(
        SECRET,
        "GET",
        "/internal/memories",
        b"",
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers[NONCE_HEADER],
        query="userId=u1&tenantId=t1",
    )
    assert verify(
        SECRET,
        "GET",
        "/internal/memories",
        b"",
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers[NONCE_HEADER],
        query="tenantId=t1&userId=u1",
    )


def test_verify_rejects_replayed_nonce() -> None:
    """nonce 一次性——同一签名请求第二次校验必须拒绝（防重放）。"""
    headers = sign(SECRET, "POST", "/agent/ask", b'{"q":1}')
    args = (
        SECRET,
        "POST",
        "/agent/ask",
        b'{"q":1}',
        headers[TIMESTAMP_HEADER],
        headers[SIGNATURE_HEADER],
        headers[NONCE_HEADER],
    )
    assert verify(*args) is True
    assert verify(*args) is False


# ── 中间件：HMAC 模式覆盖全部路径，白名单只留 /health* ──────────────────────


async def test_hmac_guard_accepts_signed_request() -> None:
    headers = sign(SECRET, "GET", "/openapi.json")
    async with _client(_hmac_app()) as client:
        assert (await client.get("/openapi.json", headers=headers)).status_code == 200


async def test_hmac_guard_rejects_unsigned_request_even_with_static_token() -> None:
    # 静态 X-Internal-Token 在 HMAC 模式下不再是通行凭据。
    async with _client(_hmac_app()) as client:
        response = await client.get("/openapi.json", headers={"x-internal-token": TOKEN})
    assert response.status_code == 401
    assert response.json()["code"] == "AGT-AUTH-002"


async def test_hmac_guard_rejects_bad_signature() -> None:
    headers = sign(SECRET, "GET", "/openapi.json")
    headers[SIGNATURE_HEADER] = "0" * 64
    async with _client(_hmac_app()) as client:
        assert (await client.get("/openapi.json", headers=headers)).status_code == 401


async def test_hmac_guard_rejects_tampered_query() -> None:
    headers = sign(SECRET, "GET", "/openapi.json", query="a=1")
    async with _client(_hmac_app()) as client:
        tampered = await client.get("/openapi.json?a=2", headers=headers)
        assert tampered.status_code == 401
    fresh = sign(SECRET, "GET", "/openapi.json", query="a=1")
    async with _client(_hmac_app()) as client:
        assert (await client.get("/openapi.json?a=1", headers=fresh)).status_code == 200


async def test_hmac_guard_exempts_health_probes() -> None:
    async with _client(_hmac_app()) as client:
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 200


async def test_hmac_guard_covers_docs_redoc_and_openapi() -> None:
    async with _client(_hmac_app()) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 401


async def test_signed_post_body_is_replayed_to_the_endpoint() -> None:
    # 中间件读过 body 做签名；下游必须仍能拿到它（BaseHTTPMiddleware 重放），
    # 否则会变成 400 invalid JSON。这里只断言「不是签名 / 解析拒绝」。
    body = json.dumps(request_payload()).encode("utf-8")
    headers = sign(SECRET, "POST", "/agent/ask", body)
    headers["content-type"] = "application/json"
    async with _client(_hmac_app()) as client:
        response = await client.post("/agent/ask", content=body, headers=headers)
    assert response.status_code not in (401, 400, 413)


async def test_signed_oversized_body_is_rejected_without_full_read() -> None:
    """中间件流式限长，超 256KB 的已签名请求也必须返回 413。"""
    body = b"x" * (256 * 1024 + 1024)
    headers = sign(SECRET, "POST", "/agent/ask", body)
    async with _client(_hmac_app()) as client:
        response = await client.post("/agent/ask", content=body, headers=headers)
    assert response.status_code == 413
    assert response.json()["code"] == "AGT-AUTH-002"


async def test_static_token_compat_remains_when_hmac_is_not_configured() -> None:
    # 兼容期回归：未配 HMAC secret 时，上一轮的静态 token 白名单行为逐字节不变。
    app = create_app(make_settings(internal_token=SecretStr(TOKEN)), agent_service=object())  # type: ignore[arg-type]
    async with _client(app) as client:
        assert (await client.get("/openapi.json")).status_code == 401
        assert (await client.get("/openapi.json", headers={"x-internal-token": TOKEN})).status_code == 200


# ── /metrics 独立端口 ────────────────────────────────────────────────────────


def test_main_app_has_no_metrics_route() -> None:
    app = create_app(make_settings(metrics_exposed=True), agent_service=object())  # type: ignore[arg-type]
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/metrics" not in paths


def test_metrics_app_exposes_only_the_prometheus_endpoint() -> None:
    app = build_metrics_app(BusinessMetrics())
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/metrics" in paths
    assert "/docs" not in paths


def test_metrics_defaults_are_loopback_distinct_and_disabled() -> None:
    settings = Settings(_env_file=None)
    assert settings.metrics_exposed is False  # 生产默认不暴露，语义不变
    assert settings.metrics_host == "127.0.0.1"
    assert settings.metrics_port != settings.api_port


def test_cross_validate_java_vector() -> None:
    """与 Java HmacSignerTest 同向量交叉验证。

    任一侧改动规范串或哈希算法，本测试与
    backend-java/.../security/HmacSignerTest.java 会同时失败。
    """
    headers = sign(
        secret="cross-validate-secret",
        method="POST",
        path="/agent/ask",
        body=b'{"question":"hi"}',
        timestamp=1_700_000_000,
        nonce="nonce-fixed-001",
    )
    assert headers[TIMESTAMP_HEADER] == "1700000000"
    assert headers[NONCE_HEADER] == "nonce-fixed-001"
    assert headers[SIGNATURE_HEADER] == ("a94840057c73547b05e41e5a920e52526f9c13767e19320e3cad3395aa4bea7f")


def test_cross_validate_java_query_vector() -> None:
    """带 query 的交叉向量：与 Java HmacSignerTest 的 query 向量一致。"""
    headers = sign(
        secret="cross-validate-secret",
        method="GET",
        path="/internal/memories",
        body=b"",
        query="tenantId=00000000-0000-0000-0000-000000000001&userId=00000000-0000-0000-0000-000000000002",
        timestamp=1_700_000_000,
        nonce="nonce-fixed-002",
    )
    assert headers[SIGNATURE_HEADER] == "36e17733b8f05c331340c1650836195b18c5ad4f48312d60d3b1bd73bf9ef77d"


def test_cross_validate_java_v11_vector() -> None:
    """1.1 = ASCII `1.1\\n` + 旧六行 canonical；与 Java 新重载共用固定向量。"""
    headers = sign(
        secret="cross-validate-secret",
        method="POST",
        path="/agent/ask",
        body=b'{"question":"hi"}',
        timestamp=1_700_000_000,
        nonce="nonce-fixed-001",
        version="1.1",
    )
    assert headers[HMAC_VERSION_HEADER] == "1.1"
    assert headers[SIGNATURE_HEADER] == "26ba52ab807840eeef7005f124da9e236481e99a514779cdc2b95ac410a87c8d"
