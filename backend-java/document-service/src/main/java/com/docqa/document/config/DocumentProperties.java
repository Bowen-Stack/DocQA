package com.docqa.document.config;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

@Validated
@ConfigurationProperties(prefix = "docqa.document")
public class DocumentProperties {

    @NotNull
    private Duration sessionTtl = Duration.ofMinutes(45);

    @NotNull
    private Duration idempotencyTtl = Duration.ofHours(24);

    /** 处理成功后的「已完成」去重标记有效期。 */
    @NotNull
    private Duration mqIdempotencyTtl = Duration.ofDays(7);

    /** 「处理中」占位的短有效期：进程崩溃后几分钟内自动过期，重投才能再次处理。 */
    @NotNull
    private Duration mqProcessingTtl = Duration.ofMinutes(3);

    @Min(1000)
    private long reconcileIntervalMs = 300_000;

    @Min(0)
    private long reconcileInitialDelayMs = 60_000;

    @NotNull
    private Duration staleThreshold = Duration.ofMinutes(10);

    @Min(1)
    private int reconcileBatchSize = 50;

    @Min(1)
    private int defaultMaxRetry = 3;

    @NotBlank
    private String indexVersion = "v1";

    /** 对象存储原始文件清理失败后的重试间隔下限；任务持续重试直到删除成功。 */
    @NotNull
    private Duration objectCleanupRetryBackoff = Duration.ofSeconds(5);

    /**
     * 单个上传文件的安全大小上限（默认 50MiB，与数据库 CHECK 约束一致）。
     * 超过上限在初始化阶段即返回 413 DOC-VALIDATION-001，而不是进入解析后才报「文档损坏」。
     */
    @Min(1)
    @Max(52428800)
    private long maxUploadBytes = 50L * 1024 * 1024;

    /** 已软删文档（在向量与对象清理完成后）的保留期，到期后物理删除记录与级联标签关联。 */
    @NotNull
    private Duration deletedDocumentRetention = Duration.ofDays(30);

    /** 零引用标签词表行的保留期；与文档保留期分开配置。 */
    @NotNull
    private Duration orphanTagRetention = Duration.ofDays(30);

    @Min(1000)
    private long retentionIntervalMs = 3_600_000L;

    @Min(0)
    private long retentionInitialDelayMs = 180_000L;

    @Min(1)
    private int retentionBatchSize = 200;

    public Duration getSessionTtl() {
        return sessionTtl;
    }

    public void setSessionTtl(Duration sessionTtl) {
        this.sessionTtl = sessionTtl;
    }

    public Duration getIdempotencyTtl() {
        return idempotencyTtl;
    }

    public void setIdempotencyTtl(Duration idempotencyTtl) {
        this.idempotencyTtl = idempotencyTtl;
    }

    public Duration getMqIdempotencyTtl() {
        return mqIdempotencyTtl;
    }

    public void setMqIdempotencyTtl(Duration mqIdempotencyTtl) {
        this.mqIdempotencyTtl = mqIdempotencyTtl;
    }

    public Duration getMqProcessingTtl() {
        return mqProcessingTtl;
    }

    public void setMqProcessingTtl(Duration mqProcessingTtl) {
        this.mqProcessingTtl = mqProcessingTtl;
    }

    public long getReconcileIntervalMs() {
        return reconcileIntervalMs;
    }

    public void setReconcileIntervalMs(long reconcileIntervalMs) {
        this.reconcileIntervalMs = reconcileIntervalMs;
    }

    public long getReconcileInitialDelayMs() {
        return reconcileInitialDelayMs;
    }

    public void setReconcileInitialDelayMs(long reconcileInitialDelayMs) {
        this.reconcileInitialDelayMs = reconcileInitialDelayMs;
    }

    public Duration getStaleThreshold() {
        return staleThreshold;
    }

    public void setStaleThreshold(Duration staleThreshold) {
        this.staleThreshold = staleThreshold;
    }

    public int getReconcileBatchSize() {
        return reconcileBatchSize;
    }

    public void setReconcileBatchSize(int reconcileBatchSize) {
        this.reconcileBatchSize = reconcileBatchSize;
    }

    public int getDefaultMaxRetry() {
        return defaultMaxRetry;
    }

    public void setDefaultMaxRetry(int defaultMaxRetry) {
        this.defaultMaxRetry = defaultMaxRetry;
    }

    public String getIndexVersion() {
        return indexVersion;
    }

    public void setIndexVersion(String indexVersion) {
        this.indexVersion = indexVersion;
    }

    public Duration getObjectCleanupRetryBackoff() {
        return objectCleanupRetryBackoff;
    }

    public void setObjectCleanupRetryBackoff(Duration objectCleanupRetryBackoff) {
        this.objectCleanupRetryBackoff = objectCleanupRetryBackoff;
    }

    public long getMaxUploadBytes() {
        return maxUploadBytes;
    }

    public void setMaxUploadBytes(long maxUploadBytes) {
        this.maxUploadBytes = maxUploadBytes;
    }

    public Duration getDeletedDocumentRetention() {
        return deletedDocumentRetention;
    }

    public void setDeletedDocumentRetention(Duration deletedDocumentRetention) {
        this.deletedDocumentRetention = deletedDocumentRetention;
    }

    public Duration getOrphanTagRetention() {
        return orphanTagRetention;
    }

    public void setOrphanTagRetention(Duration orphanTagRetention) {
        this.orphanTagRetention = orphanTagRetention;
    }

    public long getRetentionIntervalMs() {
        return retentionIntervalMs;
    }

    public void setRetentionIntervalMs(long retentionIntervalMs) {
        this.retentionIntervalMs = retentionIntervalMs;
    }

    public long getRetentionInitialDelayMs() {
        return retentionInitialDelayMs;
    }

    public void setRetentionInitialDelayMs(long retentionInitialDelayMs) {
        this.retentionInitialDelayMs = retentionInitialDelayMs;
    }

    public int getRetentionBatchSize() {
        return retentionBatchSize;
    }

    public void setRetentionBatchSize(int retentionBatchSize) {
        this.retentionBatchSize = retentionBatchSize;
    }
}
