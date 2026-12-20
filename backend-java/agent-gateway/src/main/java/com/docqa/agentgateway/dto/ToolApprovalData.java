package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** 高风险工具审批记录的对外视图；包含审批人记录，不包含任何凭据材料。 */
public record ToolApprovalData(
        UUID approvalId,
        UUID conversationId,
        UUID requesterId,
        String traceId,
        String question,
        List<UUID> documentIds,
        String toolName,
        String toolInput,
        String status,
        UUID approverId,
        Instant decidedAt,
        Instant createdAt) {

    public ToolApprovalData {
        documentIds = documentIds == null ? List.of() : List.copyOf(documentIds);
    }
}
