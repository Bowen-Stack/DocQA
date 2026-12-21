package com.docqa.agentgateway.repository;

import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

/** 高风险工具审批记录仓储；所有读写都带 tenant_id 谓词。 */
public interface ToolApprovalRepository {

    void insert(ToolApprovalRow row);

    Optional<ToolApprovalRow> findById(UUID tenantId, UUID id);

    Optional<ToolApprovalRow> findLatestPending(
            UUID tenantId, UUID conversationId, String questionHash, UUID requesterId);

    Optional<ToolApprovalRow> findApproved(
            UUID tenantId, UUID conversationId, String questionHash, UUID requesterId);

    int decide(UUID tenantId, UUID id, UUID approverId, String status, Instant now);

    int markConsumed(UUID tenantId, UUID id, Instant now);

    List<ToolApprovalRow> findPage(UUID tenantId, String status, int limit);

    int deleteTerminalBefore(java.time.Instant cutoff, int limit);

    long countTerminalBefore(java.time.Instant cutoff);

    java.time.Instant oldestTerminalBefore(java.time.Instant cutoff);

    /** 账号注销时清理该用户发起的全部审批：含 PENDING 的敏感问题与工具入参。 */
    int deleteAllByUser(UUID tenantId, UUID userId);
}
