package com.docqa.agentgateway.config;

import jakarta.validation.constraints.DecimalMax;
import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import java.time.Duration;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

@Validated
@ConfigurationProperties(prefix = "docqa.agent")
public class AgentProperties {

    private Duration rateLimitWindow = Duration.ofSeconds(120);

    @Min(1)
    private int rateLimitMaxRequests = 20;

    private Duration conversationLockTtl = Duration.ofSeconds(30);

    private Duration idempotencyInProgressTtl = Duration.ofSeconds(60);

    private Duration idempotencyResultTtl = Duration.ofHours(24);

    private Duration qaCacheTtl = Duration.ofMinutes(10);

    private Duration budgetTtl = Duration.ofMinutes(30);

    private Duration stateTtl = Duration.ofMinutes(30);

    @Min(1)
    private int historyLimit = 6;

    @Min(1)
    private int historyMaxChars = 8000;

    private Duration killSwitchCacheTtl = Duration.ofSeconds(30);

    @NotBlank
    private String promptVersion = "p1";

    @Min(1)
    private int maxCitations = 20;

    @DecimalMin("0.0")
    @DecimalMax("1.0")
    private double lowConfidenceThreshold = 0.55;

    /** 未配置 ai_quota 覆盖行的用户默认日问答次数上限；null 表示不设默认上限。 */
    @Min(0)
    private Long defaultDailyQuestionLimit = 100L;

    /** 未配置 ai_quota 覆盖行的用户默认日 token 上限；null 表示不设默认上限。 */
    @Min(0)
    private Long defaultDailyTokenLimit = 500_000L;

    /** 每次问答准入时预占的 token 估算值，用于覆盖并发在途请求。 */
    @Min(0)
    private long quotaReservationTokens = 2_000L;

    /** 是否把向量化（embedding）与重排（rerank）token 计入日 token 配额；无论开关如何都会记录。 */
    private boolean auxiliaryTokensCounted = true;

    /**
     * 高风险工具审批模式：默认 false 保持兼容（同一请求可带 resumeApproved 自行批准）；
     * 启用后必须由 ADMIN 或 {@link #approverUserIds} 中的审批人通过独立接口批准，
     * 且审批人不能是发起人。
     */
    private boolean approvalRequiresDistinctApprover = false;

    /** 被授权的审批人 userId 集合（除 ADMIN 外）。 */
    private Set<UUID> approverUserIds = new HashSet<>();

    public Duration getRateLimitWindow() {
        return rateLimitWindow;
    }

    public void setRateLimitWindow(Duration rateLimitWindow) {
        this.rateLimitWindow = rateLimitWindow;
    }

    public int getRateLimitMaxRequests() {
        return rateLimitMaxRequests;
    }

    public void setRateLimitMaxRequests(int rateLimitMaxRequests) {
        this.rateLimitMaxRequests = rateLimitMaxRequests;
    }

    public Duration getConversationLockTtl() {
        return conversationLockTtl;
    }

    public void setConversationLockTtl(Duration conversationLockTtl) {
        this.conversationLockTtl = conversationLockTtl;
    }

    public Duration getIdempotencyInProgressTtl() {
        return idempotencyInProgressTtl;
    }

    public void setIdempotencyInProgressTtl(Duration idempotencyInProgressTtl) {
        this.idempotencyInProgressTtl = idempotencyInProgressTtl;
    }

    public Duration getIdempotencyResultTtl() {
        return idempotencyResultTtl;
    }

    public void setIdempotencyResultTtl(Duration idempotencyResultTtl) {
        this.idempotencyResultTtl = idempotencyResultTtl;
    }

    public Duration getQaCacheTtl() {
        return qaCacheTtl;
    }

    public void setQaCacheTtl(Duration qaCacheTtl) {
        this.qaCacheTtl = qaCacheTtl;
    }

    public Duration getBudgetTtl() {
        return budgetTtl;
    }

    public void setBudgetTtl(Duration budgetTtl) {
        this.budgetTtl = budgetTtl;
    }

    public Duration getStateTtl() {
        return stateTtl;
    }

    public void setStateTtl(Duration stateTtl) {
        this.stateTtl = stateTtl;
    }

    public int getHistoryLimit() {
        return historyLimit;
    }

    public void setHistoryLimit(int historyLimit) {
        this.historyLimit = historyLimit;
    }

    public int getHistoryMaxChars() {
        return historyMaxChars;
    }

    public void setHistoryMaxChars(int historyMaxChars) {
        this.historyMaxChars = historyMaxChars;
    }

    public Duration getKillSwitchCacheTtl() {
        return killSwitchCacheTtl;
    }

    public void setKillSwitchCacheTtl(Duration killSwitchCacheTtl) {
        this.killSwitchCacheTtl = killSwitchCacheTtl;
    }

    public String getPromptVersion() {
        return promptVersion;
    }

    public void setPromptVersion(String promptVersion) {
        this.promptVersion = promptVersion;
    }

    public int getMaxCitations() {
        return maxCitations;
    }

    public void setMaxCitations(int maxCitations) {
        this.maxCitations = maxCitations;
    }

    public double getLowConfidenceThreshold() {
        return lowConfidenceThreshold;
    }

    public void setLowConfidenceThreshold(double lowConfidenceThreshold) {
        this.lowConfidenceThreshold = lowConfidenceThreshold;
    }

    public Long getDefaultDailyQuestionLimit() {
        return defaultDailyQuestionLimit;
    }

    public void setDefaultDailyQuestionLimit(Long defaultDailyQuestionLimit) {
        this.defaultDailyQuestionLimit = defaultDailyQuestionLimit;
    }

    public Long getDefaultDailyTokenLimit() {
        return defaultDailyTokenLimit;
    }

    public void setDefaultDailyTokenLimit(Long defaultDailyTokenLimit) {
        this.defaultDailyTokenLimit = defaultDailyTokenLimit;
    }

    public long getQuotaReservationTokens() {
        return quotaReservationTokens;
    }

    public void setQuotaReservationTokens(long quotaReservationTokens) {
        this.quotaReservationTokens = quotaReservationTokens;
    }

    public boolean isAuxiliaryTokensCounted() {
        return auxiliaryTokensCounted;
    }

    public void setAuxiliaryTokensCounted(boolean auxiliaryTokensCounted) {
        this.auxiliaryTokensCounted = auxiliaryTokensCounted;
    }

    public boolean isApprovalRequiresDistinctApprover() {
        return approvalRequiresDistinctApprover;
    }

    public void setApprovalRequiresDistinctApprover(boolean approvalRequiresDistinctApprover) {
        this.approvalRequiresDistinctApprover = approvalRequiresDistinctApprover;
    }

    public Set<UUID> getApproverUserIds() {
        return approverUserIds;
    }

    public void setApproverUserIds(Set<UUID> approverUserIds) {
        this.approverUserIds = approverUserIds == null ? new HashSet<>() : new HashSet<>(approverUserIds);
    }
}
