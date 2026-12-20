package com.docqa.document.service;

import com.docqa.common.metrics.BusinessMetrics;
import com.docqa.document.config.DocumentProperties;
import com.docqa.document.domain.TenantDocument;
import com.docqa.document.repository.DocumentRepository;
import com.docqa.document.repository.DocumentTagRepository;
import com.docqa.document.transaction.TransactionRunner;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 数据保留期清理（DQ-R3-09）：
 * <ul>
 *   <li>超过保留期、且对象清理与向量清理任务均已出队、向量删除已确认的软删文档行物理删除
 *       （标签关联随外键级联删除，chunk 早已删除）；</li>
 *   <li>超过保留期且不再被任何文档引用的悬挂标签行删除。</li>
 * </ul>
 * 每批有上限并记录日志与指标（含待清理数量与最老条目年龄），积压可被监控发现。
 */
@Component
public class DocumentRetentionJob {

    private static final Logger LOGGER = LoggerFactory.getLogger(DocumentRetentionJob.class);

    private final DocumentRepository documentRepository;
    private final DocumentTagRepository tagRepository;
    private final TransactionRunner transactionRunner;
    private final DocumentProperties properties;
    private final BusinessMetrics metrics;
    private final Clock clock;

    public DocumentRetentionJob(
            DocumentRepository documentRepository,
            DocumentTagRepository tagRepository,
            TransactionRunner transactionRunner,
            DocumentProperties properties,
            BusinessMetrics metrics,
            Clock clock) {
        this.documentRepository = documentRepository;
        this.tagRepository = tagRepository;
        this.transactionRunner = transactionRunner;
        this.properties = properties;
        this.metrics = metrics;
        this.clock = clock;
    }

    @Scheduled(
            fixedDelayString = "${docqa.document.retention-interval-ms:3600000}",
            initialDelayString = "${docqa.document.retention-initial-delay-ms:180000}")
    public void purgeExpiredData() {
        purgeDocuments();
        purgeOrphanTags();
    }

    private void purgeDocuments() {
        Duration retention = properties.getDeletedDocumentRetention();
        if (retention == null || retention.isNegative() || retention.isZero()) {
            return;
        }
        Instant started = clock.instant();
        Instant cutoff = started.minus(retention);
        try {
            long pending = documentRepository.countRetentionCandidates(cutoff);
            Instant oldest = documentRepository.oldestRetentionCandidate(cutoff);
            Duration oldestAge = oldest == null ? null : Duration.between(oldest, started);
            metrics.backgroundJobBacklog("document_retention", pending, oldestAge);
            if (pending == 0) {
                metrics.backgroundJobRun("document_retention", "OK", 0, Duration.between(started, clock.instant()));
                return;
            }
            List<TenantDocument> candidates = documentRepository.findRetentionCandidates(
                    cutoff, properties.getRetentionBatchSize());
            int deleted = 0;
            for (TenantDocument candidate : candidates) {
                Integer result = transactionRunner.execute(
                        () -> documentRepository.deleteSoftDeleted(
                                candidate.tenantId(), candidate.document().id(), cutoff));
                if (result != null && result > 0) {
                    deleted += result;
                }
            }
            metrics.backgroundJobRun("document_retention", "OK", deleted, Duration.between(started, clock.instant()));
            LOGGER.info("Document retention batch finished: pendingBefore={}, deleted={}, oldestAgeSeconds={}",
                    pending, deleted, oldestAge == null ? 0 : oldestAge.toSeconds());
            if (pending > deleted) {
                LOGGER.warn("Document retention backlog remains after batch: remaining={}, oldestAgeSeconds={}",
                        pending - deleted, oldestAge == null ? 0 : oldestAge.toSeconds());
            }
        } catch (RuntimeException ex) {
            metrics.backgroundJobRun("document_retention", "FAILED", 0, Duration.between(started, clock.instant()));
            LOGGER.error("Document retention batch failed", ex);
        }
    }

    private void purgeOrphanTags() {
        Duration retention = properties.getOrphanTagRetention();
        if (retention == null || retention.isNegative() || retention.isZero()) {
            return;
        }
        Instant started = clock.instant();
        Instant cutoff = started.minus(retention);
        try {
            long pending = tagRepository.countOrphanTagsBefore(cutoff);
            Instant oldest = tagRepository.oldestOrphanTagBefore(cutoff);
            Duration oldestAge = oldest == null ? null : Duration.between(oldest, started);
            metrics.backgroundJobBacklog("tag_retention", pending, oldestAge);
            if (pending == 0) {
                metrics.backgroundJobRun("tag_retention", "OK", 0, Duration.between(started, clock.instant()));
                return;
            }
            int deleted = tagRepository.deleteOrphanTagsBefore(cutoff, properties.getRetentionBatchSize());
            metrics.backgroundJobRun("tag_retention", "OK", deleted, Duration.between(started, clock.instant()));
            LOGGER.info("Orphan tag retention batch finished: pendingBefore={}, deleted={}, oldestAgeSeconds={}",
                    pending, deleted, oldestAge == null ? 0 : oldestAge.toSeconds());
        } catch (RuntimeException ex) {
            metrics.backgroundJobRun("tag_retention", "FAILED", 0, Duration.between(started, clock.instant()));
            LOGGER.error("Orphan tag retention batch failed", ex);
        }
    }
}
