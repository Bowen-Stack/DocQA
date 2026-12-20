package com.docqa.document.service;

import com.docqa.common.quota.QuotaUsageKeys;
import java.time.Clock;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

/**
 * 把文档解析/向量化的 embedding token 成本记入用户的当日配额账本（DQ-18）。
 *
 * <p>无论网关是否把辅助成本计入配额上限，这里都先记录到
 * {@code agent:quota:usage:{userId}:{day}} 的 {@code embeddingTokens} 字段；
 * 是否参与上限检查由网关的 {@code docqa.agent.auxiliary-tokens-counted} 决定。
 * 记账失败只记日志，不影响已经成功的解析结果。
 */
@Component
public class QuotaUsageRecorder {

    private static final Logger LOGGER = LoggerFactory.getLogger(QuotaUsageRecorder.class);

    private static final DefaultRedisScript<Long> RECORD_SCRIPT = new DefaultRedisScript<>("""
            local value = redis.call('HINCRBY', KEYS[1], 'embeddingTokens', ARGV[1])
            if redis.call('TTL', KEYS[1]) < 0 then
              redis.call('EXPIRE', KEYS[1], ARGV[2])
            end
            return value
            """, Long.class);

    private final StringRedisTemplate redisTemplate;
    private final Clock clock;

    public QuotaUsageRecorder(StringRedisTemplate redisTemplate, Clock clock) {
        this.redisTemplate = redisTemplate;
        this.clock = clock;
    }

    public void recordEmbeddingTokens(UUID userId, long tokens) {
        if (userId == null || tokens <= 0) {
            return;
        }
        LocalDate day = clock.instant().atZone(ZoneOffset.UTC).toLocalDate();
        try {
            redisTemplate.execute(
                    RECORD_SCRIPT,
                    List.of(QuotaUsageKeys.key(userId, day)),
                    String.valueOf(tokens),
                    String.valueOf(QuotaUsageKeys.TTL_SECONDS));
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to record embedding quota usage: userId={}, tokens={}", userId, tokens);
        }
    }
}
