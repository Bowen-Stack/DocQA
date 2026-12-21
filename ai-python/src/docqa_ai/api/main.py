from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote, urlsplit

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.trace import Tracer
from pydantic import ValidationError

from docqa_ai.agent.checkpoint import build_checkpointer, setup_checkpointer
from docqa_ai.agent.service import AgentAskService, AskStreamEvent
from docqa_ai.api.internal_auth import (
    HMAC_VERSION_HEADER,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    HmacVersionError,
    InProcessNonceStore,
    NonceStoreUnavailable,
    RedisNonceStore,
)
from docqa_ai.api.internal_auth import verify_async as verify_internal_signature

# 组合根工厂已拆至 api/wiring.py；此处显式重导出保持 docqa_ai.api.main 既有导入路径可用
# （测试与运维脚本曾从这里 import build_reranker / build_experiment_ledger / build_default_service）。
from docqa_ai.api.wiring import (
    build_default_service,
)
from docqa_ai.api.wiring import (
    build_embedder as build_embedder,
)
from docqa_ai.api.wiring import (
    build_experiment_ledger as build_experiment_ledger,
)
from docqa_ai.api.wiring import (
    build_mcp_provider as build_mcp_provider,
)
from docqa_ai.api.wiring import (
    build_mcp_servers as build_mcp_servers,
)
from docqa_ai.api.wiring import (
    build_repositories as build_repositories,
)
from docqa_ai.api.wiring import (
    build_reranker as build_reranker,
)
from docqa_ai.business_metrics import BusinessMetrics
from docqa_ai.config import Settings
from docqa_ai.governance.budget import Deadline
from docqa_ai.governance.memory import MemoryStore, build_memory_store, setup_memory_store
from docqa_ai.logging_setup import configure_logging, log_event
from docqa_ai.maintenance.reindex import ReindexError, ReindexValidationError
from docqa_ai.metrics import build_metrics
from docqa_ai.pii.masker import mask_text
from docqa_ai.protocol.errors import (
    AGT_UPSTREAM_004,
    AgentError,
    deadline_exceeded,
    internal_error,
    protocol_violation,
    upstream_unavailable,
)
from docqa_ai.protocol.models import (
    PROTOCOL_VERSION,
    STREAM_PROTOCOL_VERSION,
    AgentAskRequest,
    AgentAskResponse,
    FieldError,
)
from docqa_ai.rag.pg_connection import build_pg_provider
from docqa_ai.rag.repository import verify_embedding_space
from docqa_ai.tracing import TraceContextMiddleware, annotate_expected_trace, build_tracing

LOGGER = logging.getLogger(__name__)

_MAX_BODY_BYTES = 256 * 1024
_MAX_ERRORS = 20
_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
_INTERNAL_TOKEN_HEADER = "x-internal-token"
_PRODUCTION_ENV_NAMES = ("DOCQA_ENV", "APP_ENV", "SPRING_PROFILES_ACTIVE", "DOCQA_AI_ENVIRONMENT")
_NON_PRODUCTION_VALUES = frozenset({"dev", "local", "test", "development", "testing", "ci"})
# 示例配置（ops/env/local.env.example）里的占位值全部以 CHANGE_ME 开头。
# 只按“空值 + 该占位前缀”判定，不做强度评分，避免误伤真实高熵密钥。
_PLACEHOLDER_PREFIX = "CHANGE_ME"
# 中间件白名单只留 /health*：探针族必须无需凭据可达；其余路径（含 /docs /openapi.json
# /redoc 与已迁走的 /metrics）一律校验，新增路由默认落在受保护一侧。
_PUBLIC_PATHS = frozenset({"/health", "/health/live", "/health/ready"})


def _is_public_path(path: str) -> bool:
    return path in _PUBLIC_PATHS or path.startswith("/health/")


def _runs_in_production() -> bool:
    """默认最严：只有显式声明 dev/local/test 才放宽，未设置任何信号一律按生产处理。

    反转前是「含 prod 才算生产」，而全仓没有任何地方设置这四个环境变量，
    导致按仓库自带配置启动时 8000 端口对所有网卡零鉴权。
    """
    for name in _PRODUCTION_ENV_NAMES:
        raw = os.getenv(name, "")
        if raw and any(part.strip().lower() in _NON_PRODUCTION_VALUES for part in raw.split(",")):
            return False
    return True


def _binds_non_loopback(host: str) -> bool:
    """监听地址是否对非本机开放；通配、主机名与非回环 IP 都按开放处理。"""
    normalized = host.strip().lower()
    if normalized in {"", "0.0.0.0", "::", "[::]"}:
        return True
    if normalized == "localhost":
        return False
    try:
        return not ipaddress.ip_address(normalized.strip("[]")).is_loopback
    except ValueError:
        # 无法证明是回环的主机名一律按非回环处理，避免 dev 守卫被拼写变体绕过。
        return True


def _secret_problem(name: str, value: str, *, required: bool = True) -> str | None:
    """生产密钥判据：空值（必填项）或示例占位前缀，仅此两种；错误信息不回显密钥本身。"""
    stripped = value.strip()
    if not stripped:
        if not required:
            return None
        return f"{name} is not configured in production; set it to a high-entropy secret"
    if stripped.startswith(_PLACEHOLDER_PREFIX):
        return f"{name} still uses the example placeholder value (CHANGE_ME*); replace it with a high-entropy secret"
    return None


def _url_password_problem(name: str, url: str) -> str | None:
    """校验 DSN / Redis URL 里内嵌的口令：必须存在且不是示例占位值。"""
    if not url.strip():
        return f"{name} is not configured in production; set it with a non-empty password"
    try:
        password = urlsplit(url).password
    except ValueError:
        password = None
    decoded = unquote(password or "")
    if not decoded.strip():
        return f"{name} must include a non-empty password in production"
    if decoded.strip().startswith(_PLACEHOLDER_PREFIX):
        return (
            f"{name} password still uses the example placeholder value (CHANGE_ME*); "
            "replace it with a high-entropy secret"
        )
    return None


def _production_secret_problems(settings: Settings) -> list[str]:
    problems: list[str] = []
    internal_token = settings.internal_token.get_secret_value()
    hmac_secret = settings.internal_hmac_secret.get_secret_value()
    if not internal_token.strip() and not hmac_secret.strip():
        problems.append(
            "DOCQA_AI_INTERNAL_TOKEN or DOCQA_AI_INTERNAL_HMAC_SECRET is not configured in production; "
            "set at least one to a high-entropy secret"
        )
    else:
        for name, value in (
            ("DOCQA_AI_INTERNAL_TOKEN", internal_token),
            ("DOCQA_AI_INTERNAL_HMAC_SECRET", hmac_secret),
        ):
            problem = _secret_problem(name, value, required=False)
            if problem is not None:
                problems.append(problem)
    for name, value in (
        ("DOCQA_CRED_MASTER_KEY", settings.cred_master_key.get_secret_value()),
        ("DOCQA_AI_MINIO_ACCESS_KEY", settings.minio_access_key.get_secret_value()),
        ("DOCQA_AI_MINIO_SECRET_KEY", settings.minio_secret_key.get_secret_value()),
    ):
        problem = _secret_problem(name, value)
        if problem is not None:
            problems.append(problem)
    for previous in settings.cred_previous_key_entries:
        problem = _secret_problem("DOCQA_CRED_MASTER_KEY_PREVIOUS", previous, required=False)
        if problem is not None:
            problems.append(problem)
    for name, url in (
        ("DOCQA_AI_PG_DSN (DOCQA_PG_DSN)", settings.pg_dsn),
        ("DOCQA_AI_REDIS_URL (DOCQA_REDIS_URL)", settings.redis_url),
    ):
        problem = _url_password_problem(name, url)
        if problem is not None:
            problems.append(problem)
    return problems


def _startup_guard_error(settings: Settings, *, production: bool) -> str | None:
    """唯一 bind/凭据守卫：create_app、main 与实际 uvicorn 启动共用。"""
    has_credential = bool(
        settings.internal_token.get_secret_value() or settings.internal_hmac_secret.get_secret_value()
    )
    if production:
        problems = _production_secret_problems(settings)
        if problems:
            return (
                "production secret guard rejected the configuration: "
                + "; ".join(problems)
                + ". Replace empty or placeholder secrets with high-entropy values, "
                "or set DOCQA_ENV=dev/local for non-production."
            )
    if not has_credential and _binds_non_loopback(settings.api_host) and not settings.allow_anonymous_api:
        return (
            "data plane would listen on a non-loopback address without any internal "
            "credential; configure DOCQA_AI_INTERNAL_TOKEN (or HMAC secret), or set "
            "DOCQA_AI_ALLOW_ANONYMOUS_API=true explicitly to opt in"
        )
    return None


def _payload_too_large() -> AgentError:
    return AgentError(
        code=AGT_UPSTREAM_004,
        status=413,
        title="Request payload too large",
        detail="The request body exceeds the accepted size.",
        problem_type="https://docqa.example/problems/agent-protocol",
    )


async def _read_limited_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _MAX_BODY_BYTES:
            raise _payload_too_large()
    return bytes(body)


def _sse_frame(event: str, data: str) -> bytes:
    """单事件 SSE 帧：JSON 载荷单行（串内换行已被 json 转义），帧以空行收尾。"""
    return f"event: {event}\ndata: {data}\n\n".encode()


def _field_errors(exc: ValidationError) -> list[FieldError]:
    errors: list[FieldError] = []
    for item in exc.errors()[:_MAX_ERRORS]:
        location = ".".join(str(part) for part in item.get("loc", ())) or "body"
        message = mask_text(str(item.get("msg", "invalid value"))).masked[:200] or "invalid value"
        errors.append(FieldError(field=location[:200], message=message))
    return errors


def _trace_hint(payload: object, request: Request) -> str | None:
    if isinstance(payload, dict):
        candidate = payload.get("traceId")
        if isinstance(candidate, str) and _TRACE_ID.fullmatch(candidate):
            return candidate
    header = request.headers.get("x-trace-id")
    if header and _TRACE_ID.fullmatch(header):
        return header
    state_trace = getattr(request.state, "header_trace_id", None)
    if isinstance(state_trace, str) and _TRACE_ID.fullmatch(state_trace):
        return state_trace
    return None


def create_app(
    settings: Settings | None = None,
    *,
    agent_service: AgentAskService | None = None,
    tracer: Tracer | None = None,
    tracer_provider: TracerProvider | None = None,
    span_exporter: SpanExporter | None = None,
    business_metrics: BusinessMetrics | None = None,
    reindex_service: Any | None = None,
) -> FastAPI:
    # 显式 settings 不再绕过 bind 守卫：嵌入式/测试调用同样不能意外把无凭据
    # 数据面绑到非回环地址。无参入口保留「未声明 dev 即生产」的默认最严判据。
    explicit_settings = settings is not None
    settings = settings or Settings()
    expected_token = settings.internal_token.get_secret_value()
    hmac_secret = settings.internal_hmac_secret.get_secret_value()
    production = settings.environment == "prod" if explicit_settings else _runs_in_production()
    startup_guard_error = _startup_guard_error(settings, production=production)
    if tracer is None:
        tracer, tracer_provider = build_tracing(settings, exporter=span_exporter)
    metrics, meter_provider = build_metrics(settings)
    # Python 侧指标。实例随应用创建，注册表按实例隔离（见 business_metrics 模块注释）。
    business = business_metrics if business_metrics is not None else BusinessMetrics()

    async def _collect_readiness(application: FastAPI) -> tuple[int, dict[str, Any]]:
        """Probe Redis/PG once and update readiness metrics used by alert rules."""

        checks: dict[str, str] = {}
        redis_client = getattr(application.state, "redis_client", None)
        if redis_client is None:
            checks["redis"] = "unconfigured"
        else:
            try:
                await asyncio.wait_for(redis_client.ping(), timeout=0.5)
                checks["redis"] = "ok"
            except Exception:  # noqa: BLE001 - probe only cares about reachability
                checks["redis"] = "down"
        service = getattr(application.state, "agent_service", None)
        pg_provider = getattr(service, "pg_provider", None)
        if pg_provider is None:
            checks["pg"] = "unconfigured"
        else:
            try:
                async with pg_provider.connection() as connection:
                    async with connection.cursor() as cursor:
                        await asyncio.wait_for(cursor.execute("SELECT 1"), timeout=0.5)
                checks["pg"] = "ok"
            except Exception:  # noqa: BLE001 - probe only cares about reachability
                checks["pg"] = "down"
        degraded = any(value == "down" for value in checks.values())
        metrics_obj = getattr(application.state, "business_metrics", None)
        if metrics_obj is not None:
            metrics_obj.set_readiness(
                not degraded,
                {name: value == "ok" for name, value in checks.items() if value != "unconfigured"},
            )
            stats_reader = getattr(pg_provider, "pool_stats", None)
            stats = stats_reader() if callable(stats_reader) else None
            metrics_obj.set_pg_pool(stats)
        return (503 if degraded else 200), {"status": "unavailable" if degraded else "ok", "checks": checks}

    async def _readiness_probe_loop(application: FastAPI) -> None:
        while True:
            try:
                await _collect_readiness(application)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - metrics probe must not kill the app
                LOGGER.warning("Readiness probe loop failed", exc_info=True)
            await asyncio.sleep(settings.readiness_probe_interval_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.log_level, settings.service_name)
        if app.state.startup_guard_error is not None:
            # 模块级 app = create_app 在导入期不能抛错（ASGI server 要能加载模块），
            # 所以 fail-fast 落到启动阶段：生产缺内部令牌时进程直接起不来，而不是裸奔监听。
            raise RuntimeError(app.state.startup_guard_error)
        if app.state.owns_service:
            checkpointer = None
            if settings.checkpoint_enabled:
                # setup() 幂等且自带版本表；PG 不可达时启动直接失败，不留到运行期才暴露。
                checkpointer = build_checkpointer(settings)
                await setup_checkpointer(checkpointer)
            memory = None
            if settings.memory_enabled:
                # 与 checkpoint 同一守卫形态：启用即在启动期开池建表，失败不留到运行期。
                memory = build_memory_store(settings)
                await setup_memory_store(memory)
            # 图臂工厂：baseline 不构造任何额外对象（保持默认启动路径字节级不变）；
            # agentic/langchain 才按 Settings 的 DOCQA_AI_LLM_* 与 AGENT_GRAPH_* 装配 RAG 组件
            # （配置一致性已在 Settings.validate_consistency 启动期校验）。
            graph_factories: dict = {}
            if settings.agent_graph_mode != "baseline":
                from docqa_ai.agent.rag_graph_factory import build_graph_factories

                graph_factories = build_graph_factories(settings)
            pg_provider = None
            if settings.pg_dsn:
                pg_provider = build_pg_provider(
                    settings.pg_dsn,
                    settings.pg_connect_timeout_s,
                    statement_timeout_ms=settings.pg_statement_timeout_ms,
                )
                try:
                    # 向量表里记录的模型与当前配置不一致时拒绝启动，避免新旧向量混在同一空间；
                    # auto_clean 显式开启时改为清理不一致行（见 Settings 注释）。
                    mismatched = await verify_embedding_space(
                        pg_provider,
                        settings.pg_table,
                        settings.embedding_model,
                        auto_clean=settings.auto_clean_mismatched_vectors,
                    )
                    if mismatched and settings.auto_clean_mismatched_vectors:
                        log_event(
                            LOGGER,
                            logging.WARNING,
                            "Removed vectors built with mismatched embedding models",
                            step="startup",
                            table=settings.pg_table,
                            models=",".join(mismatched)[:200],
                        )
                except BaseException:
                    await pg_provider.aclose()
                    raise
            service, redis_client = build_default_service(
                settings,
                app.state.tracer,
                app.state.metrics,
                app.state.business_metrics,
                pg_provider=pg_provider,
                checkpointer=checkpointer,
                memory=memory,
                graph_factories=graph_factories,
            )
            app.state.agent_service = service
            app.state.redis_client = redis_client
            if checkpointer is not None:
                from docqa_ai.maintenance.checkpoint_cleanup import CheckpointCleanup

                cleanup_provider = build_pg_provider(
                    settings.checkpoint_dsn or settings.pg_dsn,
                    settings.pg_connect_timeout_s,
                    statement_timeout_ms=settings.pg_statement_timeout_ms,
                )
                cleanup = CheckpointCleanup(
                    cleanup_provider,
                    retention_hours=settings.checkpoint_retention_hours,
                )
                app.state.checkpoint_cleanup_provider = cleanup_provider
                app.state.checkpoint_cleanup_task = asyncio.create_task(
                    cleanup.run_forever(settings.checkpoint_cleanup_interval_seconds)
                )
            if app.state.reindex_service is None and pg_provider is not None:
                app.state.reindex_service = _build_reindex_service(settings, pg_provider, redis_client)
            # Redis 是运行期默认 nonce store；实例只建一次，故障降级也共享同一个
            # 进程内 fallback，避免每请求重建导致重放记忆丢失。
            app.state.nonce_store = RedisNonceStore(redis_client, fail_closed=settings.internal_nonce_fail_closed)
            # 账本上限先发布，管理面启动后立刻能读到 `limitsKnown=true`；
            # 失败只降级回显，不阻断启动（见 `publish_experiment_limits`）。
            await service.publish_experiment_limits()
            # 预热失败会被 provider 逐 Server 吞掉并保留空快照，不会阻断启动。
            await service.prewarm_tools()
            app.state.readiness_task = asyncio.create_task(_readiness_probe_loop(app))
        yield
        if app.state.owns_service:
            service = getattr(app.state, "agent_service", None)
            if service is not None:
                await service.aclose()
            reindex = getattr(app.state, "reindex_service", None)
            if reindex is not None and reindex is not reindex_service:
                await reindex.aclose()
            cleanup_task = getattr(app.state, "checkpoint_cleanup_task", None)
            if cleanup_task is not None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await cleanup_task
            cleanup_provider = getattr(app.state, "checkpoint_cleanup_provider", None)
            if cleanup_provider is not None:
                await cleanup_provider.aclose()
            readiness_task = getattr(app.state, "readiness_task", None)
            if readiness_task is not None:
                readiness_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await readiness_task
        redis_client = getattr(app.state, "redis_client", None)
        if redis_client is not None:
            await redis_client.aclose()
        provider = getattr(app.state, "tracer_provider", None)
        if provider is not None:
            provider.shutdown()
        metrics_provider = getattr(app.state, "meter_provider", None)
        if metrics_provider is not None:
            metrics_provider.shutdown()

    app = FastAPI(
        title="docqa-ai",
        version="2.2.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.startup_guard_error = startup_guard_error
    app.state.agent_service = agent_service
    app.state.owns_service = agent_service is None
    app.state.redis_client = None
    app.state.nonce_store = InProcessNonceStore()
    app.state.tracer = tracer
    app.state.tracer_provider = tracer_provider
    app.state.metrics = metrics
    app.state.meter_provider = meter_provider
    app.state.business_metrics = business
    app.state.reindex_service = reindex_service
    app.state.checkpoint_cleanup_task = None
    app.state.checkpoint_cleanup_provider = None
    app.state.readiness_task = None

    if tracer_provider is not None:
        FastAPIInstrumentor.instrument_app(
            app,
            tracer_provider=tracer_provider,
            excluded_urls="health",
        )
    app.add_middleware(TraceContextMiddleware, tracer=tracer)

    if expected_token or hmac_secret:

        @app.middleware("http")
        async def internal_token_guard(request: Request, call_next):
            """网关 → 数据面：默认拦截全部路径，白名单只留 /health*（方案 4.2 步 3）。

            配置了 internal_hmac_secret 时以 HMAC 签名（method/path/query/时间戳/nonce/body）为唯一凭据，静态
            X-Internal-Token 头不再单独放行；未配置时沿用上一轮的静态 token 兼容期
            （Java WebClient 尚未接入签名，属跨服务业务边界，本轮不硬改）。
            """
            path = request.url.path
            if _is_public_path(path):
                return await call_next(request)
            if hmac_secret:
                # 流式读取并在超限时立刻 413，不再 request.body() 一次性
                # 把超大请求读进内存后才比较长度。校验通过后把缓存写回 request._body，
                # 下游 handler / stream() 仍能读取同一份 body（等价于原来的 body() 语义）。
                body_buffer = bytearray()
                async for chunk in request.stream():
                    body_buffer.extend(chunk)
                    if len(body_buffer) > _MAX_BODY_BYTES:
                        return JSONResponse(
                            status_code=413,
                            content={"code": "AGT-AUTH-002", "detail": "signed body too large"},
                        )
                body = bytes(body_buffer)
                request._body = body  # type: ignore[attr-defined]  # Starlette 缓存 body 供下游重放
                # 多副本防重放默认走 Redis；无 Redis 的嵌入式/测试场景使用应用级
                # InProcessNonceStore。Redis 故障由 store 降级并记录 WARN。
                try:
                    verified = await verify_internal_signature(
                        hmac_secret,
                        request.method,
                        path,
                        body,
                        request.headers.get(TIMESTAMP_HEADER, ""),
                        request.headers.get(SIGNATURE_HEADER, ""),
                        request.headers.get(NONCE_HEADER, ""),
                        query=request.url.query,
                        nonce_store=request.app.state.nonce_store,
                        version=request.headers.get(HMAC_VERSION_HEADER),
                    )
                except HmacVersionError:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "code": "AGT-AUTH-003",
                            "detail": "unsupported X-DocQA-HMAC-Version; expected 1 or 1.1",
                        },
                    )
                except NonceStoreUnavailable:
                    # fail-closed 时明确 503，不静默降级到进程内去重
                    return JSONResponse(
                        status_code=503,
                        content={
                            "code": "AGT-AUTH-004",
                            "detail": "internal nonce store unavailable",
                        },
                    )
                if not verified:
                    return JSONResponse(
                        status_code=401,
                        content={"code": "AGT-AUTH-002", "detail": "internal signature missing or invalid"},
                    )
            elif not hmac.compare_digest(request.headers.get(_INTERNAL_TOKEN_HEADER, ""), expected_token):
                return JSONResponse(
                    status_code=401,
                    content={"code": "AGT-AUTH-001", "detail": "internal token missing or invalid"},
                )
            return await call_next(request)

    @app.exception_handler(AgentError)
    async def agent_error_handler(request: Request, exc: AgentError) -> JSONResponse:
        problem = exc.to_problem()
        return JSONResponse(status_code=exc.status, content=problem.as_dict())

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        trace_id = getattr(request.state, "header_trace_id", None)
        log_event(
            LOGGER,
            logging.ERROR,
            "Unhandled API error",
            step="api",
            httpStatus=500,
            errorType=type(exc).__name__,
        )
        error = internal_error(trace_id=trace_id if isinstance(trace_id, str) else None)
        return JSONResponse(status_code=error.status, content=error.to_problem().as_dict())

    @app.get("/health")
    async def health() -> dict[str, str]:
        """兼容旧调用方：等价于 liveness。编排器请改用 /health/ready。"""
        return {
            "status": "ok",
            "service": settings.service_name,
            "protocolVersion": PROTOCOL_VERSION,
        }

    @app.get("/health/live", include_in_schema=False)
    async def liveness() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    @app.get("/health/ready", include_in_schema=False)
    async def readiness() -> Response:
        """readiness 探真实依赖：任一依赖 down 返回 503，让编排器摘除实例。"""
        status_code, content = await _collect_readiness(app)
        return JSONResponse(status_code=status_code, content=content)

    async def _read_ask_request(request: Request, instance: str) -> tuple[AgentAskRequest, str | None]:
        """两个问答端点共享的请求体现状（抽出，行为与抽出前逐字节一致）。

        返回解析后的请求与 trace 线索；一切形状错误在返回前抛出 JSON ProblemDetail——
        这类拒绝发生在任何 SSE 字节之前，因此两个端点都保持「首字节前拒绝 = 普通 JSON」。
        """
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise protocol_violation(
                "Content-Type must be application/json",
                errors=[FieldError(field="body", message="unsupported content type")],
                instance=instance,
            )
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError:
                length = 0
            if length > _MAX_BODY_BYTES:
                error = _payload_too_large()
                error.instance = instance
                raise error
        body = await _read_limited_body(request)
        try:
            payload: Any = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise protocol_violation(
                "Request body is not valid JSON",
                errors=[FieldError(field="body", message="invalid JSON")],
                instance=instance,
            ) from exc
        if not isinstance(payload, dict):
            raise protocol_violation(
                "Request body must be a JSON object",
                errors=[FieldError(field="body", message="expected a JSON object")],
                trace_id=_trace_hint(payload, request),
                instance=instance,
            )
        trace_hint = _trace_hint(payload, request)
        try:
            ask_request = AgentAskRequest.model_validate_json(body)
        except ValidationError as exc:
            raise protocol_violation(
                "Request body failed protocol validation",
                errors=_field_errors(exc),
                trace_id=trace_hint,
                instance=instance,
            ) from exc
        return ask_request, trace_hint

    def _align_trace(request: Request, ask_request: AgentAskRequest) -> None:
        header_trace = getattr(request.state, "header_trace_id", None)
        continuation = bool(getattr(request.state, "trace_continuation", False))
        if isinstance(header_trace, str) and header_trace != ask_request.trace_id:
            trace.get_current_span().set_attribute("trace.mismatch", True)
            trace.get_current_span().set_attribute("expected_trace_id", ask_request.trace_id)
        elif not continuation:
            annotate_expected_trace(ask_request.trace_id, False)

    def _remaining_deadline(received_at: float, ask_request: AgentAskRequest, instance: str) -> Deadline:
        elapsed_ms = int((time.monotonic() - received_at) * 1000)
        remaining_ms = ask_request.deadline_ms - elapsed_ms
        if remaining_ms <= 0:
            raise deadline_exceeded(trace_id=ask_request.trace_id, instance=instance)
        return Deadline(remaining_ms)

    @app.post("/agent/ask", response_model=AgentAskResponse)
    async def agent_ask(request: Request) -> AgentAskResponse:
        received_at = time.monotonic()
        ask_request, _trace_hint_value = await _read_ask_request(request, "/agent/ask")
        _align_trace(request, ask_request)
        deadline = _remaining_deadline(received_at, ask_request, "/agent/ask")
        service: AgentAskService = request.app.state.agent_service
        return await service.ask(ask_request, deadline=deadline)

    @app.post("/agent/ask/stream")
    async def agent_ask_stream(request: Request) -> Response:
        """流式问答：首字节前失败返回普通 JSON ProblemDetail，之后为 text/event-stream。

        请求体形狀错误与协议协商（protocolVersion 必须是 1.1）在升流前拒绝；
        首字节前失败（Kill Switch / PII / 预算 / 检索 / 上游不可用等）同样按标准
        HTTP 状态 + JSON ProblemDetail 返回——网关 `WebClientPythonAgentClient.mapHttpError`
        正是按这个状态码 + body 解析，且此时 `AskService` 尚未下发 meta 帧。
        只有已经产出首个事件之后的失败才转成 SSE error 帧并关闭：半完成流不发 done，
        网关按「无 done」记为失败，客户端与评测都不会把它当成功。
        """
        received_at = time.monotonic()
        ask_request, _trace_hint_value = await _read_ask_request(request, "/agent/ask/stream")
        if ask_request.protocol_version != STREAM_PROTOCOL_VERSION:
            raise protocol_violation(
                f"Stream endpoint requires protocolVersion {STREAM_PROTOCOL_VERSION}",
                errors=[
                    FieldError(
                        field="protocolVersion",
                        message=f"must be {STREAM_PROTOCOL_VERSION} for the stream endpoint",
                    )
                ],
                trace_id=ask_request.trace_id,
                instance="/agent/ask/stream",
            )
        _align_trace(request, ask_request)
        deadline = _remaining_deadline(received_at, ask_request, "/agent/ask/stream")
        service: AgentAskService = request.app.state.agent_service
        iterator = service.ask_stream(ask_request, deadline=deadline)
        try:
            # 先取首事件再决定响应形态：没有任何字节发出时，错误仍是标准 HTTP/JSON。
            first_event = await iterator.__anext__()
        except AgentError as exc:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await iterator.aclose()
            return JSONResponse(status_code=exc.status, content=exc.to_problem().as_dict())
        except asyncio.CancelledError:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await iterator.aclose()
            raise
        except Exception:
            # 非 AgentError 交给全局异常处理器输出 500 JSON（仍是首字节前语义）。
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await iterator.aclose()
            raise

        async def events() -> AsyncIterator[AskStreamEvent]:
            yield first_event
            async for event in iterator:
                yield event

        async def frames() -> AsyncIterator[bytes]:
            try:
                async for event in events():
                    if event.kind == "delta":
                        yield _sse_frame("delta", json.dumps({"text": event.text}, ensure_ascii=False))
                    else:
                        if event.response is None:
                            raise AgentError(
                                code=AGT_UPSTREAM_004,
                                status=500,
                                title="Agent stream produced an invalid event",
                                detail="done event is missing the response payload",
                                problem_type="https://docqa.example/problems/agent-internal",
                            )
                        yield _sse_frame("done", event.response.model_dump_json(by_alias=True))
            except AgentError as exc:
                # 流式中失败：error 帧 + 关闭，绝不补发 done。
                yield _sse_frame("error", json.dumps(exc.to_problem().as_dict(), ensure_ascii=False))
            finally:
                # 客户端断连 / 取消时显式收口 ask_stream，触发其取消图任务的清理逻辑；
                # 收口过程中的 CancelledError 不能遮住原始错误或把取消变成 500。
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await iterator.aclose()

        return StreamingResponse(frames(), media_type="text/event-stream")

    def _memory_store_or_503(request: Request) -> MemoryStore:
        """内部管理端点共用：记忆未启用时 503（不静默返回空清单假装功能存在）。"""
        service = getattr(request.app.state, "agent_service", None)
        memory = getattr(service, "memory", None)
        if memory is None:
            raise upstream_unavailable("Long-term memory is not enabled on this data plane.")
        return memory

    def _parse_identity(tenant_id: str, user_id: str, instance: str) -> tuple[uuid.UUID, uuid.UUID]:
        try:
            return uuid.UUID(tenant_id), uuid.UUID(user_id)
        except ValueError as exc:
            raise protocol_violation(
                "tenantId and userId must be UUIDs",
                errors=[FieldError(field="tenantId/userId", message="expected UUID values")],
                instance=instance,
            ) from exc

    @app.get("/internal/memories")
    async def internal_list_memories(request: Request, tenantId: str = "", userId: str = "") -> JSONResponse:
        """网关管理面代理入口：落在 internal-token/HMAC 中间件之后（白名单只豁免 /health*）。"""
        memory = _memory_store_or_503(request)
        tenant, user = _parse_identity(tenantId, userId, "/internal/memories")
        facts = await memory.list_facts(tenant, user)
        return JSONResponse(
            content={
                "items": [
                    {"key": fact.key, "text": fact.text, "createdAt": fact.created_at.isoformat()} for fact in facts
                ]
            }
        )

    @app.delete("/internal/memories/{key}")
    async def internal_delete_memory(request: Request, key: str, tenantId: str = "", userId: str = "") -> Response:
        memory = _memory_store_or_503(request)
        tenant, user = _parse_identity(tenantId, userId, f"/internal/memories/{key}")
        try:
            uuid.UUID(key)
        except ValueError:
            return JSONResponse(status_code=404, content={"detail": "memory not found"})
        if not await memory.forget(tenant, user, key):
            return JSONResponse(status_code=404, content={"detail": "memory not found"})
        return Response(status_code=204)

    def _reindex_or_503(request: Request) -> Any:
        service = getattr(request.app.state, "reindex_service", None)
        if service is None:
            raise upstream_unavailable("Vector reindex is not available on this data plane.")
        return service

    def _parse_table(value: str, field: str) -> str:
        if not isinstance(value, str) or not _REINDEX_TABLE.fullmatch(value):
            raise protocol_violation(
                f"{field} must be a valid vector table name",
                errors=[FieldError(field=field, message="invalid table name")],
                instance="/internal/reindex/jobs",
            )
        return value

    @app.post("/internal/reindex/jobs")
    async def internal_create_reindex_job(request: Request) -> Response:
        service = _reindex_or_503(request)
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001 - malformed JSON is a client error
            raise protocol_violation(
                "Request body must be valid JSON",
                errors=[FieldError(field="body", message="invalid JSON")],
                instance="/internal/reindex/jobs",
            ) from exc
        if not isinstance(payload, dict):
            raise protocol_violation(
                "Request body must be a JSON object",
                errors=[FieldError(field="body", message="expected a JSON object")],
                instance="/internal/reindex/jobs",
            )
        tenant_id = payload.get("tenantId")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise protocol_violation(
                "tenantId is required",
                errors=[FieldError(field="tenantId", message="required")],
                instance="/internal/reindex/jobs",
            )
        raw_documents = payload.get("documentIds", [])
        if raw_documents is None:
            raw_documents = []
        if not isinstance(raw_documents, list) or len(raw_documents) > 500:
            raise protocol_violation(
                "documentIds must be a list of at most 500 UUIDs",
                errors=[FieldError(field="documentIds", message="invalid list")],
                instance="/internal/reindex/jobs",
            )
        try:
            document_ids = tuple(uuid.UUID(str(item)) for item in raw_documents)
        except ValueError as exc:
            raise protocol_violation(
                "documentIds must contain UUIDs",
                errors=[FieldError(field="documentIds", message="expected UUID values")],
                instance="/internal/reindex/jobs",
            ) from exc
        source_table = payload.get("sourceTable") or settings.pg_table
        target_table = payload.get("targetTable") or settings.pg_table
        embedding_model = payload.get("embeddingModel")
        if not isinstance(source_table, str) or not isinstance(target_table, str):
            raise protocol_violation(
                "sourceTable and targetTable must be strings",
                errors=[FieldError(field="sourceTable/targetTable", message="expected strings")],
                instance="/internal/reindex/jobs",
            )
        _parse_table(source_table, "sourceTable")
        _parse_table(target_table, "targetTable")
        if embedding_model is not None and not isinstance(embedding_model, str):
            raise protocol_violation(
                "embeddingModel must be a string",
                errors=[FieldError(field="embeddingModel", message="expected string")],
                instance="/internal/reindex/jobs",
            )
        try:
            job = await service.create_job(
                tenant_id=tenant_id.strip(),
                document_ids=document_ids,
                source_table=source_table,
                target_table=target_table,
                embedding_model=embedding_model,
            )
        except ValueError as exc:
            # Only the service's own validation errors carry a message meant for the
            # caller; any other ValueError is reported generically.
            detail = str(exc) if isinstance(exc, ReindexValidationError) else "invalid re-index request"
            raise protocol_violation(
                detail,
                errors=[FieldError(field="body", message=detail[:200])],
                instance="/internal/reindex/jobs",
            ) from exc
        return JSONResponse(status_code=201, content={"data": job.to_api()})

    @app.get("/internal/reindex/jobs")
    async def internal_list_reindex_jobs(request: Request, tenantId: str = "", limit: int = 50) -> JSONResponse:
        service = _reindex_or_503(request)
        jobs = await service.list_jobs(tenant_id=tenantId.strip() or None, limit=max(1, min(limit, 200)))
        return JSONResponse(content={"items": [job.to_api() for job in jobs]})

    @app.get("/internal/reindex/jobs/{job_id}")
    async def internal_get_reindex_job(request: Request, job_id: str) -> JSONResponse:
        service = _reindex_or_503(request)
        try:
            parsed = uuid.UUID(job_id)
        except ValueError:
            return JSONResponse(status_code=404, content={"detail": "reindex job not found"})
        try:
            job = await service.get_job(parsed)
        except Exception as exc:  # noqa: BLE001 - ReindexNotFound maps to 404
            if getattr(exc, "status", 500) == 404:
                return JSONResponse(status_code=404, content={"detail": "reindex job not found"})
            raise
        return JSONResponse(content={"data": job.to_api()})

    @app.post("/internal/reindex/jobs/{job_id}/cancel")
    async def internal_cancel_reindex_job(request: Request, job_id: str) -> JSONResponse:
        service = _reindex_or_503(request)
        try:
            parsed = uuid.UUID(job_id)
            job = await service.cancel_job(parsed)
        except ValueError:
            return JSONResponse(status_code=404, content={"detail": "reindex job not found"})
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "status", 500) == 404:
                return JSONResponse(status_code=404, content={"detail": "reindex job not found"})
            raise
        return JSONResponse(content={"data": job.to_api()})

    @app.post("/internal/reindex/jobs/{job_id}/retry")
    async def internal_retry_reindex_job(request: Request, job_id: str) -> JSONResponse:
        service = _reindex_or_503(request)
        try:
            parsed = uuid.UUID(job_id)
            job = await service.retry_job(parsed)
        except ValueError:
            return JSONResponse(status_code=404, content={"detail": "reindex job not found"})
        except ReindexError as exc:
            # The reindex service's own error types: status is a fixed value defined on the
            # class and the message is written by the service, so both may be returned.
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001
            # Any other failure is logged with its type only and answered with the same
            # generic body as the global handler; the exception text never leaves the service.
            trace_id = getattr(request.state, "header_trace_id", None)
            log_event(
                LOGGER,
                logging.ERROR,
                "Unhandled re-index retry error",
                step="api",
                httpStatus=500,
                errorType=type(exc).__name__,
            )
            error = internal_error(trace_id=trace_id if isinstance(trace_id, str) else None)
            return JSONResponse(status_code=error.status, content=error.to_problem().as_dict())
        return JSONResponse(content={"data": job.to_api()})

    return app


_REINDEX_TABLE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _build_reindex_service(settings: Settings, pg_provider: Any, redis_client: Any) -> Any:
    """Assemble the reindex service from the same pool/ledger used by the ask path."""

    from docqa_ai.api.wiring import build_embedder, build_experiment_ledger
    from docqa_ai.maintenance.reindex import (
        PgReindexJobStore,
        PgReindexSource,
        VectorReindexService,
    )
    from docqa_ai.parse_worker.vector_writer import PgVectorWriter

    experiment = build_experiment_ledger(settings, redis_client)
    embedder = build_embedder(settings, experiment)

    def writer_factory(table: str) -> Any:
        return PgVectorWriter(
            settings.pg_dsn,
            table,
            dimensions=settings.embedding_dimensions,
            connect_timeout_s=settings.pg_connect_timeout_s,
            connection_provider=pg_provider,
            statement_timeout_ms=settings.pg_statement_timeout_ms,
        )

    return VectorReindexService(
        source=PgReindexSource(pg_provider),
        embedder=embedder,
        writer_factory=writer_factory,
        job_store=PgReindexJobStore(pg_provider),
        embedding_model=settings.embedding_model,
        embedding_timeout_s=settings.embedding_timeout_ms / 1000.0,
        batch_size=settings.embedding_batch_size,
    )


def build_metrics_app(business: BusinessMetrics) -> FastAPI:
    """方案 4.2 步 3：/metrics 从业务端口移到独立内网端口。

    主 app 不再注册任何指标端点；这个最小 app 只监听 metrics_host:metrics_port（默认
    loopback 9090），由 main() 在 metrics_exposed=True 时与主 server 一起起。生产默认
    metrics_exposed=False，因此默认零暴露面不变。
    """
    metrics_app = FastAPI(title="docqa-ai-metrics", docs_url=None, redoc_url=None, openapi_url=None)

    @metrics_app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        return Response(
            content=business.render(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    return metrics_app


app = create_app()


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, settings.service_name)
    guard_error = _startup_guard_error(settings, production=_runs_in_production())
    if guard_error is not None:
        raise RuntimeError(guard_error)
    # main() 不再复用导入期创建的全局 app：同一份 Settings 同时决定中间件、
    # 启动守卫和 uvicorn 真实 bind，避免环境/参数只改变其中一个面。
    runtime_app = create_app(settings)
    if sys.platform == "win32":
        # uvicorn 在 Windows 上硬编码 ProactorEventLoop 并绕过全局策略，而 psycopg 异步连接
        # 会直接拒绝它，因此自建 Server 并用 Selector 循环驱动，否则 PGVector 检索恒定 503。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_serve(settings, runtime_app))


async def _serve(settings: Settings, runtime_app: FastAPI | None = None) -> None:
    """主业务端口 +（可选）独立内网 metrics 端口；bind 与 app 配置同源。"""
    runtime_app = runtime_app or create_app(settings)
    if runtime_app.state.startup_guard_error is not None:
        raise RuntimeError(runtime_app.state.startup_guard_error)
    servers: list[uvicorn.Server] = [
        uvicorn.Server(uvicorn.Config(runtime_app, host=settings.api_host, port=settings.api_port, log_config=None))
    ]
    if settings.metrics_exposed:
        metrics_app = build_metrics_app(runtime_app.state.business_metrics)
        servers.append(
            uvicorn.Server(
                uvicorn.Config(
                    metrics_app,
                    host=settings.metrics_host,
                    port=settings.metrics_port,
                    log_config=None,
                )
            )
        )
    await asyncio.gather(*(server.serve() for server in servers))


if __name__ == "__main__":
    main()
