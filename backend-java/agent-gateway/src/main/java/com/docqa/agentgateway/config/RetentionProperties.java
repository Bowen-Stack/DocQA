package com.docqa.agentgateway.config;

import jakarta.validation.constraints.Min;
import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

/**
 * 用户数据保留期（DQ-R3-09）。所有清理任务按批执行、可配置；审计记录默认不清理，
 * 仅提供配置项记录策略意图（审计表对业务账号没有 DELETE 权限，真实清理须走 DBA 流程）。
 */
@Validated
@ConfigurationProperties(prefix = "docqa.retention")
public class RetentionProperties {

    /** 已软删会话（连同其消息）的保留期，到期后物理删除。 */
    private Duration deletedConversationRetention = Duration.ofDays(30);

    /** 问答消息（用户原文与回答）的保留期；null 或非正值表示不清理。 */
    private Duration messageRetention = Duration.ofDays(365);

    /** 问答执行快照（agent_execution，含审计 outbox）的保留期；null 或非正值表示不清理。 */
    private Duration agentExecutionRetention = Duration.ofDays(180);

    /** 已结束（非 PENDING）的高风险工具审批记录保留期；null 或非正值表示不清理。 */
    private Duration toolApprovalRetention = Duration.ofDays(180);

    /**
     * 审计事件保留期策略配置。默认 null（不清理）；由于 audit_event 对运行时账号只有
     * SELECT/INSERT，应用不会自动删除审计行，设置后仅用于运维台账与后续 DBA 归档流程。
     */
    private Duration auditEventRetention;

    @Min(1)
    private int batchSize = 500;

    @Min(1000)
    private long cleanupIntervalMs = 3_600_000L;

    @Min(0)
    private long cleanupInitialDelayMs = 120_000L;

    public Duration getDeletedConversationRetention() {
        return deletedConversationRetention;
    }

    public void setDeletedConversationRetention(Duration deletedConversationRetention) {
        this.deletedConversationRetention = deletedConversationRetention;
    }

    public Duration getMessageRetention() {
        return messageRetention;
    }

    public void setMessageRetention(Duration messageRetention) {
        this.messageRetention = messageRetention;
    }

    public Duration getAgentExecutionRetention() {
        return agentExecutionRetention;
    }

    public void setAgentExecutionRetention(Duration agentExecutionRetention) {
        this.agentExecutionRetention = agentExecutionRetention;
    }

    public Duration getToolApprovalRetention() {
        return toolApprovalRetention;
    }

    public void setToolApprovalRetention(Duration toolApprovalRetention) {
        this.toolApprovalRetention = toolApprovalRetention;
    }

    public Duration getAuditEventRetention() {
        return auditEventRetention;
    }

    public void setAuditEventRetention(Duration auditEventRetention) {
        this.auditEventRetention = auditEventRetention;
    }

    public int getBatchSize() {
        return batchSize;
    }

    public void setBatchSize(int batchSize) {
        this.batchSize = batchSize;
    }

    public long getCleanupIntervalMs() {
        return cleanupIntervalMs;
    }

    public void setCleanupIntervalMs(long cleanupIntervalMs) {
        this.cleanupIntervalMs = cleanupIntervalMs;
    }

    public long getCleanupInitialDelayMs() {
        return cleanupInitialDelayMs;
    }

    public void setCleanupInitialDelayMs(long cleanupInitialDelayMs) {
        this.cleanupInitialDelayMs = cleanupInitialDelayMs;
    }
}
