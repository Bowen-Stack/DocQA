package com.docqa.document.messaging;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.common.metrics.BusinessMetrics;
import com.docqa.common.trace.TraceIdContext;
import com.docqa.document.domain.ChunkEntry;
import com.docqa.document.domain.DocumentRow;
import com.docqa.document.domain.DocumentStatus;
import com.docqa.document.domain.TenantDocument;
import com.docqa.document.repository.ChunkRepository;
import com.docqa.document.repository.DocumentRepository;
import com.docqa.document.repository.VectorCleanupTaskRepository;
import com.docqa.document.service.QuotaUsageRecorder;
import com.docqa.document.support.SafeText;
import com.docqa.document.support.TraceScope;
import com.docqa.document.transaction.TransactionRunner;
import java.io.IOException;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

@Service
public class ParseResultHandler {

    private static final Logger LOGGER = LoggerFactory.getLogger(ParseResultHandler.class);
    public static final String COMPLETED_TOPIC = "parse-completed";
    public static final String FAILED_TOPIC = "parse-failed";
    private static final String ERROR_CODE_PATTERN = "^[A-Z]{2,4}-[A-Z_]+-[0-9]{3}$";
    private static final String REBUILD_FAILED_MESSAGE = "重建索引失败，已保留原索引版本，可稍后再次发起重建。";

    private final DocumentRepository documentRepository;
    private final ChunkRepository chunkRepository;
    private final DocumentEventPublisher documentEventPublisher;
    private final TransactionRunner transactionRunner;
    private final MqIdempotencyMarker idempotencyMarker;
    private final ObjectMapper objectMapper;
    private final Clock clock;
    private final BusinessMetrics metrics;
    private final VectorCleanupTaskRepository cleanupTasks;
    private final QuotaUsageRecorder quotaUsageRecorder;

    public ParseResultHandler(
            DocumentRepository documentRepository,
            ChunkRepository chunkRepository,
            DocumentEventPublisher documentEventPublisher,
            TransactionRunner transactionRunner,
            MqIdempotencyMarker idempotencyMarker,
            ObjectMapper objectMapper,
            Clock clock,
            BusinessMetrics metrics,
            VectorCleanupTaskRepository cleanupTasks,
            QuotaUsageRecorder quotaUsageRecorder) {
        this.documentRepository = documentRepository;
        this.chunkRepository = chunkRepository;
        this.documentEventPublisher = documentEventPublisher;
        this.transactionRunner = transactionRunner;
        this.idempotencyMarker = idempotencyMarker;
        this.objectMapper = objectMapper;
        this.clock = clock;
        this.metrics = metrics;
        this.cleanupTasks = cleanupTasks;
        this.quotaUsageRecorder = quotaUsageRecorder;
    }

    public void handleCompleted(String messageId, byte[] body) {
        handleCompleted(COMPLETED_TOPIC, messageId, body);
    }

    /** topic 由消费端传入实际消息主题，保证占位、释放与完成标记使用同一个去重键。 */
    public void handleCompleted(String topic, String messageId, byte[] body) {
        if (idempotencyMarker.alreadyProcessed(topic, messageId)) {
            return;
        }
        ParseCompletedEvent event;
        try {
            event = objectMapper.readValue(body, ParseCompletedEvent.class);
        } catch (IOException ex) {
            LOGGER.error("Invalid parse.completed payload: messageId={}", messageId, ex);
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        TraceScope.run(event.traceId(), () -> handleCompletedEvent(topic, messageId, event));
    }

    public void handleFailed(String messageId, byte[] body) {
        handleFailed(FAILED_TOPIC, messageId, body);
    }

    public void handleFailed(String topic, String messageId, byte[] body) {
        if (idempotencyMarker.alreadyProcessed(topic, messageId)) {
            return;
        }
        ParseFailedEvent event;
        try {
            event = objectMapper.readValue(body, ParseFailedEvent.class);
        } catch (IOException ex) {
            LOGGER.error("Invalid parse.failed payload: messageId={}", messageId, ex);
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        TraceScope.run(event.traceId(), () -> handleFailedEvent(topic, messageId, event));
    }

    private void handleCompletedEvent(String topic, String messageId, ParseCompletedEvent event) {
        if (event.documentId() == null || event.indexVersion() == null) {
            LOGGER.error("parse.completed is missing documentId or indexVersion: messageId={}", messageId);
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        Optional<TenantDocument> found = documentRepository.findTenantDocumentById(event.documentId());
        if (found.isEmpty()) {
            LOGGER.warn("parse.completed for unknown document: documentId={}", event.documentId());
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        UUID tenantId = found.get().tenantId();
        DocumentRow document = found.get().document();
        if (document.deleted()) {
            LOGGER.warn(
                    "Dropping parse.completed for a deleted document but queueing cleanup for its version:"
                            + " documentId={}, eventVersion={}",
                    document.id(),
                    event.indexVersion());
            // 解析进程可能在删除之后才写入该版本向量，必须按消息里的版本补发删除任务。
            Instant now = clock.instant();
            transactionRunner.execute(() -> {
                cleanupTasks.enqueue(
                        tenantId,
                        document.id(),
                        document.userId(),
                        event.indexVersion(),
                        VectorChangeOperation.DELETE_VERSION.name(),
                        now);
                return Boolean.TRUE;
            });
            publishVectorChangeQuietly(VectorChangeRequestedEvent.deleteVersion(
                    TraceIdContext.currentOrCreate(),
                    document.id(),
                    document.userId(),
                    tenantId,
                    event.indexVersion(),
                    now));
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        boolean promotesRebuild = event.indexVersion().equals(document.pendingIndexVersion());
        if (!promotesRebuild && !isPendingNormalParse(document, event.indexVersion())) {
            LOGGER.warn(
                    "Ignoring stale parse.completed: documentId={}, status={}, version={}, pendingVersion={},"
                            + " eventVersion={}",
                    document.id(),
                    document.status(),
                    document.indexVersion(),
                    document.pendingIndexVersion(),
                    event.indexVersion());
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }

        List<ChunkEntry> chunks;
        try {
            chunks = toChunks(document.id(), event.indexVersion(), event.chunks());
        } catch (IllegalArgumentException ex) {
            LOGGER.error("Invalid parse.completed chunks: documentId={}", document.id(), ex);
            finishWithoutIndex(tenantId, document, event.indexVersion(), "DOC-VALIDATION-004", "解析结果不完整，请重新上传。");
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }

        Instant now = clock.instant();
        IndexedOutcome outcome = transactionRunner.execute(
                () -> applyIndexed(tenantId, document.id(), event.indexVersion(), event.vectorRows(), chunks, now));
        idempotencyMarker.markProcessed(topic, messageId);
        if (!outcome.applied()) {
            LOGGER.warn(
                    "parse.completed was not applied due to a concurrent state change: documentId={}",
                    document.id());
            return;
        }
        LOGGER.info("Document indexed: documentId={}, chunks={}", document.id(), chunks.size());
        long embeddingTokens = chunks.stream().mapToLong(ChunkEntry::tokenCount).sum();
        quotaUsageRecorder.recordEmbeddingTokens(document.userId(), embeddingTokens);
        metrics.documentParse(parseDuration(document, now), "INDEXED");
        if (outcome.obsoleteIndexVersion() != null) {
            // outbox 已与提版本、删旧 chunk 同事务提交；这里只负责尽力首发。
            // 若进程在提交后、发布前退出，对账任务仍能从 outbox 恢复重投。
            publishVectorChangeQuietly(VectorChangeRequestedEvent.deleteVersion(
                    TraceIdContext.currentOrCreate(),
                    document.id(),
                    document.userId(),
                    tenantId,
                    outcome.obsoleteIndexVersion(),
                    now));
        }
    }

    /**
     * 解析耗时 = {@code parsing_started_at} → 落库时刻。
     *
     * <p>{@code parsing_started_at} 由 {@code markParsing} 在发出 parse-requested 之前写入；
     * 若为空（历史数据或对账重建路径），退回 {@code updated_at}——宁可粗一点也不要丢样本，
     * 因为这条序列的用途是发现「解析变慢」，缺样本比不精确更伤。
     */
    private Duration parseDuration(DocumentRow document, Instant finishedAt) {
        Instant startedAt = document.parsingStartedAt() == null ? document.updatedAt() : document.parsingStartedAt();
        if (startedAt == null) {
            return Duration.ZERO;
        }
        return Duration.between(startedAt, finishedAt);
    }

    private IndexedOutcome applyIndexed(
            UUID tenantId,
            UUID documentId,
            String eventVersion,
            Long vectorRows,
            List<ChunkEntry> chunks,
            Instant now) {
        DocumentRow current = documentRepository.findById(tenantId, documentId).orElse(null);
        if (current == null || current.deleted()) {
            return new IndexedOutcome(false, null);
        }
        if (eventVersion.equals(current.pendingIndexVersion())) {
            chunkRepository.upsertAll(tenantId, chunks);
            if (documentRepository.promotePendingIndexVersion(tenantId, documentId, eventVersion, vectorRows, now) == 0) {
                throw new IllegalStateException("Unable to promote pending index version");
            }
            String obsolete = current.indexVersion();
            chunkRepository.deleteByVersion(tenantId, documentId, obsolete);
            // 清理任务必须与索引进度同生同死：若提交后才 enqueue，进程在两条 SQL 之间
            // 崩溃就会永久失去旧版本的删除依据。发布仍在事务外，由 outbox 对账兜底。
            cleanupTasks.enqueue(
                    tenantId,
                    documentId,
                    current.userId(),
                    obsolete,
                    VectorChangeOperation.DELETE_VERSION.name(),
                    now);
            return new IndexedOutcome(true, obsolete);
        }
        if (!isPendingNormalParse(current, eventVersion)) {
            return new IndexedOutcome(false, null);
        }
        chunkRepository.upsertAll(tenantId, chunks);
        if (documentRepository.markIndexed(tenantId, documentId, eventVersion, vectorRows, now) == 0) {
            throw new IllegalStateException("Unable to mark document INDEXED");
        }
        return new IndexedOutcome(true, null);
    }

    private void handleFailedEvent(String topic, String messageId, ParseFailedEvent event) {
        if (event.documentId() == null || event.indexVersion() == null) {
            LOGGER.error("parse.failed is missing documentId or indexVersion: messageId={}", messageId);
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        Optional<TenantDocument> found = documentRepository.findTenantDocumentById(event.documentId());
        if (found.isEmpty()) {
            LOGGER.warn("parse.failed for unknown document: documentId={}", event.documentId());
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        UUID tenantId = found.get().tenantId();
        DocumentRow document = found.get().document();
        if (document.deleted()) {
            LOGGER.warn("Dropping parse.failed for a deleted document: documentId={}", document.id());
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        if (event.retryCount() != document.retryCount()) {
            // retryCount 是本次 parse.requested 的代数次元：旧一代失败不能推进新一代重试。
            LOGGER.warn(
                    "Dropping stale parse.failed retry generation: documentId={}, eventRetryCount={},"
                            + " currentRetryCount={}",
                    document.id(),
                    event.retryCount(),
                    document.retryCount());
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        String errorCode = validErrorCode(event.errorCode()) ? event.errorCode() : "COM-INTERNAL-001";
        String errorMessage = SafeText.errorMessage(event.errorMessage(), "解析失败，请稍后重试。");

        if (event.indexVersion().equals(document.pendingIndexVersion())) {
            documentRepository.abortReindex(tenantId, document.id(), event.indexVersion(), errorCode, REBUILD_FAILED_MESSAGE);
            LOGGER.warn(
                    "Rebuild aborted, old index version kept: documentId={}, failedVersion={}, errorCode={}",
                    document.id(),
                    event.indexVersion(),
                    errorCode);
            // 重建失败不可重试（旧索引仍可用），因此 retryable 恒为 false。
            metrics.documentParseFailure(errorCode, false);
            metrics.documentParse(parseDuration(document, clock.instant()), "FAILED");
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }
        if (document.status() == DocumentStatus.INDEXED
                || document.status() == DocumentStatus.DEAD
                || !document.indexVersion().equals(event.indexVersion())) {
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }

        Instant now = clock.instant();
        metrics.documentParseFailure(errorCode, event.retryable());
        metrics.documentParse(parseDuration(document, now), "FAILED");

        if (!event.retryable()) {
            transactionRunner.execute(() -> documentRepository.markFailedIfRetryCount(
                    tenantId, document.id(), errorCode, errorMessage, event.retryCount()));
            idempotencyMarker.markProcessed(topic, messageId);
            return;
        }

        Integer retryCount = transactionRunner.execute(() -> {
            // 前置 retryCount 校验之后仍以条件 UPDATE 兜底：两个同代失败并发时，
            // 只有一个能把 expected -> expected+1，另一个 updated=0 且不得再次发布。
            int updated = documentRepository.incrementRetryAndMarkParsing(
                    tenantId, document.id(), event.retryCount(), now);
            if (updated == 0) {
                DocumentRow current = documentRepository.findById(tenantId, document.id()).orElse(null);
                if (current != null
                        && (current.status() == DocumentStatus.PARSING
                                || current.status() == DocumentStatus.FAILED)
                        && current.retryCount() >= current.maxRetry()) {
                    documentRepository.markDead(tenantId, current.id(), errorCode, "解析重试次数已耗尽。");
                }
                return -1;
            }
            return documentRepository.findById(tenantId, document.id())
                    .map(DocumentRow::retryCount)
                    .orElse(-1);
        });

        if (retryCount != null && retryCount >= 0) {
            DocumentRow current = documentRepository.findById(tenantId, document.id()).orElse(null);
            if (current != null) {
                ParseRequestedEvent requested = new ParseRequestedEvent(
                        UUID.randomUUID(),
                        TraceIdContext.currentOrCreate(),
                        current.id(),
                        current.userId(),
                        tenantId,
                        current.indexVersion(),
                        current.objectKey(),
                        current.fileName(),
                        current.contentType(),
                        current.sizeBytes(),
                        current.md5(),
                        retryCount,
                        now);
                try {
                    documentEventPublisher.publishParseRequested(requested, delayLevel(retryCount));
                } catch (RuntimeException ex) {
                    LOGGER.error(
                            "Unable to republish parse.requested: documentId={}, retryCount={}",
                            current.id(),
                            retryCount,
                            ex);
                }
            }
        }
        idempotencyMarker.markProcessed(topic, messageId);
    }

    private void finishWithoutIndex(
            UUID tenantId,
            DocumentRow document,
            String eventVersion,
            String errorCode,
            String errorMessage) {
        if (eventVersion.equals(document.pendingIndexVersion())) {
            transactionRunner.execute(
                    () -> documentRepository.abortReindex(tenantId, document.id(), eventVersion, errorCode, errorMessage));
            return;
        }
        markFailed(tenantId, document.id(), errorCode, errorMessage);
    }

    private static boolean isPendingNormalParse(DocumentRow document, String eventVersion) {
        return document.status() == DocumentStatus.PARSING
                && document.pendingIndexVersion() == null
                && eventVersion.equals(document.indexVersion());
    }

    private List<ChunkEntry> toChunks(UUID documentId, String indexVersion, List<ParsedChunk> parsedChunks) {
        if (parsedChunks == null) {
            throw new IllegalArgumentException("chunks is missing");
        }
        Set<Integer> indexes = new HashSet<>();
        List<ChunkEntry> chunks = new ArrayList<>(parsedChunks.size());
        for (ParsedChunk parsed : parsedChunks) {
            if (parsed == null || parsed.chunkIndex() < 0 || !indexes.add(parsed.chunkIndex())) {
                throw new IllegalArgumentException("chunk indexes must be unique and non-negative");
            }
            if (parsed.vectorId() == null || parsed.vectorId().isBlank()) {
                throw new IllegalArgumentException("vectorId is missing");
            }
            UUID.fromString(parsed.vectorId());
            if (parsed.contentHash() == null || !parsed.contentHash().matches("^[a-f0-9]{64}$")) {
                throw new IllegalArgumentException("contentHash is invalid");
            }
            if (parsed.tokenCount() < 0) {
                throw new IllegalArgumentException("tokenCount is negative");
            }
            chunks.add(new ChunkEntry(
                    UUID.randomUUID(),
                    documentId,
                    parsed.chunkIndex(),
                    parsed.vectorId(),
                    parsed.contentHash(),
                    parsed.tokenCount(),
                    indexVersion));
        }
        return chunks;
    }

    private void markFailed(UUID tenantId, UUID documentId, String errorCode, String errorMessage) {
        transactionRunner.execute(() -> documentRepository.markFailed(tenantId, documentId, errorCode, errorMessage));
    }

    /** 发布失败只记日志、不影响 index 与 outbox 已提交的业务状态。
     *
     * <p>DELETE_VERSION 的待清理任务在 applyIndexed 的同一事务中写入 vector_cleanup_task；
     * 首发失败、消费端 FAILED 或进程重启后，由 republishPendingVectorCleanups() 重投，
     * 只有收到成功确认才出队。
     */
    private void publishVectorChangeQuietly(VectorChangeRequestedEvent event) {
        try {
            documentEventPublisher.publishVectorChangeRequested(event);
        } catch (RuntimeException ex) {
            // 不重投、不吞掉：outbox 已持久化，republishPendingVectorCleanups() 会接管。
            LOGGER.error(
                    "vector.change.requested publish failed; cleanup task stays in outbox for reconciliation:"
                            + " traceId={}, documentId={}, indexVersion={}",
                    event.traceId(),
                    event.documentId(),
                    event.indexVersion(),
                    ex);
        }
    }

    private int delayLevel(int retryCount) {
        return Math.min(3 + retryCount, 8);
    }

    private boolean validErrorCode(String errorCode) {
        return errorCode != null && errorCode.matches(ERROR_CODE_PATTERN);
    }

    private record IndexedOutcome(boolean applied, String obsoleteIndexVersion) {
    }
}
