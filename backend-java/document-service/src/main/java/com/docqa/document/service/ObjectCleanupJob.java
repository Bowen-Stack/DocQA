package com.docqa.document.service;

import com.docqa.common.metrics.BusinessMetrics;
import com.docqa.document.config.DocumentProperties;
import com.docqa.document.repository.ObjectCleanupTaskRepository;
import com.docqa.document.storage.ObjectStorage;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 周期重试删除文档原始文件。
 *
 * <p>删除接口在事务提交后先做一次尽力而为的删除；若对象存储瞬时不可用（网络抖动、
 * MinIO 重启）或进程在提交后崩溃，任务行仍在 {@code object_cleanup_task} 中，由本任务
 * 每 15 秒扫描并重试，直到 {@link ObjectStorage#remove(String)} 成功才出队。
 */
@Component
public class ObjectCleanupJob {

    private static final Logger LOGGER = LoggerFactory.getLogger(ObjectCleanupJob.class);

    private final ObjectCleanupTaskRepository cleanupTasks;
    private final ObjectStorage objectStorage;
    private final DocumentProperties properties;
    private final BusinessMetrics metrics;
    private final Clock clock;

    public ObjectCleanupJob(
            ObjectCleanupTaskRepository cleanupTasks,
            ObjectStorage objectStorage,
            DocumentProperties properties,
            BusinessMetrics metrics,
            Clock clock) {
        this.cleanupTasks = cleanupTasks;
        this.objectStorage = objectStorage;
        this.properties = properties;
        this.metrics = metrics;
        this.clock = clock;
    }

    @Scheduled(
            fixedDelayString = "${docqa.document.object-cleanup-interval-ms:15000}",
            initialDelayString = "${docqa.document.object-cleanup-initial-delay-ms:15000}")
    public void cleanupPendingObjects() {
        Instant started = clock.instant();
        Instant now = started;
        Instant eligibleBefore = now.minus(properties.getObjectCleanupRetryBackoff());
        long pending = 0;
        Instant oldest = null;
        try {
            pending = cleanupTasks.countPending(eligibleBefore);
            oldest = cleanupTasks.oldestPending(eligibleBefore);
            Duration oldestAge = oldest == null ? null : Duration.between(oldest, started);
            metrics.backgroundJobBacklog("object_cleanup", pending, oldestAge);
            if (pending > 0) {
                LOGGER.info("Object cleanup backlog: pending={}, oldestAgeSeconds={}",
                        pending, oldestAge == null ? 0 : oldestAge.toSeconds());
            }
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to measure object cleanup backlog; continuing cleanup", ex);
        }
        List<ObjectCleanupTaskRepository.Task> tasks =
                cleanupTasks.findPending(eligibleBefore, properties.getReconcileBatchSize());
        int processed = 0;
        for (ObjectCleanupTaskRepository.Task task : tasks) {
            try {
                objectStorage.remove(task.objectKey());
                cleanupTasks.remove(task.id());
                processed++;
                LOGGER.info(
                        "Removed document object from storage: documentId={}, taskId={}, attempts={}",
                        task.documentId(),
                        task.id(),
                        task.attempts());
            } catch (RuntimeException ex) {
                LOGGER.warn(
                        "Unable to remove document object; task kept for retry:"
                                + " documentId={}, taskId={}, attempts={}",
                        task.documentId(),
                        task.id(),
                        task.attempts(),
                        ex);
                try {
                    cleanupTasks.markAttempted(task.id(), now);
                } catch (RuntimeException markEx) {
                    LOGGER.warn(
                            "Unable to record object cleanup attempt; next tick will retry: taskId={}",
                            task.id(),
                            markEx);
                }
            }
        }
        metrics.backgroundJobRun("object_cleanup", "OK", processed, Duration.between(started, clock.instant()));
        if (pending > tasks.size()) {
            LOGGER.warn("Object cleanup backlog remains after batch: pendingBefore={}, processed={}",
                    pending, processed);
        }
    }
}
