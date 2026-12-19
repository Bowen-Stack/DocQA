from __future__ import annotations

import logging
import os

from langgraph.checkpoint.base import BaseCheckpointSaver
from opentelemetry.trace import Tracer
from redis.asyncio import Redis

from docqa_ai.agent.service import AgentAskService
from docqa_ai.business_metrics import BusinessMetrics
from docqa_ai.config import Settings
from docqa_ai.governance.budget import RedisBudgetStore
from docqa_ai.governance.experiment_budget import ExperimentBudgetStore, RedisExperimentBudgetStore
from docqa_ai.governance.experiment_egress import BudgetedEmbeddingProvider, BudgetedRerankProvider
from docqa_ai.governance.kill_switch import RedisKillSwitch
from docqa_ai.governance.memory import MemoryStore
from docqa_ai.governance.model_connection import (
    CredentialCipher,
    PlannerResolver,
    RedisModelConnectionStore,
    ResolvedPlanner,
)
from docqa_ai.governance.tool_rate_limit import RedisToolRateLimiter
from docqa_ai.logging_setup import log_event
from docqa_ai.metrics import ToolMetrics
from docqa_ai.providers.embeddings import (
    EmbeddingProvider,
    OfflineEmbeddingProvider,
    OpenAIEmbeddingProvider,
)
from docqa_ai.providers.planner import OfflinePlanner, OpenAIPlanner
from docqa_ai.providers.rerank import DashScopeRerankProvider, NoopRerank, RerankProvider
from docqa_ai.rag.lexical_repository import (
    LexicalRepository,
    PgLexicalRepository,
    UnavailableLexicalRepository,
)
from docqa_ai.rag.pg_connection import PgConnectionProvider, build_pg_provider
from docqa_ai.rag.repository import (
    PgVectorRepository,
    UnavailableVectorRepository,
    VectorRepository,
)
from docqa_ai.rag.service import RetrievalService
from docqa_ai.tools import (
    CalculatorTool,
    CurrentTimeTool,
    DocumentSearchTool,
    Tool,
    ToolRegistry,
    build_web_toolset,
)
from docqa_ai.tools.mcp import (
    McpClient,
    McpHttpClient,
    McpServer,
    McpStdioConfig,
    McpToolProvider,
    SdkMcpClient,
)

LOGGER = logging.getLogger(__name__)


def build_repositories(
    settings: Settings,
    pg_provider: PgConnectionProvider | None = None,
) -> tuple[VectorRepository, LexicalRepository]:
    """两路仓库共用同一个 DSN 与同一个表名：同一条授权谓词的前提是同一份数据面。

    连接池由组装根注入，两路仓库共享同一个 provider；未注入时才各自直连（仅测试/离线路径）。
    """

    if not settings.pg_dsn:
        return UnavailableVectorRepository(), UnavailableLexicalRepository()
    provider = pg_provider or build_pg_provider(
        settings.pg_dsn,
        settings.pg_connect_timeout_s,
        statement_timeout_ms=settings.pg_statement_timeout_ms,
    )
    return (
        PgVectorRepository(
            settings.pg_dsn,
            settings.pg_table,
            settings.pg_connect_timeout_s,
            settings.embedding_dimensions,
            connection_provider=provider,
            hnsw_ef_search=settings.pg_hnsw_ef_search,
            statement_timeout_ms=settings.pg_statement_timeout_ms,
        ),
        PgLexicalRepository(
            settings.pg_dsn,
            settings.pg_table,
            settings.pg_connect_timeout_s,
            connection_provider=provider,
            statement_timeout_ms=settings.pg_statement_timeout_ms,
        ),
    )


def build_experiment_ledger(settings: Settings, redis_client: Redis) -> ExperimentBudgetStore | None:
    """全局额度账本只在「真会往外发字节」的组合下构造。

    谓词与配置里的启动守卫同源（②）：三个 Provider 全离线**且未打开界面模型连接**
    ⇒ None ⇒ 一个 Redis 键都不写，默认配置与纯离线形态逐字节一致；只要有一个切真
    （或打开了界面连接）⇒ 守卫已保证额度为正，不会出现「额度 0 把每个请求都软降级」的假死。
    """

    real_egress = (
        settings.embedding_provider != "offline"
        or settings.llm_provider != "offline"
        or settings.rerank_provider != "offline"
        # 界面配置的模型连接同样真实外呼：env 全 offline 时若不构造账本，
        # 管理员在界面激活的真模型就成了不受额度约束的出口（守卫已保证此时额度为正）。
        or settings.model_connections_enabled
    )
    if not real_egress:
        return None
    return RedisExperimentBudgetStore(
        redis_client,
        settings.experiment_budget,
        settings.experiment_token_budget,
        settings.budget_key_prefix,
    )


def build_embedder(settings: Settings, experiment: ExperimentBudgetStore | None) -> EmbeddingProvider:
    if settings.embedding_provider == "offline":
        return OfflineEmbeddingProvider(settings.embedding_model, settings.embedding_dimensions)
    provider = OpenAIEmbeddingProvider(
        settings.embedding_base_url,
        settings.embedding_api_key.get_secret_value(),
        settings.embedding_model,
        settings.embedding_dimensions,
    )
    if experiment is None:
        return provider
    return BudgetedEmbeddingProvider(provider, experiment)


def build_reranker(settings: Settings, experiment: ExperimentBudgetStore | None) -> RerankProvider:
    """offline 也注入 `NoopRerank`：名次通道存在但不外呼，结果与不注入逐字段相等（有对应用例保证）。

    这里用 `NoopRerank` 自己的模型名而不是配置里的 `rerank_model`——通道没有外呼，
    把真实模型名写到 span 上就是一条假的出网证据。
    """

    if settings.rerank_provider == "offline":
        return NoopRerank()
    provider = DashScopeRerankProvider(
        settings.rerank_base_url,
        settings.rerank_api_key.get_secret_value(),
        settings.rerank_model,
    )
    if experiment is None:
        return provider
    return BudgetedRerankProvider(provider, experiment)


def build_mcp_servers(settings: Settings) -> tuple[McpServer, ...]:
    """关闭时不构造任何客户端，零外呼由结构保证，而不是靠调用点自觉。

    stdio 条目走官方 SDK 适配层（独立 Proactor 线程 + 熔断）；HTTP 条目沿用自研客户端。
    令牌只从配置指向的环境变量读取，既不进 Settings 字段，也不进日志。
    """

    if not settings.mcp_enabled:
        return ()
    timeout_s = settings.mcp_call_timeout_ms / 1000.0
    servers: list[McpServer] = []
    for entry in settings.mcp_servers:
        client: McpClient
        if entry.transport == "stdio":
            try:
                client = SdkMcpClient(
                    entry.name,
                    McpStdioConfig(
                        command=entry.command,
                        args=tuple(entry.args),
                        env_names=tuple(entry.env),
                        cwd=entry.cwd or None,
                    ),
                    timeout_s=timeout_s,
                    startup_timeout_s=settings.mcp_startup_timeout_ms / 1000.0,
                    max_concurrency=settings.mcp_max_concurrency,
                    failure_threshold=settings.mcp_failure_threshold,
                    circuit_open_s=settings.mcp_circuit_open_seconds,
                )
            except ValueError as exc:
                # 依赖未预置或密钥变量缺席只影响这一个 Server，不阻断问答面。
                LOGGER.warning(
                    "MCP stdio server skipped: server=%s error=%s",
                    entry.name,
                    type(exc).__name__,
                )
                continue
        else:
            client = McpHttpClient(
                entry.url,
                token=os.environ.get(entry.token_env, "") if entry.token_env else "",
                timeout_s=timeout_s,
                max_response_bytes=settings.mcp_max_response_bytes,
            )
        servers.append(
            McpServer(
                entry.name,
                client,
                tuple(entry.allowed_tools),
                timeout_s=timeout_s,
            )
        )
    if not servers:
        log_event(LOGGER, logging.WARNING, "MCP enabled without configured servers", step="mcp")
    return tuple(servers)


def build_mcp_provider(settings: Settings, tracer: Tracer | None = None) -> McpToolProvider | None:
    servers = build_mcp_servers(settings)
    if not settings.mcp_enabled:
        return None
    return McpToolProvider(
        servers,
        ttl_seconds=settings.mcp_discovery_ttl_seconds,
        max_tools=settings.mcp_max_tools,
        tracer=tracer,
    )


def build_default_service(
    settings: Settings,
    tracer: Tracer,
    metrics: ToolMetrics | None = None,
    business: BusinessMetrics | None = None,
    *,
    pg_provider: PgConnectionProvider | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    memory: MemoryStore | None = None,
    graph_factories: dict | None = None,
) -> tuple[AgentAskService, Redis]:
    redis_client = Redis.from_url(
        settings.redis_url,
        socket_timeout=settings.redis_socket_timeout_ms / 1000.0,
        socket_connect_timeout=settings.redis_socket_timeout_ms / 1000.0,
        decode_responses=True,
    )
    budget = RedisBudgetStore(redis_client, settings.budget_key_prefix)
    kill_switch = RedisKillSwitch(
        redis_client,
        settings.kill_switch_key,
        settings.kill_switch_cache_ms,
    )
    experiment = build_experiment_ledger(settings, redis_client)
    embedder = build_embedder(settings, experiment)
    planner: OfflinePlanner | OpenAIPlanner
    if settings.llm_provider == "offline":
        # 离线抽取式 planner 用自己的身份：此前这里传 settings.llm_model，于是
        # 「provider=offline 却在审计里报 model=qwen-plus」——审计必须说真话。
        planner = OfflinePlanner()
    else:
        planner = OpenAIPlanner(
            settings.llm_base_url,
            settings.llm_api_key.get_secret_value(),
            settings.llm_model,
            tool_protocol=settings.tool_protocol,
            max_citations=settings.max_citations,
        )
    # 单一组装根：进程内只建一次连接池，读侧两路仓库与 AgentAskService 的关闭钩子共用它。
    pg_provider = pg_provider or (
        build_pg_provider(
            settings.pg_dsn,
            settings.pg_connect_timeout_s,
            statement_timeout_ms=settings.pg_statement_timeout_ms,
        )
        if settings.pg_dsn
        else None
    )
    repository, lexical_repository = build_repositories(settings, pg_provider)
    retrieval = RetrievalService(
        repository,
        embedder,
        top_k=settings.retrieval_top_k,
        min_score=settings.retrieval_min_score,
        embedding_timeout_s=settings.embedding_timeout_ms / 1000.0,
        embedding_dimensions=settings.embedding_dimensions,
        lexical_repository=lexical_repository,
        lexical_enabled=settings.lexical_recall_enabled,
        lexical_candidate_limit=settings.retrieval_lexical_candidate_limit,
        fusion_rrf_k=settings.fusion_rrf_k,
        lexical_min_query_chars=settings.lexical_min_query_chars,
        reranker=build_reranker(settings, experiment),
        rerank_timeout_s=settings.rerank_timeout_ms / 1000.0,
        tracer=tracer,
        business=business,
        vector_collection=settings.pg_table,
        # 有真实数据面时强制租户信封：缺 tenantId 直接 fail-closed，不再静默退回 scope 隔离。
        require_tenant_id=bool(settings.pg_dsn),
    )
    web = build_web_toolset(settings, metrics=metrics)
    builtin_tools: list[Tool] = [
        DocumentSearchTool(max_results=min(3, settings.retrieval_top_k)),
        CalculatorTool(),
        CurrentTimeTool(),
    ]
    if web is not None:
        builtin_tools.extend(web.tools)
    tools = ToolRegistry(builtin_tools)
    mcp = build_mcp_provider(settings, tracer)
    if metrics is not None and mcp is not None:
        metrics.bind_server_states(mcp.up_states)
    rate_limiter = (
        RedisToolRateLimiter(redis_client, settings.tool_rate_limit_per_minute)
        if settings.tool_rate_limit_enabled
        else None
    )
    resolver = None
    if settings.model_connections_enabled:
        resolver = PlannerResolver(
            RedisModelConnectionStore(
                redis_client,
                settings.model_connection_key_prefix,
                settings.model_connection_cache_ms,
            ),
            CredentialCipher(
                settings.cred_master_key.get_secret_value(),
                settings.cred_previous_key_entries,
            ),
            ResolvedPlanner(
                planner=planner,
                model=planner.model,
                provider=settings.llm_provider,
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key.get_secret_value(),
            ),
            allowed_hosts=settings.llm_allowed_host_entries,
            allow_private=settings.llm_allow_private,
            tool_protocol=settings.tool_protocol,
            max_citations=settings.max_citations,
        )
    service = AgentAskService(
        settings,
        budget,
        kill_switch,
        retrieval,
        planner,
        tools,
        tracer=tracer,
        experiment=experiment,
        mcp=mcp,
        web=web,
        rate_limiter=rate_limiter,
        metrics=metrics,
        business=business,
        pg_provider=pg_provider,
        planner_resolver=resolver,
        checkpointer=checkpointer,
        redis=redis_client,
        memory=memory,
        graph_factories=graph_factories,
    )
    log_event(
        LOGGER,
        logging.INFO,
        "AI service initialized",
        provider=settings.llm_provider,
        model=settings.llm_model,
        webTools=len(web.tools) if web is not None else 0,
    )
    if resolver is not None:
        # 上面那行报的是 env 回退项；界面连接生效时实际模型以每请求解析结果为准。
        log_event(
            LOGGER,
            logging.INFO,
            "Model connection resolution enabled; env provider is now the fallback",
            step="model_connection",
            status="enabled",
        )
    return service, redis_client
