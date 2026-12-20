package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.dto.AiQuota;
import com.docqa.agentgateway.repository.AiQuotaRepository;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.trace.TraceIdContext;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

@Component
public class QuotaGuard {

    private static final Logger LOGGER = LoggerFactory.getLogger(QuotaGuard.class);

    private final AiQuotaRepository quotaRepository;
    private final QuotaUsageStore usageStore;
    private final AgentProperties properties;
    private final Clock clock;

    public QuotaGuard(
            AiQuotaRepository quotaRepository,
            QuotaUsageStore usageStore,
            AgentProperties properties,
            Clock clock) {
        this.quotaRepository = quotaRepository;
        this.usageStore = usageStore;
        this.properties = properties;
        this.clock = clock;
    }

    /**
     * 问答准入闸：按主键读当日覆盖；缺行时使用配置的默认配额（DQ-18），默认配额允许为空
     * 表示不设上限。token 检查会预占本次请求的估算用量，并发请求在结算前也占用额度。
     */
    public void reserve(UUID userId) {
        AiQuota quota = quotaRepository.findByUserId(TenantContext.require(), userId).orElse(null);
        Long questionLimit = quota == null ? properties.getDefaultDailyQuestionLimit() : quota.dailyQuestionLimit();
        Long tokenLimit = quota == null ? properties.getDefaultDailyTokenLimit() : quota.dailyTokenLimit();
        boolean allowed = usageStore.tryReserve(
                userId,
                currentDay(),
                questionLimit,
                tokenLimit,
                properties.getQuotaReservationTokens(),
                properties.isAuxiliaryTokensCounted());
        if (!allowed) {
            throw new QuotaExceededException(secondsUntilNextUtcMidnight());
        }
    }

    /**
     * 成功结算：预占转为真实用量，并记录重排等辅助 token。计量写失败不能吞掉已经生成的回答，
     * 只记录告警（与缓存写失败同一姿态）。
     */
    public void settle(UUID userId, long tokens, long rerankTokens) {
        try {
            usageStore.settle(
                    userId, currentDay(), properties.getQuotaReservationTokens(),
                    Math.max(0L, tokens), Math.max(0L, rerankTokens));
        } catch (RuntimeException ex) {
            LOGGER.warn(
                    "Unable to settle quota token usage: traceId={}, tokens={}",
                    TraceIdContext.current(),
                    tokens);
        }
    }

    /** 只释放 token 预占，不退还问答次数（已生成内容后失败或客户端主动停止）。 */
    public void release(UUID userId) {
        try {
            usageStore.release(userId, currentDay(), properties.getQuotaReservationTokens(), false);
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to release quota reservation: traceId={}", TraceIdContext.current());
        }
    }

    /**
     * 请求在真正开始执行之前失败（或尚未生成任何内容）时退还预扣的 1 次问答并释放预占。
     * 退还失败只记告警，不能反过来覆盖调用方正在抛出的业务异常。
     */
    public void refund(UUID userId) {
        try {
            usageStore.release(userId, currentDay(), properties.getQuotaReservationTokens(), true);
        } catch (RuntimeException ex) {
            LOGGER.warn(
                    "Unable to refund quota question: traceId={}",
                    TraceIdContext.current());
        }
    }

    private LocalDate currentDay() {
        return clock.instant().atZone(ZoneOffset.UTC).toLocalDate();
    }

    private long secondsUntilNextUtcMidnight() {
        Instant now = clock.instant();
        Instant nextMidnight = now.atZone(ZoneOffset.UTC)
                .toLocalDate()
                .plusDays(1)
                .atStartOfDay(ZoneOffset.UTC)
                .toInstant();
        return Math.max(1, Duration.between(now, nextMidnight).getSeconds());
    }
}
