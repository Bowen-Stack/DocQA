package com.docqa.common.quota;

import java.time.LocalDate;
import java.util.UUID;

/**
 * 按用户日配额在 Redis 中的键与字段约定。网关与文档服务共用同一份常量，避免两边
 * 字段名漂移后「记录了向量化成本却永远读不到」。
 */
public final class QuotaUsageKeys {

    public static final String KEY_PREFIX = "agent:quota:usage:";
    public static final long TTL_SECONDS = 48L * 3600L;

    public static final String FIELD_QUESTIONS = "questions";
    public static final String FIELD_TOKENS = "tokens";
    public static final String FIELD_EMBEDDING_TOKENS = "embeddingTokens";
    public static final String FIELD_RERANK_TOKENS = "rerankTokens";
    public static final String FIELD_RESERVED_TOKENS = "reservedTokens";

    private QuotaUsageKeys() {
    }

    public static String key(UUID userId, LocalDate day) {
        return KEY_PREFIX + userId + ":" + day;
    }
}
