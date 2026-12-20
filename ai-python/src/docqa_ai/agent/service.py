from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from opentelemetry import trace
from opentelemetry.trace import Tracer
from redis.asyncio import Redis
from redis.exceptions import RedisError

from docqa_ai.agent.adapters import BaselineAdapter
from docqa_ai.agent.checkpoint import close_checkpointer
from docqa_ai.agent.errors import CheckpointBusyError, DeadlineExceeded, PiiLeakError, PlannerProtocolError
from docqa_ai.agent.graph import BUDGET_FALLBACK_ANSWER, AgentGraph, question_fingerprint
from docqa_ai.agent.graph_port import GraphInput, GraphOutput, GraphPort
from docqa_ai.agent.response import audit_pii_block as _audit_pii_block
from docqa_ai.agent.response import build_agent_response
from docqa_ai.business_metrics import BusinessMetrics
from docqa_ai.config import Settings
from docqa_ai.governance.audit import AuditCollector
from docqa_ai.governance.budget import (
    BudgetError,
    BudgetSnapshot,
    BudgetStore,
    Deadline,
)
from docqa_ai.governance.experiment_budget import ExperimentBudgetStore
from docqa_ai.governance.injection import detect_injection
from docqa_ai.governance.kill_switch import KillSwitch
from docqa_ai.governance.memory import MemoryStore, close_memory_store, memory_command_fact
from docqa_ai.governance.model_connection import PlannerResolver, ResolvedPlanner
from docqa_ai.governance.tool_rate_limit import ToolRateLimiter
from docqa_ai.logging_setup import log_event
from docqa_ai.metrics import ToolMetrics
from docqa_ai.pii.masker import VERSION as PII_VERSION
from docqa_ai.pii.masker import mask_text
from docqa_ai.pii.stream import StreamPiiMasker
from docqa_ai.protocol.errors import (
    AGT_INTERNAL_001,
    AGT_UPSTREAM_001,
    AGT_UPSTREAM_002,
    AGT_UPSTREAM_003,
    AgentError,
    deadline_exceeded,
    internal_error,
    kill_switch_open,
    model_call_failed,
    model_error_code,
    pii_blocked,
    upstream_unavailable,
)
from docqa_ai.protocol.models import (
    AgentAskRequest,
    AgentAskResponse,
)
from docqa_ai.providers.planner import ContextBlock, PlanContext, Planner, PlannerTimeout, PlannerUnavailable
from docqa_ai.providers.tokens import estimate_tokens
from docqa_ai.providers.upstream import MODEL_ERROR_KINDS
from docqa_ai.rag.pg_connection import PgConnectionProvider
from docqa_ai.rag.service import (
    RetrievalDeadlineExceeded,
    RetrievalResult,
    RetrievalService,
    RetrievalUnavailable,
)
from docqa_ai.tools.mcp.provider import McpToolProvider
from docqa_ai.tools.registry import ToolRegistry
from docqa_ai.tools.web.toolset import WebToolset

LOGGER = logging.getLogger(__name__)

_MEMORY_ACK = "已记住这条信息，后续问答会把它作为参考；它不会改变工具与引用规则。"
_MEMORY_EMPTY = "记忆内容为空，未写入。请在「记住：」之后补充要记忆的事实。"
_MEMORY_REJECTED = "这条记忆包含疑似指令性内容，未通过安全检查，未写入。请改写为客观事实后再试。"
# 取消后等待图任务收口的超时：图任务被取消后仍应向调用方归还检查点锁与响应体。
_STREAM_CANCEL_TIMEOUT_S = 1.0


def _consume_task_result(task: asyncio.Task[object]) -> None:
    """取走后台任务终态，避免取消/失败路径产生 "exception was never retrieved" 噪音。"""

    with contextlib.suppress(asyncio.CancelledError, Exception):
        task.result()


async def _cancel_graph_task(task: asyncio.Task[object] | None) -> None:
    """取消流式图任务并带超时等待收口；超时也不阻塞锁释放。"""

    if task is None:
        return
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=_STREAM_CANCEL_TIMEOUT_S)
    if task in done:
        _consume_task_result(task)
        return
    LOGGER.warning(
        "Agent stream graph task did not stop within %.2fs after cancellation",
        _STREAM_CANCEL_TIMEOUT_S,
    )
    task.add_done_callback(_consume_task_result)


@dataclass(frozen=True)
class AskStreamEvent:
    """`ask_stream` 的事件单元：delta 为回答文本增量，done 携带完整 AgentAskResponse。

    失败不产出事件——按与 `ask` 相同的映射抛出 AgentError，由端点层统一转为 error 帧。
    """

    kind: Literal["delta", "done"]
    text: str = ""
    response: AgentAskResponse | None = None


@dataclass(frozen=True)
class _Prepared:
    """`ask` / `ask_stream` 共享前段的产出：图输入三件套加观测字段。"""

    history_truncated: bool
    mcp_tool_count: int
    plan_context: PlanContext
    tools: ToolRegistry
    resolved: ResolvedPlanner
    rerank_tokens: int = 0


@dataclass
class _StreamDepth:
    """有界队列的可观测计数：峰值深度与「put 需等待」的次数。"""

    queue_max: int
    max_depth: int = 0
    backpressure_puts: int = 0

    def observe_put(self, current: int, limit: int) -> None:
        if current >= limit:
            self.backpressure_puts += 1

    def observe_depth(self, current: int) -> None:
        self.max_depth = max(self.max_depth, current)


def _map_agent_error(
    collector: AuditCollector,
    request: AgentAskRequest,
    exc: BaseException,
    deadline: Deadline,
) -> AgentError:
    """`ask` 与 `ask_stream` 共用的异常映射。

    修复前两条路径各有一份逐字复制的 8 分支映射，改一处漏一处就会让同步与流式的错误码、
    审计事件分叉。这里返回一个 AgentError，由调用方 `raise ... from exc` 保持因果链。
    """
    if isinstance(exc, (DeadlineExceeded, RetrievalDeadlineExceeded)):
        collector.add(
            "AGENT_DEADLINE_EXCEEDED",
            "agent_service",
            severity="ERROR",
            errorCode=AGT_UPSTREAM_002,
        )
        return deadline_exceeded(audit_events=collector.events(), trace_id=request.trace_id)
    if isinstance(exc, PiiLeakError):
        _audit_pii_block(collector, exc.categories, exc.count)
        return pii_blocked(audit_events=collector.events(), trace_id=request.trace_id)
    model_kind, upstream_status = _find_model_error(exc)
    if model_kind is not None:
        collector.add(
            "AGENT_FAILED",
            "agent_service",
            severity="ERROR",
            errorCode=model_error_code(model_kind),
        )
        log_event(
            LOGGER,
            logging.ERROR,
            "Agent model call failed",
            step="agent",
            errorType=type(exc).__name__,
            modelErrorKind=model_kind,
            upstreamStatus=upstream_status,
        )
        return model_call_failed(model_kind, audit_events=collector.events(), trace_id=request.trace_id)
    if isinstance(exc, PlannerTimeout):
        expired = deadline.expired()
        collector.add(
            "AGENT_FAILED",
            "agent_service",
            severity="ERROR",
            errorCode=AGT_UPSTREAM_002 if expired else AGT_UPSTREAM_001,
        )
        error_factory = deadline_exceeded if expired else upstream_unavailable
        return error_factory(audit_events=collector.events(), trace_id=request.trace_id)
    if isinstance(
        exc, (PlannerUnavailable, PlannerProtocolError, RetrievalUnavailable, BudgetError, CheckpointBusyError)
    ):
        collector.add(
            "AGENT_FAILED",
            "agent_service",
            severity="ERROR",
            errorCode=AGT_UPSTREAM_001,
        )
        log_event(LOGGER, logging.ERROR, "Agent upstream failed", step="agent", errorType=type(exc).__name__)
        return upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id)
    collector.add(
        "AGENT_FAILED",
        "agent_service",
        severity="ERROR",
        errorCode=AGT_INTERNAL_001,
    )
    log_event(LOGGER, logging.ERROR, "Agent execution failed", step="agent", errorType=type(exc).__name__)
    return internal_error(audit_events=collector.events(), trace_id=request.trace_id)


def _find_model_error(exc: BaseException) -> tuple[str | None, int | None]:
    """Walk the exception chain for a classified upstream model failure.

    Only the stable kind and status leave this helper; upstream response bodies are never
    carried on the exception attributes and never logged.
    """

    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = getattr(current, "upstream_error_kind", None)
        if isinstance(kind, str) and kind in MODEL_ERROR_KINDS:
            status = getattr(current, "upstream_status", None)
            return kind, status if isinstance(status, int) and not isinstance(status, bool) else None
        current = current.__cause__ or current.__context__
    return None, None


async def _aclose_if_present(resource: object) -> None:
    closer = getattr(resource, "aclose", None)
    if closer is None:
        return
    result = closer()
    if inspect.isawaitable(result):
        await result


def _approval_predicate(settings: Settings):
    """高风险工具谓词：精确名或前缀通配（如 mcp__*）；未开启审批时返回 None。"""
    if not settings.tool_approval_enabled:
        return None
    entries = [e.strip() for e in settings.high_risk_tools.split(",") if e.strip()]

    def check(name: str) -> bool:
        return name in entries or any(e.endswith("*") and name.startswith(e[:-1]) for e in entries)

    return check


def _citation_page_no(metadata: dict[str, object] | None) -> int | None:
    raw = (metadata or {}).get("page_no")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    return None


def _citation_location(metadata: dict[str, object] | None) -> str | None:
    data = metadata or {}
    for key in ("location", "section", "heading"):
        raw = data.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:200]
    page_no = _citation_page_no(data)
    if page_no is not None:
        return f"第 {page_no} 页"
    return None


class AgentAskService:
    def __init__(
        self,
        settings: Settings,
        budget: BudgetStore,
        kill_switch: KillSwitch,
        retrieval: RetrievalService,
        planner: Planner,
        tools: ToolRegistry,
        *,
        tracer: Tracer | None = None,
        clock: Callable[[], datetime] | None = None,
        experiment: ExperimentBudgetStore | None = None,
        mcp: McpToolProvider | None = None,
        web: WebToolset | None = None,
        rate_limiter: ToolRateLimiter | None = None,
        metrics: ToolMetrics | None = None,
        business: BusinessMetrics | None = None,
        pg_provider: PgConnectionProvider | None = None,
        planner_resolver: PlannerResolver | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        redis: Redis | None = None,
        memory: MemoryStore | None = None,
        graph_factories: dict[str, Callable[..., GraphPort]] | None = None,
    ) -> None:
        self._settings = settings
        # 图臂工厂：baseline 内置构造；agentic/langchain 由上层注入。
        # 单独存放、默认空字典——不注入时行为与改造前完全一致。
        self._graph_factories = graph_factories or {}
        self._budget = budget
        self._kill_switch = kill_switch
        self._retrieval = retrieval
        self._planner = planner
        self._planner_resolver = planner_resolver
        self._tools = tools
        self._tracer = tracer or trace.get_tracer("docqa_ai")
        self._clock = clock or (lambda: datetime.now(UTC))
        self._experiment = experiment
        self._mcp = mcp
        self._web = web
        self._rate_limiter = rate_limiter
        self._metrics = metrics
        self._business = business
        self._pg_provider = pg_provider
        self._checkpointer = checkpointer
        self._redis = redis
        self._memory = memory

    @property
    def pg_provider(self) -> PgConnectionProvider | None:
        """供 readiness 探针复用同一个连接池，不另开连接。"""
        return self._pg_provider

    @property
    def memory(self) -> MemoryStore | None:
        """供内部管理端点复用同一个 store；关闭时为 None，端点据此拒绝服务。"""
        return self._memory

    async def publish_experiment_limits(self) -> None:
        """启动时把实验额度上限发布到账本，供管理面回显。

        刻意 best-effort：Redis 不可用只让管理面的 `limitsKnown` 保持 false，
        不能让整个问答进程起不来——上限本身仍由配置在准入时强制执行，回显缺失不影响拦截。
        """

        if self._experiment is None:
            return
        try:
            await self._experiment.publish_limits()
        except BudgetError as exc:
            LOGGER.warning(
                "experiment budget limits were not published: error=%s",
                type(exc).__name__,
            )

    async def prewarm_tools(self) -> None:
        """lifespan 预热一次：首个请求不必承担第三方发现延迟。"""

        if self._mcp is not None:
            await self._mcp.tools(force=True)

    async def aclose(self) -> None:
        if self._mcp is not None:
            await self._mcp.aclose()
        if self._web is not None:
            await self._web.aclose()
        # 共享 httpx client 与的连接池都在应用关闭时统一释放。
        await _aclose_if_present(self._planner)
        if self._planner_resolver is not None:
            # resolver 缓存的是界面连接构造的 planner；回退项就是上面那个，不重复关闭。
            await self._planner_resolver.aclose()
        await _aclose_if_present(self._retrieval)
        if self._pg_provider is not None:
            await self._pg_provider.aclose()
        if self._checkpointer is not None:
            await close_checkpointer(self._checkpointer)
        if self._memory is not None:
            await close_memory_store(self._memory)

    async def ask(self, request: AgentAskRequest, *, deadline: Deadline | None = None) -> AgentAskResponse:
        started = time.monotonic()
        deadline = deadline or Deadline(request.deadline_ms)
        collector = AuditCollector(clock=self._clock)
        try:
            prepared = await self._prepare(request, deadline, collector, started)
            if isinstance(prepared, AgentAskResponse):
                return prepared
            async with self._checkpoint_guard(request, deadline):
                decision = await self._checkpoint_decision(request, prepared, collector, started)
                if isinstance(decision, AgentAskResponse):
                    return decision
                thread_id, resume = decision
                if request.resume_approved is not None and not resume:
                    raise CheckpointBusyError("approval resume requires a resumable checkpoint")
                resume_value = (
                    {"approved": request.resume_approved} if resume and request.resume_approved is not None else None
                )
                port = self._build_graph(request, deadline, prepared)
                with self._tracer.start_as_current_span("agent.graph") as span:
                    span.set_attribute("tenant.id", str(request.tenant_id))
                    span.set_attribute("agent.rounds_limit", request.max_rounds)
                    span.set_attribute("agent.tools_allowed", len(prepared.plan_context.allowed_tools))
                    span.set_attribute("agent.mcp_tools", prepared.mcp_tool_count)
                    result = await port.run(
                        GraphInput(
                            question=prepared.plan_context.question,
                            plan_context=prepared.plan_context,
                            thread_id=thread_id,
                            resume=resume,
                            resume_value=resume_value,
                        )
                    )
                    span.set_attribute("agent.budget_exhausted", result.budget_exhausted)
                if thread_id is not None and not result.pending_approval:
                    # checkpoint 是崩溃恢复态而不是历史：终态完成即删，下一问永远从头开始。
                    # 审批挂起态保留 thread，等 ask:resume 续跑。
                    await self._checkpointer.adelete_thread(thread_id)
            final_snapshot = await self._budget.snapshot(request.trace_id)
            return self._build_response(
                request,
                result,
                final_snapshot,
                prepared.plan_context.context_blocks,
                prepared.history_truncated,
                collector,
                started,
                model=prepared.resolved.model,
                rerank_tokens=prepared.rerank_tokens + result.rerank_tokens,
            )
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一映射到脱敏 ProblemDetail
            raise _map_agent_error(collector, request, exc, deadline) from exc

    async def _prepare(
        self,
        request: AgentAskRequest,
        deadline: Deadline,
        collector: AuditCollector,
        started: float,
    ) -> _Prepared | AgentAskResponse:
        """`ask` 与 `ask_stream` 共享的治理前段：校验 / Kill Switch / 账本 /
        实验额度预检 / 检索 / 上下文装配 / MCP 发现。返回值是图输入；实验额度用尽时
        直接返回软降级响应（与同步路径同一 _build_response，零外呼零 delta）。"""
        with self._tracer.start_as_current_span("agent.validate"):
            question = self._validate_request_pii(request, collector)
        if await self._kill_switch.is_active(request.tenant_id):
            collector.add(
                "AGENT_KILL_SWITCH",
                "agent_service",
                severity="WARN",
                errorCode=AGT_UPSTREAM_003,
            )
            raise kill_switch_open(audit_events=collector.events(), trace_id=request.trace_id)
        if self._memory is not None:
            fact = memory_command_fact(question)
            if fact is not None:
                # 显式记忆指令：零外呼零检索，固定确认走同一 _build_response（既有审计键）。
                return await self._remember(request, fact, collector, started)
        # 解析提前到预算之前：软降级路径也要报同一个模型身份，不能两条路径各说一套。
        resolved = await self._resolve_planner(request)
        try:
            budget_snapshot = await self._budget.snapshot(request.trace_id)
        except BudgetError as exc:
            collector.add(
                "BUDGET_STATE_MISSING",
                "agent_service",
                severity="ERROR",
                errorCode=AGT_UPSTREAM_001,
            )
            log_event(
                LOGGER,
                logging.ERROR,
                "Budget snapshot unavailable",
                step="budget",
                errorType=type(exc).__name__,
            )
            raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
        history, history_truncated = self._truncate_history(request)
        if self._experiment is not None:
            gate = await self._experiment.snapshot()
            if gate.calls_used >= gate.call_limit or gate.tokens_used >= gate.token_limit:
                # ②：额度用尽即在检索前软降级，形态与图内的 `_budget_stop` 逐字段相同——
                # 零外呼、零引用、零新错误码，也不新增审计事件类型（Java 白名单不动）。
                # 账本读不到时不软降级：让 BudgetError 走既有 503 分支，宁可少花也不裸奔。
                log_event(
                    LOGGER,
                    logging.WARNING,
                    "Experiment budget exhausted before retrieval",
                    step="budget",
                    operation="experiment.snapshot",
                    status="degraded",
                    budgetStatus="BUDGET_EXHAUSTED",
                )
                return self._build_response(
                    request,
                    GraphOutput(
                        answer=BUDGET_FALLBACK_ANSWER,
                        citation_indexes=(),
                        token_in=0,
                        token_out=0,
                        budget_exhausted=True,
                        tool_executions=(),
                    ),
                    budget_snapshot,
                    (),
                    history_truncated,
                    collector,
                    started,
                    model=resolved.model,
                )
        retrieved = await self._retrieve(question, request, deadline, collector)
        memory_notes: tuple[str, ...] = ()
        if self._memory is not None:
            try:
                memory_notes = await self._memory.recall(
                    request.tenant_id,
                    request.user_id,
                    query=question,
                    min_relevance=self._settings.memory_min_relevance,
                    limit=self._settings.memory_recall_limit,
                    max_chars=self._settings.memory_max_chars,
                )
            except Exception as exc:
                # 记忆读失败不静默降级：与检索失败同形，走既有 upstream_unavailable 映射。
                collector.add(
                    "AGENT_FAILED",
                    "agent_service",
                    severity="ERROR",
                    errorCode=AGT_UPSTREAM_001,
                )
                raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
        blocks = self._context_blocks(retrieved, request, history, memory_notes)
        allowed_tools = tuple(request.deduplicated_tools())
        # 三层交集的第三层：注册表里只放「启动允许表 ∩ 实际发现」，
        # 第二层（请求 allowedTools）由 graph 的同一处校验兜住。发现失败只让工具消失，不阻断问答。
        tools = self._tools
        mcp_tool_count = 0
        if self._mcp is not None and any(name.startswith("mcp__") for name in allowed_tools):
            discovered = await self._mcp.tools()
            mcp_tool_count = len(discovered)
            if discovered:
                tools = self._tools.extended(discovered)
        plan_context = PlanContext(
            question=question,
            history=history,
            context_blocks=blocks,
            observations=(),
            allowed_tools=allowed_tools,
            round_number=1,
            max_rounds=request.max_rounds,
            max_output_tokens=self._max_output_tokens(budget_snapshot),
            model=resolved.model,
            tool_specs=tools.specs(allowed_tools),
            memory_notes=memory_notes,
        )
        return _Prepared(
            history_truncated=history_truncated,
            mcp_tool_count=mcp_tool_count,
            plan_context=plan_context,
            tools=tools,
            resolved=resolved,
            rerank_tokens=retrieved.rerank_tokens,
        )

    async def _remember(
        self,
        request: AgentAskRequest,
        fact: str,
        collector: AuditCollector,
        started: float,
    ) -> AgentAskResponse:
        """显式记忆指令的落库与固定确认：零外呼、零检索、零新审计键。

        事实再按 v2 掩码复检：v1 客户端只承诺遮三类，银行卡这类残留在这里拒写（硬拦），
        绝不把未脱敏文本写进长期存储。确认响应复用 _build_response，形态与软降级一致。
        """

        assert self._memory is not None
        check = mask_text(fact)
        if check.count:
            self._audit_pii_block(collector, check.categories, check.count)
            raise pii_blocked(audit_events=collector.events(), trace_id=request.trace_id)
        text = check.masked.strip()
        # 写入前的内容评审：与检索片段同一套确定性注入检测，命中则不落库、不回显命中原文。
        injection_hits = detect_injection(text) if text else ()
        if injection_hits:
            log_event(
                LOGGER,
                logging.WARNING,
                "Memory write rejected by content review",
                step="memory",
                operation="remember",
                injectionCategories=",".join(sorted({hit.category for hit in injection_hits})),
                status="rejected",
            )
            text = ""
        try:
            budget_snapshot = await self._budget.snapshot(request.trace_id)
        except BudgetError as exc:
            # _prepare 同一语义：预算 hash 读不到 ⇒ BUDGET_STATE_MISSING 503，不静默放行。
            collector.add(
                "BUDGET_STATE_MISSING",
                "agent_service",
                severity="ERROR",
                errorCode=AGT_UPSTREAM_001,
            )
            raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
        if text:
            try:
                await self._memory.remember(request.tenant_id, request.user_id, text)
            except Exception as exc:
                collector.add(
                    "AGENT_FAILED",
                    "agent_service",
                    severity="ERROR",
                    errorCode=AGT_UPSTREAM_001,
                )
                raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
        if injection_hits:
            answer = _MEMORY_REJECTED
        else:
            answer = _MEMORY_ACK if text else _MEMORY_EMPTY
        return self._build_response(
            request,
            GraphOutput(
                answer=answer,
                citation_indexes=(),
                token_in=0,
                token_out=0,
                budget_exhausted=False,
                tool_executions=(),
                synthetic=True,
            ),
            budget_snapshot,
            (),
            False,
            collector,
            started,
            # 本路径没有解析界面连接也没有外呼：审计报启动期 planner 的身份，不虚构模型。
            model=getattr(self._planner, "model", self._settings.llm_model),
        )

    async def _resolve_planner(self, request: AgentAskRequest) -> ResolvedPlanner:
        """每请求解析一次：有界面连接就用它，没有就用启动期按 env 构造的那个。

        解析结果同时决定图用哪个 planner 与审计报哪个模型，两者不会各说一套。
        """
        if self._planner_resolver is None:
            return ResolvedPlanner(
                planner=self._planner,
                model=getattr(self._planner, "model", self._settings.llm_model),
                provider=self._settings.llm_provider,
                base_url=self._settings.llm_base_url,
                api_key=self._settings.llm_api_key.get_secret_value(),
            )
        return await self._planner_resolver.resolve(request.tenant_id)

    def _build_graph(
        self,
        request: AgentAskRequest,
        deadline: Deadline,
        prepared: _Prepared,
        *,
        answer_sink: Callable[[str], None] | Callable[[str], Awaitable[None]] | None = None,
    ) -> GraphPort:
        """按 `agent_graph_mode` 构造图端口。

        - baseline：内置 `AgentGraph` → `BaselineAdapter`，构造参数与改造前逐字一致。
        - agentic / langchain：查注入的 factory；缺失则以 `ValueError` fail-fast，
          绝不静默退回 baseline（否则 mode 开关形同虚设、评测口径不可信）。
        """
        mode = self._settings.agent_graph_mode
        if mode == "baseline":
            graph = AgentGraph(
                prepared.resolved.planner,
                prepared.tools,
                self._budget,
                deadline,
                request.trace_id,
                max_output_tokens=prepared.plan_context.max_output_tokens,
                planner_name=prepared.resolved.provider,
                scopes=tuple(request.document_scopes),
                retrieval=self._retrieval,
                tracer=self._tracer,
                experiment=self._experiment,
                max_observation_chars=self._settings.max_observation_chars,
                user_id=str(request.user_id),
                rate_limiter=self._rate_limiter,
                metrics=self._metrics,
                business=self._business,
                answer_sink=answer_sink,
                tenant_id=request.tenant_id,
                checkpointer=self._checkpointer,
                approval_check=_approval_predicate(self._settings),
                max_citations=self._settings.max_citations,
            )
            return BaselineAdapter(graph)
        factory = self._graph_factories.get(mode)
        if factory is None:
            raise ValueError(
                f"agent_graph_mode='{mode}' 需要注入对应 factory，但未提供；"
                "请在 lifespan 装配 agentic/langchain 组件后再启用该模式"
            )
        return factory(
            request=request,
            deadline=deadline,
            prepared=prepared,
            settings=self._settings,
            retrieval=self._retrieval,
            checkpointer=self._checkpointer,
            answer_sink=answer_sink,
            budget=self._budget,
            tracer=self._tracer,
            experiment=self._experiment,
        )

    @asynccontextmanager
    async def _checkpoint_guard(self, request: AgentAskRequest, deadline: Deadline) -> AsyncIterator[None]:
        """同一会话的 checkpoint 续跑单飞锁（SET NX，TTL=deadline）。

        被占用或 Redis 不可达都抛 CheckpointBusyError，走既有 upstream_unavailable 映射：
        两个请求同时重入同一个 thread 会重复执行工具、重复花费，宁可拒绝也不并发续跑。
        """

        if self._checkpointer is None:
            yield
            return
        if self._redis is None:
            raise CheckpointBusyError("checkpoint single-flight lock requires a redis client")
        key = f"agent:ckpt:{request.tenant_id}:{request.conversation_id}"
        try:
            acquired = await self._redis.set(key, request.trace_id, nx=True, px=max(1, deadline.remaining_ms()))
        except RedisError as exc:
            raise CheckpointBusyError("checkpoint lock unavailable") from exc
        if not acquired:
            raise CheckpointBusyError("checkpoint lock is held by another request")
        try:
            yield
        finally:
            await self._release_checkpoint_lock(key, request.trace_id)

    async def _release_checkpoint_lock(self, key: str, trace_id: str) -> None:
        # 只删自己持有的锁：TTL 到期后锁可能已属于下一个请求，无条件 DEL 会误释放。
        if self._redis is None:
            return
        try:
            pipe = self._redis.pipeline()
            try:
                await pipe.watch(key)
                if await pipe.get(key) == trace_id:
                    pipe.multi()
                    pipe.delete(key)
                    await pipe.execute()
                else:
                    await pipe.unwatch()
            finally:
                await pipe.reset()
        except RedisError:
            # 锁自带 TTL=deadline，释放失败最坏延迟到过期收敛，不影响预算硬停。
            LOGGER.warning("Checkpoint lock release failed: key=%s", key)

    async def _checkpoint_decision(
        self,
        request: AgentAskRequest,
        prepared: _Prepared,
        collector: AuditCollector,
        started: float,
    ) -> tuple[str | None, bool] | AgentAskResponse:
        """续跑判定：checkpoint 非空、未终态、问题指纹一致才 resume；否则删旧 thread 新跑。

        返回值是 (thread_id, resume)；持久化用量已触顶时直接返回与 `_budget_stop`
        同形态的零外呼响应，不再给 LLM 花一分钱。
        """

        if self._checkpointer is None:
            return None, False
        thread_id = f"{request.tenant_id}:{request.conversation_id}"
        checkpoint_tuple = await self._checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
        values = dict(checkpoint_tuple.checkpoint.get("channel_values", {})) if checkpoint_tuple is not None else {}
        resumable = (
            bool(values)
            and not values.get("terminal", False)
            and values.get("question_fingerprint") == question_fingerprint(prepared.plan_context.question)
        )
        if values and not resumable:
            await self._checkpointer.adelete_thread(thread_id)
        if not resumable:
            return thread_id, False
        spent = int(values.get("token_in", 0)) + int(values.get("token_out", 0))
        if spent >= request.token_budget or int(values.get("round_number", 0)) >= request.max_rounds:
            log_event(
                LOGGER,
                logging.WARNING,
                "Checkpoint resume stopped by persisted budget",
                step="checkpoint",
                status="degraded",
                budgetStatus="BUDGET_EXHAUSTED",
            )
            try:
                budget_snapshot = await self._budget.snapshot(request.trace_id)
            except BudgetError as exc:
                # _prepare 同一语义：预算 hash TTL 过期 ⇒ BUDGET_STATE_MISSING 503，不静默超花。
                collector.add(
                    "BUDGET_STATE_MISSING",
                    "agent_service",
                    severity="ERROR",
                    errorCode=AGT_UPSTREAM_001,
                )
                raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
            await self._checkpointer.adelete_thread(thread_id)
            return self._build_response(
                request,
                GraphOutput(
                    answer=BUDGET_FALLBACK_ANSWER,
                    citation_indexes=(),
                    token_in=0,
                    token_out=0,
                    budget_exhausted=True,
                    tool_executions=(),
                ),
                budget_snapshot,
                (),
                prepared.history_truncated,
                collector,
                started,
                model=prepared.resolved.model,
            )
        return thread_id, True

    async def ask_stream(
        self,
        request: AgentAskRequest,
        *,
        deadline: Deadline | None = None,
    ) -> AsyncIterator[AskStreamEvent]:
        """流式问答：与 `ask` 共享全部治理前段与异常映射，仅终答产出分叉。

        事件序列：delta* → done（载荷为完整 AgentAskResponse，auditEvents 与同步路径
        逐事件一致）。失败不产出事件——按与 `ask` 相同的映射抛出 AgentError（携带完整
        审计事件与错误码），由端点层统一转为 error 帧；客户端断开时取消图任务，
        上游 LLM 流随之取消，reserve 不退还。
        """
        started = time.monotonic()
        deadline = deadline or Deadline(request.deadline_ms)
        collector = AuditCollector(clock=self._clock)
        # 有界队列 + 背压。慢消费者时 sink 的 await put 反压到 astream 读取；
        # 无界 put_nowait 会在客户端断连后继续把整段答案堆进内存。
        queue_max = self._settings.stream_queue_size
        queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue(maxsize=queue_max)
        depth = _StreamDepth(queue_max)
        masker = StreamPiiMasker()
        graph_task: asyncio.Task[GraphOutput] | None = None
        try:
            prepared = await self._prepare(request, deadline, collector, started)
            if isinstance(prepared, AgentAskResponse):
                yield AskStreamEvent(kind="done", response=prepared)
                return

            async with self._checkpoint_guard(request, deadline):
                decision = await self._checkpoint_decision(request, prepared, collector, started)
                if isinstance(decision, AgentAskResponse):
                    yield AskStreamEvent(kind="done", response=decision)
                    return
                thread_id, resume = decision
                if request.resume_approved is not None and not resume:
                    raise CheckpointBusyError("approval resume requires a resumable checkpoint")
                resume_value = (
                    {"approved": request.resume_approved} if resume and request.resume_approved is not None else None
                )

                async def put(kind: str, payload: object) -> None:
                    depth.observe_put(queue.qsize(), queue.maxsize)
                    await queue.put((kind, payload))
                    depth.observe_depth(queue.qsize())

                async def sink(text: str) -> None:
                    # 跨 delta 脱敏。每片独立 mask_text 会漏掉被切开手机号/邮箱/证件号；
                    # 已发内容不可撤回，所以只发射「确定不会再与后续字符组成敏感串」的前缀。
                    safe = masker.feed(text)
                    if safe:
                        await put("delta", safe)

                port = self._build_graph(request, deadline, prepared, answer_sink=sink)

                async def runner() -> GraphOutput:
                    cancelled = False
                    try:
                        with self._tracer.start_as_current_span("agent.graph") as span:
                            span.set_attribute("tenant.id", str(request.tenant_id))
                            span.set_attribute("agent.rounds_limit", request.max_rounds)
                            span.set_attribute("agent.tools_allowed", len(prepared.plan_context.allowed_tools))
                            span.set_attribute("agent.mcp_tools", prepared.mcp_tool_count)
                            result = await port.run(
                                GraphInput(
                                    question=prepared.plan_context.question,
                                    plan_context=prepared.plan_context,
                                    thread_id=thread_id,
                                    resume=resume,
                                    resume_value=resume_value,
                                )
                            )
                            span.set_attribute("agent.budget_exhausted", result.budget_exhausted)
                            return result
                    except asyncio.CancelledError:
                        cancelled = True
                        raise
                    finally:
                        if cancelled:
                            # 消费者已离开：绝不能在可能已满的队列上阻塞写入，否则
                            # CancelledError 无法收口，检查点锁和指标记录永远执行不到。
                            try:
                                queue.put_nowait(("end", None))
                                depth.observe_depth(queue.qsize())
                            except asyncio.QueueFull:
                                pass
                        else:
                            # 正常结束/上游失败仍需投递结束信号；消费者还在，背压会自行解除。
                            with contextlib.suppress(asyncio.CancelledError):
                                await put("end", None)

                graph_task = asyncio.create_task(runner())
                while True:
                    kind, payload = await queue.get()
                    if kind == "end":
                        break
                    yield AskStreamEvent(kind="delta", text=str(payload))
                # 图已停止产出：尾部不再有后续字符，终局脱敏后发最后一片。
                tail = masker.flush()
                if tail:
                    yield AskStreamEvent(kind="delta", text=tail)
                result = await graph_task
                if thread_id is not None and not result.pending_approval:
                    # 与同步路径同一语义：终态完成即删恢复态，不留历史；审批挂起保留。
                    await self._checkpointer.adelete_thread(thread_id)
            final_snapshot = await self._budget.snapshot(request.trace_id)
            response = self._build_response(
                request,
                result,
                final_snapshot,
                prepared.plan_context.context_blocks,
                prepared.history_truncated,
                collector,
                started,
                model=prepared.resolved.model,
                rerank_tokens=prepared.rerank_tokens + result.rerank_tokens,
            )
            yield AskStreamEvent(kind="done", response=response)
        except asyncio.CancelledError:
            # C-8：取消后带超时 await 收口，否则取消点抛出的异常会变成
            # "exception was never retrieved" 噪音，且幽灵任务继续占用事件循环；
            # 超时上限保证 finally 里的检查点锁释放一定会执行。
            await _cancel_graph_task(graph_task)
            raise
        except GeneratorExit:
            await _cancel_graph_task(graph_task)
            raise
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001 - 与同步路径共用同一映射
            raise _map_agent_error(collector, request, exc, deadline) from exc
        finally:
            # 队列深度与背压次数是可观测性证据：有界队列不能只是「改了个数字」。
            log_event(
                LOGGER,
                logging.DEBUG,
                "Agent stream closed",
                step="stream",
                queueMax=queue_max,
                queueMaxDepth=depth.max_depth,
                backpressurePuts=depth.backpressure_puts,
                piiMaskedInStream=masker.masked_count,
                streamPendingChars=masker.pending_chars,
            )

    def _validate_request_pii(self, request: AgentAskRequest, collector: AuditCollector) -> str:
        # 复检 Java 第一层结果必须按请求声明的契约版本：v1 客户端只承诺遮三类，
        # 用 v2 规则去复检会把未遮的银行卡误判成「Java 漏脱敏」而 422。
        declared = request.pii_masking_version
        original = mask_text(request.question, version=declared)
        masked_question = mask_text(request.pii_masked_question, version=declared)
        if original.count:
            collector.add(
                "PII_DIFFERENTIAL_CHECK",
                "agent_service",
                severity="INFO",
                piiCategories=list(original.categories),
                piiCount=original.count,
                maskingVersion=PII_VERSION,
            )
        if masked_question.count:
            self._audit_pii_block(collector, masked_question.categories, masked_question.count)
            raise pii_blocked(audit_events=collector.events(), trace_id=request.trace_id)
        for message in request.history:
            check = mask_text(message.pii_masked_content, version=declared)
            if message.role == "USER" and check.count:
                self._audit_pii_block(collector, check.categories, check.count)
                raise pii_blocked(audit_events=collector.events(), trace_id=request.trace_id)
            if message.role == "ASSISTANT" and check.count:
                collector.add(
                    "PII_MASKED_IN_HISTORY",
                    "agent_service",
                    severity="WARN",
                    piiCategories=list(check.categories),
                    piiCount=check.count,
                    maskingVersion=PII_VERSION,
                )
        return masked_question.masked

    def _truncate_history(self, request: AgentAskRequest) -> tuple[tuple[tuple[str, str], ...], bool]:
        remaining = self._settings.history_max_tokens
        kept: list[tuple[str, str]] = []
        truncated = False
        for message in reversed(request.history):
            content = mask_text(message.pii_masked_content).masked
            cost = estimate_tokens(content)
            if cost > remaining:
                truncated = True
                break
            kept.append((message.role, content))
            remaining -= cost
        return tuple(reversed(kept)), truncated

    async def _retrieve(
        self,
        question: str,
        request: AgentAskRequest,
        deadline: Deadline,
        collector: AuditCollector,
    ) -> RetrievalResult:
        retrieve_started = time.monotonic()
        try:
            result = await self._retrieval.retrieve(
                question,
                request.document_scopes,
                deadline=deadline,
                tenant_id=request.tenant_id,
            )
        except RetrievalDeadlineExceeded:
            raise
        except RetrievalUnavailable as exc:
            collector.add(
                "RETRIEVAL_FAILED",
                "agent_service",
                severity="ERROR",
                errorCode=AGT_UPSTREAM_001,
            )
            raise upstream_unavailable(audit_events=collector.events(), trace_id=request.trace_id) from exc
        duration_ms = int((time.monotonic() - retrieve_started) * 1000)
        collector.add(
            "RAG_RETRIEVED",
            "agent_service",
            severity="WARN" if (result.lexical_fallback or result.rerank_fallback) else "INFO",
            chunkCount=len(result.chunks),
            topScore=result.top_score,
            durationMs=duration_ms,
        )
        if result.masked_chunks:
            collector.add(
                "PII_MASKED_IN_RETRIEVAL",
                "agent_service",
                severity="WARN",
                piiCategories=list(result.pii_categories),
                piiCount=result.masked_chunks,
                maskingVersion=PII_VERSION,
            )
        return result

    def _context_blocks(
        self,
        retrieved: RetrievalResult,
        request: AgentAskRequest,
        history: tuple[tuple[str, str], ...],
        memory_notes: tuple[str, ...] = (),
    ) -> tuple[ContextBlock, ...]:
        scopes = {scope.document_id for scope in request.document_scopes}
        blocks = [
            ContextBlock(
                index=chunk.index,
                document_id=chunk.document_id,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                score=chunk.score,
                confidence=chunk.confidence,
                page_no=_citation_page_no(chunk.metadata),
                location=_citation_location(chunk.metadata),
            )
            for chunk in retrieved.chunks
            if chunk.document_id in scopes
        ]
        question_size = len(mask_text(request.pii_masked_question).masked)
        history_size = sum(len(content) for _, content in history)
        memory_size = sum(len(note) for note in memory_notes)
        while blocks:
            size = question_size + history_size + memory_size + sum(len(block.content) for block in blocks)
            if size <= self._settings.max_prompt_chars:
                break
            blocks.pop()
        return tuple(blocks)

    def _max_output_tokens(self, snapshot: BudgetSnapshot) -> int:
        remaining = max(0, snapshot.token_budget - snapshot.tokens_used)
        return max(16, min(self._settings.llm_max_output_tokens, remaining))

    def _build_response(
        self,
        request: AgentAskRequest,
        result: GraphOutput,
        snapshot: BudgetSnapshot,
        blocks: tuple[ContextBlock, ...],
        history_truncated: bool,
        collector: AuditCollector,
        started: float,
        *,
        model: str,
        rerank_tokens: int = 0,
    ) -> AgentAskResponse:
        """响应装配已拆至 agent/response.py（引用筛选/置信度/拒答语义），此处只注入 settings/clock."""
        return build_agent_response(
            request=request,
            result=result,
            snapshot=snapshot,
            blocks=blocks,
            history_truncated=history_truncated,
            collector=collector,
            started=started,
            model=model,
            settings=self._settings,
            clock=self._clock,
            rerank_tokens=rerank_tokens,
        )

    @staticmethod
    def _audit_pii_block(collector: AuditCollector, categories: tuple[str, ...], count: int) -> None:
        _audit_pii_block(collector, categories, count)
