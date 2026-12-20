package com.docqa.document.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;

@ExtendWith(MockitoExtension.class)
@SuppressWarnings({"unchecked", "rawtypes"})
class QuotaUsageRecorderTest {

    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");

    @Mock
    private StringRedisTemplate redisTemplate;

    private QuotaUsageRecorder recorder;

    @BeforeEach
    void setUp() {
        recorder = new QuotaUsageRecorder(
                redisTemplate, Clock.fixed(Instant.parse("2026-12-20T10:00:00Z"), ZoneOffset.UTC));
    }

    @Test
    void recordsEmbeddingTokensIntoTheSharedDailyQuotaKey() {
        when(redisTemplate.execute(any(RedisScript.class), anyList(), anyString(), anyString())).thenReturn(120L);

        recorder.recordEmbeddingTokens(USER_ID, 120L);

        ArgumentCaptor<RedisScript<Long>> script = ArgumentCaptor.forClass(RedisScript.class);
        verify(redisTemplate).execute(
                script.capture(), eq(List.of("agent:quota:usage:" + USER_ID + ":2026-12-20")),
                eq("120"), eq("172800"));
        assertThat(String.valueOf(script.getValue().getScriptAsString()))
                .contains("embeddingTokens")
                .contains("EXPIRE");
    }

    @Test
    void skipsNonPositiveOrMissingUserWithoutTouchingRedis() {
        recorder.recordEmbeddingTokens(USER_ID, 0L);
        recorder.recordEmbeddingTokens(USER_ID, -3L);
        recorder.recordEmbeddingTokens(null, 10L);

        verify(redisTemplate, never()).execute(any(RedisScript.class), anyList(), anyString(), anyString());
    }

    @Test
    void redisFailuresAreLoggedWithoutBreakingTheParseResult() {
        doThrow(new IllegalStateException("redis down"))
                .when(redisTemplate).execute(any(RedisScript.class), anyList(), anyString(), anyString());

        recorder.recordEmbeddingTokens(USER_ID, 50L);

        verify(redisTemplate).execute(any(RedisScript.class), anyList(), anyString(), anyString());
    }
}
