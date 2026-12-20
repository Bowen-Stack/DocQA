package com.docqa.document.service;

import com.docqa.document.config.DocumentProperties;
import com.docqa.document.repository.ObjectCleanupTaskRepository;
import com.docqa.document.storage.ObjectStorage;
import java.time.Clock;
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
    private final Clock clock;

    public ObjectCleanupJob(
            ObjectCleanupTaskRepository cleanupTasks,
            ObjectStorage objectStorage,
            DocumentProperties properties,
            Clock clock) {
        this.cleanupTasks = cleanupTasks;
        this.objectStorage = objectStorage;
        this.properties = properties;
        this.clock = clock;
    }

    @Scheduled(
            fixedDelayString = "${docqa.document.object-cleanup-interval-ms:15000}",
            initialDelayString = "${docqa.document.object-cleanup-initial-delay-ms:15000}")
    public void cleanupPendingObjects() {
        Instant now = clock.instant();
        Instant eligibleBefore = now.minus(properties.getObjectCleanupRetryBackoff());
        List<ObjectCleanupTaskRepository.Task> tasks =
                cleanupTasks.findPending(eligibleBefore, properties.getReconcileBatchSize());
        for (ObjectCleanupTaskRepository.Task task : tasks) {
            try {
                objectStorage.remove(task.objectKey());
                cleanupTasks.remove(task.id());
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
    }
}
