package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.RetentionProperties;
import com.docqa.agentgateway.repository.AgentExecutionRepository;
import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.MessageRepository;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.common.metrics.BusinessMetrics;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * 用户数据保留期清理（DQ-R3-09）：软删会话、会话消息、问答执行记录与已结束的审批记录。
 *
 * <p>每批最多 {@code docqa.retention.batch-size} 行，避免长事务锁表；每类清理独立 try/catch，
 * 一类失败不影响其他类别。每次执行写结构化日志与 {@code docqa_background_job_*} 指标
 * （含待清理数量与最老条目年龄），长时间积压可由指标告警发现。
 */
@Component
public class DataRetentionJob {

    private static final Logger LOGGER = LoggerFactory.getLogger(DataRetentionJob.class);

    private final RetentionProperties properties;
    private final ConversationRepository conversationRepository;
    private final MessageRepository messageRepository;
    private final AgentExecutionRepository agentExecutionRepository;
    private final ToolApprovalRepository toolApprovalRepository;
    private final BusinessMetrics metrics;
    private final Clock clock;

    public DataRetentionJob(
            RetentionProperties properties,
            ConversationRepository conversationRepository,
            MessageRepository messageRepository,
            AgentExecutionRepository agentExecutionRepository,
            ToolApprovalRepository toolApprovalRepository,
            BusinessMetrics metrics,
            Clock clock) {
        this.properties = properties;
        this.conversationRepository = conversationRepository;
        this.messageRepository = messageRepository;
        this.agentExecutionRepository = agentExecutionRepository;
        this.toolApprovalRepository = toolApprovalRepository;
        this.metrics = metrics;
        this.clock = clock;
    }

    @Scheduled(
            fixedDelayString = "${docqa.retention.cleanup-interval-ms:3600000}",
            initialDelayString = "${docqa.retention.cleanup-initial-delay-ms:120000}")
    public void purgeExpiredData() {
        purge("conversation_retention", properties.getDeletedConversationRetention(),
                cutoff -> conversationRepository.countSoftDeletedBefore(cutoff),
                cutoff -> conversationRepository.oldestSoftDeletedBefore(cutoff),
                cutoff -> conversationRepository.deleteSoftDeletedBefore(cutoff, properties.getBatchSize()));
        purge("message_retention", properties.getMessageRetention(),
                cutoff -> messageRepository.countCreatedBefore(cutoff),
                cutoff -> messageRepository.oldestCreatedBefore(cutoff),
                cutoff -> messageRepository.deleteCreatedBefore(cutoff, properties.getBatchSize()));
        purge("execution_retention", properties.getAgentExecutionRetention(),
                cutoff -> agentExecutionRepository.countRecordedBefore(cutoff),
                cutoff -> agentExecutionRepository.oldestRecordedBefore(cutoff),
                cutoff -> agentExecutionRepository.deleteRecordedBefore(cutoff, properties.getBatchSize()));
        purge("tool_approval_retention", properties.getToolApprovalRetention(),
                cutoff -> toolApprovalRepository.countTerminalBefore(cutoff),
                cutoff -> toolApprovalRepository.oldestTerminalBefore(cutoff),
                cutoff -> toolApprovalRepository.deleteTerminalBefore(cutoff, properties.getBatchSize()));
        if (properties.getAuditEventRetention() != null && !properties.getAuditEventRetention().isNegative()) {
            LOGGER.info("Audit event retention is configured but not executed by the app account "
                    + "(audit_event is append-only; use the DBA archive procedure): retention={}",
                    properties.getAuditEventRetention());
        }
    }

    private void purge(
            String job,
            Duration retention,
            CountQuery pendingQuery,
            OldestQuery oldestQuery,
            DeleteBatch deleteBatch) {
        if (retention == null || retention.isNegative() || retention.isZero()) {
            return;
        }
        Instant started = clock.instant();
        Instant cutoff = started.minus(retention);
        try {
            long pending = pendingQuery.count(cutoff);
            Instant oldest = oldestQuery.oldest(cutoff);
            Duration oldestAge = oldest == null ? null : Duration.between(oldest, started);
            metrics.backgroundJobBacklog(job, pending, oldestAge);
            if (pending == 0) {
                metrics.backgroundJobRun(job, "OK", 0, Duration.between(started, clock.instant()));
                return;
            }
            int deleted = deleteBatch.delete(cutoff);
            metrics.backgroundJobRun(job, "OK", deleted, Duration.between(started, clock.instant()));
            LOGGER.info("Data retention batch finished: job={}, pendingBefore={}, deleted={}, oldestAgeSeconds={}",
                    job, pending, deleted, oldestAge == null ? 0 : oldestAge.toSeconds());
            if (pending > deleted) {
                LOGGER.warn("Data retention backlog remains after batch: job={}, remaining={}, oldestAgeSeconds={}",
                        job, pending - deleted, oldestAge == null ? 0 : oldestAge.toSeconds());
            }
        } catch (RuntimeException ex) {
            metrics.backgroundJobRun(job, "FAILED", 0, Duration.between(started, clock.instant()));
            LOGGER.error("Data retention batch failed: job={}", job, ex);
        }
    }

    @FunctionalInterface
    private interface CountQuery {
        long count(Instant cutoff);
    }

    @FunctionalInterface
    private interface OldestQuery {
        Instant oldest(Instant cutoff);
    }

    @FunctionalInterface
    private interface DeleteBatch {
        int delete(Instant cutoff);
    }
}
