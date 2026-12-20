package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.dto.PythonPendingApproval;
import com.docqa.agentgateway.dto.ToolApprovalData;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.agentgateway.repository.ToolApprovalRow;
import com.docqa.common.api.FieldViolation;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.trace.TraceIdContext;
import java.time.Clock;
import java.time.Instant;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

/**
 * 高风险工具审批（DQ-11）。
 *
 * <p>默认模式保持兼容：问答请求里的 {@code resumeApproved} 原样透传。启用
 * {@code docqa.agent.approval-requires-distinct-approver} 后，续跑只接受由 ADMIN 或配置的
 * 审批人通过独立接口批准、且审批人不同于发起人的 {@code APPROVED} 记录，消费后置为
 * {@code CONSUMED}；同一次问答请求自报批准不再生效。
 */
@Service
public class ToolApprovalService {

    private static final Logger LOGGER = LoggerFactory.getLogger(ToolApprovalService.class);
    private static final Set<String> STATUSES = Set.of("PENDING", "APPROVED", "DENIED", "CONSUMED", "EXPIRED");
    private static final int MIN_LIMIT = 1;
    private static final int MAX_LIMIT = 100;

    private final ToolApprovalRepository repository;
    private final AgentProperties properties;
    private final Clock clock;

    public ToolApprovalService(ToolApprovalRepository repository, AgentProperties properties, Clock clock) {
        this.repository = repository;
        this.properties = properties;
        this.clock = clock;
    }

    /** 问答返回 PENDING_APPROVAL 时落库，供独立审批人处理和记录。 */
    public void recordPending(PreparedAsk prepared, PythonPendingApproval pendingApproval) {
        String questionHash = Hashing.sha256(prepared.question());
        if (repository.findLatestPending(
                prepared.tenantId(), prepared.conversationId(), questionHash, prepared.userId()).isPresent()) {
            return;
        }
        Instant now = clock.instant();
        repository.insert(new ToolApprovalRow(
                UUID.randomUUID(),
                prepared.tenantId(),
                prepared.conversationId(),
                prepared.userId(),
                prepared.traceId(),
                questionHash,
                prepared.question(),
                prepared.documentIds(),
                pendingApproval.tool(),
                pendingApproval.input(),
                "PENDING",
                null,
                null,
                now,
                now));
        LOGGER.info("Tool approval requested: tenantId={}, conversationId={}, requesterId={}, tool={}",
                prepared.tenantId(), prepared.conversationId(), prepared.userId(), pendingApproval.tool());
    }

    /**
     * 计算本次请求实际传给数据面的 resumeApproved。关闭审批隔离模式时原样返回；启用后
     * 只有存在审批人不同于发起人的 APPROVED 记录才允许续跑，并消费该记录。
     */
    public Boolean resolveResumeApproved(
            UUID tenantId, UUID conversationId, UUID requesterId, String question, Boolean requested) {
        if (!properties.isApprovalRequiresDistinctApprover() || !Boolean.TRUE.equals(requested)) {
            return requested;
        }
        String questionHash = Hashing.sha256(question);
        ToolApprovalRow approved = repository
                .findApproved(tenantId, conversationId, questionHash, requesterId)
                .orElseThrow(() -> new BusinessException(
                        ErrorCode.AGT_APPROVAL_001,
                        "高风险工具需要由管理员或被授权的审批人批准后才能继续。"));
        repository.markConsumed(tenantId, approved.id(), clock.instant());
        LOGGER.info("Tool approval consumed: tenantId={}, approvalId={}, requesterId={}, approverId={}",
                tenantId, approved.id(), requesterId, approved.approverId());
        return true;
    }

    public List<ToolApprovalData> list(
            UUID tenantId, UUID callerId, Set<String> roles, String status, int limit) {
        requireApprover(callerId, roles);
        if (limit < MIN_LIMIT || limit > MAX_LIMIT) {
            throw new BusinessException(
                    ErrorCode.COM_VALIDATION_001,
                    null,
                    List.of(FieldViolation.of("limit", "must be between 1 and 100")));
        }
        String normalizedStatus = status == null || status.isBlank() ? null : status.trim().toUpperCase();
        if (normalizedStatus != null && !STATUSES.contains(normalizedStatus)) {
            throw new BusinessException(
                    ErrorCode.COM_VALIDATION_001,
                    null,
                    List.of(FieldViolation.of("status", "must be PENDING, APPROVED, DENIED, CONSUMED or EXPIRED")));
        }
        return repository.findPage(tenantId, normalizedStatus, limit).stream()
                .map(ToolApprovalService::toData)
                .toList();
    }

    public ToolApprovalData decide(
            UUID tenantId, UUID approverId, Set<String> roles, UUID approvalId, boolean approved) {
        requireApprover(approverId, roles);
        ToolApprovalRow row = repository.findById(tenantId, approvalId)
                .orElseThrow(() -> new BusinessException(ErrorCode.COM_NOT_FOUND_001, "审批记录不存在。"));
        if (approverId.equals(row.requesterId())) {
            throw new BusinessException(
                    ErrorCode.USR_FORBIDDEN_001,
                    "审批人不能是发起人。");
        }
        String targetStatus = approved ? "APPROVED" : "DENIED";
        if (!"PENDING".equals(row.status())) {
            if (targetStatus.equals(row.status()) && approverId.equals(row.approverId())) {
                return toData(row);
            }
            throw new BusinessException(ErrorCode.AGT_CONFLICT_001, "该审批已完成或已失效。");
        }
        int updated = repository.decide(tenantId, approvalId, approverId, targetStatus, clock.instant());
        if (updated == 0) {
            ToolApprovalRow current = repository.findById(tenantId, approvalId)
                    .orElseThrow(() -> new BusinessException(ErrorCode.COM_NOT_FOUND_001, "审批记录不存在。"));
            if (targetStatus.equals(current.status()) && approverId.equals(current.approverId())) {
                return toData(current);
            }
            throw new BusinessException(ErrorCode.AGT_CONFLICT_001, "该审批已完成或已失效。");
        }
        LOGGER.info("Tool approval decided: tenantId={}, approvalId={}, requesterId={}, approverId={}, status={}, "
                        + "traceId={}",
                tenantId, approvalId, row.requesterId(), approverId, targetStatus, TraceIdContext.currentOrCreate());
        return repository.findById(tenantId, approvalId)
                .map(ToolApprovalService::toData)
                .orElseThrow(() -> new BusinessException(ErrorCode.COM_INTERNAL_001, "审批结果写入后重读失败。"));
    }

    private void requireApprover(UUID callerId, Set<String> roles) {
        boolean admin = roles != null && roles.contains("ADMIN");
        if (!admin && !properties.getApproverUserIds().contains(callerId)) {
            throw new BusinessException(ErrorCode.USR_FORBIDDEN_001);
        }
    }

    static ToolApprovalData toData(ToolApprovalRow row) {
        return new ToolApprovalData(
                row.id(),
                row.conversationId(),
                row.requesterId(),
                row.traceId(),
                row.question(),
                row.documentIds(),
                row.toolName(),
                row.toolInput(),
                row.status(),
                row.approverId(),
                row.decidedAt(),
                row.createdAt());
    }
}
