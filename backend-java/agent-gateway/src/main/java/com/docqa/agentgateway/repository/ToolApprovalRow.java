package com.docqa.agentgateway.repository;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

public record ToolApprovalRow(
        UUID id,
        UUID tenantId,
        UUID conversationId,
        UUID requesterId,
        String traceId,
        String questionHash,
        String question,
        List<UUID> documentIds,
        String toolName,
        String toolInput,
        String status,
        UUID approverId,
        Instant decidedAt,
        Instant createdAt,
        Instant updatedAt) {

    public ToolApprovalRow {
        documentIds = documentIds == null ? List.of() : List.copyOf(documentIds);
    }
}
