"""AgentAskResponse 组装（从 agent/service.py 拆出）：引用筛选、置信度、拒答语义与审计事件。

纯装配逻辑，不发起任何外呼：输入是图输出、预算快照、上下文块与审计收集器，
输出是协议响应。抽成独立模块后 `AgentAskService` 只保留编排（准备 → 图执行 → 流式），
本文件的拒答/置信度语义可单独审阅与单测。

关键口径（与审计报告一致）：
- ``：置信度取被引用块的**证据置信度**（向量相似度或词法覆盖/名次模型），
  不要求仅词法命中的正确证据靠 `score=0.0` 被判低置信；
- ``：`AGENT_COMPLETED.topScore` 取 `max(block.score)`，与 `RetrievalResult.top_score` 同口径；
- 拒答是行为而不是标签：证据不足时清空引用、改用固定拒答文案，不再照常返回答案。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal

from docqa_ai.agent.graph_port import GraphOutput
from docqa_ai.config import Settings
from docqa_ai.governance.audit import AuditCollector, ensure_at_least_one
from docqa_ai.governance.budget import BudgetSnapshot
from docqa_ai.governance.injection import (
    INJECTION_CATEGORIES,
    SnippetScan,
    is_strong_overlap,
    scan_snippets,
)
from docqa_ai.logging_setup import log_event
from docqa_ai.pii.masker import VERSION as PII_VERSION
from docqa_ai.pii.masker import mask_text
from docqa_ai.protocol.errors import AGT_UPSTREAM_001, pii_blocked
from docqa_ai.protocol.models import (
    PROTOCOL_VERSION,
    AgentAskRequest,
    AgentAskResponse,
    Citation,
    ContentWarning,
    PendingApproval,
)
from docqa_ai.providers.planner import ContextBlock

LOGGER = logging.getLogger(__name__)

INSUFFICIENT_ANSWER = "未能根据已授权资料生成可靠回答，请补充资料或缩小问题范围。"
MAX_ANSWER = 8000
INJECTION_WARNING_MESSAGE = "引用的文档片段中检测到疑似指令性内容，回答可能受文档内容影响，请核对来源片段。"
INJECTION_STRONG_WARNING_MESSAGE = "回答内容与引用的可疑片段高度重合，回答可能受文档内容影响，请核对来源片段与原文。"


def _scan_context(blocks: tuple[ContextBlock, ...], collector: AuditCollector) -> Mapping[int, SnippetScan]:
    """Scan every snippet entering the model context; log/audit only indexes and categories."""

    scans = scan_snippets([(block.index, block.content) for block in blocks])
    if not scans:
        return {}
    flagged_indexes = [scan.index for scan in scans]
    categories = sorted({category for scan in scans for category in scan.categories})
    log_event(
        LOGGER,
        logging.WARNING,
        "Instruction-like content detected in retrieved context",
        step="governance",
        operation="prompt_injection_scan",
        status="detected",
        flaggedChunkIndexes=flagged_indexes,
        injectionCategories=categories,
        chunkCount=len(flagged_indexes),
    )
    collector.add(
        "CONTEXT_INJECTION_DETECTED",
        "agent_service",
        severity="WARN",
        chunkCount=len(flagged_indexes),
    )
    return {scan.index: scan for scan in scans}


def _content_warnings(
    answer: str,
    citations: list[Citation],
    cited_blocks: list[ContextBlock],
    scans: Mapping[int, SnippetScan],
) -> list[ContentWarning]:
    """Build at most one advisory warning for cited snippets flagged by the scanner."""

    if not citations or not scans:
        return []
    flagged_positions: list[int] = []
    present: set[str] = set()
    strong = False
    for position, (block, _citation) in enumerate(zip(cited_blocks, citations, strict=True), start=1):
        scan = scans.get(block.index)
        if scan is None:
            continue
        flagged_positions.append(position)
        present.update(scan.categories)
        if not strong and is_strong_overlap(answer, block.content, scan.hits):
            strong = True
    if not flagged_positions:
        return []
    categories = [category for category in INJECTION_CATEGORIES if category in present]
    level: Literal["WARN", "STRONG"] = "STRONG" if strong else "WARN"
    return [
        ContentWarning(
            level=level,
            citation_indexes=flagged_positions,
            categories=categories,  # type: ignore[arg-type]
            message=INJECTION_STRONG_WARNING_MESSAGE if strong else INJECTION_WARNING_MESSAGE,
        )
    ]


def audit_pii_block(collector: AuditCollector, categories: tuple[str, ...], count: int) -> None:
    collector.add(
        "PII_LEAK_BLOCKED",
        "agent_service",
        severity="ERROR",
        piiCategories=list(categories),
        piiCount=count,
        maskingVersion=PII_VERSION,
    )


def build_agent_response(
    *,
    request: AgentAskRequest,
    result: GraphOutput,
    snapshot: BudgetSnapshot,
    blocks: tuple[ContextBlock, ...],
    history_truncated: bool,
    collector: AuditCollector,
    started: float,
    model: str,
    settings: Settings,
    clock: Callable[[], datetime],
    rerank_tokens: int = 0,
) -> AgentAskResponse:
    scopes = {scope.document_id for scope in request.document_scopes}
    block_map = {block.index: block for block in blocks}
    scans = _scan_context(blocks, collector)
    citations: list[Citation] = []
    cited_blocks: list[ContextBlock] = []
    cited_scores: list[float] = []
    if not result.budget_exhausted:
        for index in result.citation_indexes:
            block = block_map.get(index)
            if block is None or block.document_id not in scopes:
                continue
            if any(
                citation.document_id == block.document_id and citation.chunk_index == block.chunk_index
                for citation in citations
            ):
                continue
            citations.append(
                Citation(
                    document_id=block.document_id,
                    chunk_index=block.chunk_index,
                    score=block.score,
                    snippet=block.content[:200],
                    page_no=block.page_no,
                    location=block.location,
                )
            )
            cited_blocks.append(block)
            # 置信度用证据置信度（向量相似度或词法覆盖/名次模型），
            # 不再要求仅词法命中的正确证据靠 score=0.0 被判低置信。
            cited_scores.append(block.confidence if block.confidence is not None else block.score)
    answer = result.answer.strip() or INSUFFICIENT_ANSWER
    if result.pending_approval:
        answer = "等待人工审批：工具调用已挂起，请在会话页批准或拒绝后继续。"
    output_check = mask_text(answer)
    if output_check.count:
        collector.add(
            "PII_MASKED_IN_OUTPUT",
            "agent_service",
            severity="WARN",
            piiCategories=list(output_check.categories),
            piiCount=output_check.count,
            maskingVersion=PII_VERSION,
        )
        answer = output_check.masked.strip() or INSUFFICIENT_ANSWER
    if mask_text(answer).count:
        audit_pii_block(collector, output_check.categories, output_check.count)
        raise pii_blocked(audit_events=collector.events(), trace_id=request.trace_id)
    answer = answer[: MAX_ANSWER - 1].strip() or INSUFFICIENT_ANSWER
    confidence = max(cited_scores) if cited_scores else 0.0
    confidence = max(0.0, min(1.0, confidence))
    budget_status: Literal["OK", "BUDGET_EXHAUSTED", "LOW_CONFIDENCE", "PENDING_APPROVAL"]
    clamped_tokens = min(max(0, snapshot.tokens_used), request.token_budget, snapshot.token_budget)
    clamped_tools = min(max(0, snapshot.tool_calls_made), request.max_tool_calls)
    clamped_rounds = min(max(0, snapshot.rounds_used), request.max_rounds)
    low_evidence = not citations or confidence < settings.low_confidence_threshold
    refused = False
    if result.pending_approval:
        budget_status = "PENDING_APPROVAL"
    elif result.budget_exhausted:
        budget_status = "BUDGET_EXHAUSTED"
    elif result.refused or (low_evidence and not result.synthetic and not result.tool_executions):
        # 拒答是行为而不是标签：证据不足时清空引用、改用固定拒答文案，不再照常返回答案。
        # 系统合成响应（记忆确认）与携带工具观测的 baseline 回答不参与低置信拒答。
        refused = True
        answer = result.answer.strip() if result.refused and result.answer.strip() else INSUFFICIENT_ANSWER
        citations = []
        cited_blocks = []
        budget_status = "LOW_CONFIDENCE"
    elif low_evidence:
        budget_status = "LOW_CONFIDENCE"
    else:
        budget_status = "OK"
    final_citations = citations[: settings.max_citations]
    content_warnings = _content_warnings(answer, final_citations, cited_blocks[: settings.max_citations], scans)
    for execution in result.tool_executions:
        collector.add(
            "TOOL_EXECUTED",
            "agent_graph",
            severity="INFO" if execution.success else "WARN",
            toolName=execution.tool_name,
            toolSource=execution.source,
        )
        if execution.masked_count:
            collector.add(
                "PII_MASKED_IN_TOOL",
                "agent_graph",
                severity="WARN",
                piiCategories=list(execution.pii_categories),
                piiCount=execution.masked_count,
                maskingVersion=PII_VERSION,
            )
    duration_ms = int((time.monotonic() - started) * 1000)
    completion_payload: dict[str, Any] = {
        "durationMs": duration_ms,
        "tokenCount": clamped_tokens,
        "chunkCount": len(blocks),
        "confidence": confidence,
        "budgetStatus": budget_status,
        "model": model,
        "historyTruncated": history_truncated,
    }
    if clamped_rounds:
        completion_payload["round"] = min(3, max(1, clamped_rounds))
    if blocks:
        # 与 RetrievalResult.top_score 同口径（重排后返回块的最大向量分），
        # 旧实现取 blocks[0].score，会在重排改变顺序时与 top_score 指标不一致。
        completion_payload["topScore"] = max(block.score for block in blocks)
    collector.add("AGENT_COMPLETED", "agent_service", **completion_payload)
    ensure_at_least_one(collector, AGT_UPSTREAM_001)
    return AgentAskResponse(
        protocol_version=PROTOCOL_VERSION,
        trace_id=request.trace_id,
        answer=answer,
        citations=final_citations,
        content_warnings=content_warnings,
        confidence=confidence,
        budget_status=budget_status,
        refused=refused,
        pending_approval=(PendingApproval(**result.pending_approval) if result.pending_approval else None),
        token_used=clamped_tokens,
        tool_calls_made=clamped_tools,
        rounds_used=clamped_rounds,
        rerank_tokens=max(0, rerank_tokens),
        audit_events=collector.events(),
        finished_at=clock(),
    )
