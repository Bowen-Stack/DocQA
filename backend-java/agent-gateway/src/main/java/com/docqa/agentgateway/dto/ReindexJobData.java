package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** 批量向量重建任务（字段与数据面 internal /internal/reindex/jobs 的 to_api 输出一致）。 */
public record ReindexJobData(
        UUID jobId,
        UUID tenantId,
        List<UUID> documentIds,
        String sourceTable,
        String targetTable,
        String embeddingModel,
        String status,
        int totalDocuments,
        int processedDocuments,
        int failedDocuments,
        int totalChunks,
        int processedChunks,
        int attempt,
        boolean cancelRequested,
        String errorMessage,
        Instant createdAt,
        Instant startedAt,
        Instant finishedAt,
        Instant updatedAt) {

    public ReindexJobData {
        documentIds = documentIds == null ? List.of() : List.copyOf(documentIds);
    }
}
