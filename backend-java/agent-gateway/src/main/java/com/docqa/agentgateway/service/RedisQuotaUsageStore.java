package com.docqa.agentgateway.service;

import com.docqa.common.quota.QuotaUsageKeys;
import java.time.LocalDate;
import java.util.List;
import java.util.UUID;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

@Component
public class RedisQuotaUsageStore implements QuotaUsageStore {

    static final String KEY_PREFIX = QuotaUsageKeys.KEY_PREFIX;
    static final long TTL_SECONDS = QuotaUsageKeys.TTL_SECONDS;

    /**
     * 准入脚本：questions 自增 1 与 token 预占在同一段 Lua 里完成。
     * token 检查把已用 token、辅助成本（embedding/rerank，按开关决定是否计入）与在途预占
     * 一起相加，并发请求因此不会都看到同一个旧值而越过上限。
     */
    private static final DefaultRedisScript<Long> RESERVE_SCRIPT = new DefaultRedisScript<>("""
            local questions = tonumber(redis.call('HGET', KEYS[1], 'questions') or '0')
            local tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens') or '0')
            local reserved = tonumber(redis.call('HGET', KEYS[1], 'reservedTokens') or '0')
            local auxiliary = 0
            if ARGV[5] == '1' then
              auxiliary = tonumber(redis.call('HGET', KEYS[1], 'embeddingTokens') or '0')
                + tonumber(redis.call('HGET', KEYS[1], 'rerankTokens') or '0')
            end
            local questionLimit = tonumber(ARGV[1])
            local tokenLimit = tonumber(ARGV[2])
            local reserve = tonumber(ARGV[4])
            if questionLimit >= 0 and questions >= questionLimit then
              return 0
            end
            if tokenLimit >= 0 and (tokens + auxiliary + reserved + reserve) > tokenLimit then
              return 0
            end
            redis.call('HINCRBY', KEYS[1], 'questions', 1)
            redis.call('HINCRBY', KEYS[1], 'reservedTokens', reserve)
            redis.call('EXPIRE', KEYS[1], ARGV[3])
            return 1
            """, Long.class);

    private static final DefaultRedisScript<Long> SETTLE_SCRIPT = new DefaultRedisScript<>("""
            redis.call('HINCRBY', KEYS[1], 'tokens', ARGV[1])
            if tonumber(ARGV[2]) > 0 then
              redis.call('HINCRBY', KEYS[1], 'rerankTokens', ARGV[2])
            end
            local reserved = tonumber(redis.call('HGET', KEYS[1], 'reservedTokens') or '0')
            local next = reserved - tonumber(ARGV[3])
            if next < 0 then next = 0 end
            redis.call('HSET', KEYS[1], 'reservedTokens', next)
            redis.call('EXPIRE', KEYS[1], ARGV[4])
            return 1
            """, Long.class);

    private static final DefaultRedisScript<Long> RELEASE_SCRIPT = new DefaultRedisScript<>("""
            local reserved = tonumber(redis.call('HGET', KEYS[1], 'reservedTokens') or '0')
            local next = reserved - tonumber(ARGV[1])
            if next < 0 then next = 0 end
            redis.call('HSET', KEYS[1], 'reservedTokens', next)
            if ARGV[2] == '1' then
              local questions = tonumber(redis.call('HGET', KEYS[1], 'questions') or '0')
              if questions > 0 then
                redis.call('HINCRBY', KEYS[1], 'questions', -1)
              end
            end
            redis.call('EXPIRE', KEYS[1], ARGV[3])
            return 1
            """, Long.class);

    private final StringRedisTemplate redisTemplate;

    public RedisQuotaUsageStore(StringRedisTemplate redisTemplate) {
        this.redisTemplate = redisTemplate;
    }

    @Override
    public boolean tryReserve(
            UUID userId,
            LocalDate day,
            Long questionLimit,
            Long tokenLimit,
            long reservedTokens,
            boolean auxiliaryCounted) {
        Long allowed = redisTemplate.execute(
                RESERVE_SCRIPT,
                List.of(key(userId, day)),
                limitArg(questionLimit),
                limitArg(tokenLimit),
                String.valueOf(TTL_SECONDS),
                String.valueOf(Math.max(0L, reservedTokens)),
                auxiliaryCounted ? "1" : "0");
        if (allowed == null) {
            throw new IllegalStateException("Quota reserve script returned no result");
        }
        return allowed == 1L;
    }

    @Override
    public void settle(UUID userId, LocalDate day, long reservedTokens, long actualTokens, long rerankTokens) {
        redisTemplate.execute(
                SETTLE_SCRIPT,
                List.of(key(userId, day)),
                String.valueOf(Math.max(0L, actualTokens)),
                String.valueOf(Math.max(0L, rerankTokens)),
                String.valueOf(Math.max(0L, reservedTokens)),
                String.valueOf(TTL_SECONDS));
    }

    @Override
    public void release(UUID userId, LocalDate day, long reservedTokens, boolean refundQuestion) {
        redisTemplate.execute(
                RELEASE_SCRIPT,
                List.of(key(userId, day)),
                String.valueOf(Math.max(0L, reservedTokens)),
                refundQuestion ? "1" : "0",
                String.valueOf(TTL_SECONDS));
    }

    static String key(UUID userId, LocalDate day) {
        return QuotaUsageKeys.key(userId, day);
    }

    private static String limitArg(Long limit) {
        return String.valueOf(limit == null ? -1L : limit);
    }
}
