package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.time.LocalDate;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;

@ExtendWith(MockitoExtension.class)
@SuppressWarnings("unchecked")
class RedisQuotaUsageStoreTest {

    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final LocalDate DAY = LocalDate.of(2026, 11, 3);
    private static final String KEY = "agent:quota:usage:" + USER_ID + ":2026-11-03";

    @Mock
    private StringRedisTemplate redisTemplate;

    private RedisQuotaUsageStore store;

    @BeforeEach
    void setUp() {
        store = new RedisQuotaUsageStore(redisTemplate);
    }

    @Test
    void reservesAQuestionAndTokenEstimateAtomicallyWithConcurrencyAwareLimit() {
        when(redisTemplate.execute(
                any(RedisScript.class), anyList(), anyString(), anyString(), anyString(), anyString(), anyString()))
                .thenReturn(1L);

        assertThat(store.tryReserve(USER_ID, DAY, 30L, 60_000L, 2_000L, true)).isTrue();

        ArgumentCaptor<RedisScript<Long>> script = ArgumentCaptor.forClass(RedisScript.class);
        verify(redisTemplate).execute(
                script.capture(), eq(List.of(KEY)), eq("30"), eq("60000"), eq("172800"), eq("2000"), eq("1"));
        String lua = String.valueOf(script.getValue().getScriptAsString());
        assertThat(lua)
                .contains("reservedTokens")
                .contains("embeddingTokens")
                .contains("rerankTokens")
                .contains("auxiliary + reserved + reserve) > tokenLimit");
    }

    @Test
    void treatsAbsentLimitsAsUnlimitedSentinelsAndCanExcludeAuxiliaryCost() {
        when(redisTemplate.execute(
                any(RedisScript.class), anyList(), anyString(), anyString(), anyString(), anyString(), anyString()))
                .thenReturn(1L);

        assertThat(store.tryReserve(USER_ID, DAY, null, null, 2_000L, false)).isTrue();

        verify(redisTemplate).execute(
                any(RedisScript.class), eq(List.of(KEY)), eq("-1"), eq("-1"), eq("172800"), eq("2000"), eq("0"));
    }

    @Test
    void reportsRefusalWhenTheScriptRejects() {
        when(redisTemplate.execute(
                any(RedisScript.class), anyList(), anyString(), anyString(), anyString(), anyString(), anyString()))
                .thenReturn(0L);

        assertThat(store.tryReserve(USER_ID, DAY, 30L, null, 2_000L, true)).isFalse();
    }

    @Test
    void failsClosedWhenTheScriptReturnsNothing() {
        when(redisTemplate.execute(
                any(RedisScript.class), anyList(), anyString(), anyString(), anyString(), anyString(), anyString()))
                .thenReturn(null);

        assertThatThrownBy(() -> store.tryReserve(USER_ID, DAY, 30L, null, 2_000L, true))
                .isInstanceOf(IllegalStateException.class);
    }

    @Test
    void settleMovesReservationToActualTokensAndRecordsRerankCost() {
        store.settle(USER_ID, DAY, 2_000L, 120L, 45L);

        ArgumentCaptor<RedisScript<Long>> script = ArgumentCaptor.forClass(RedisScript.class);
        verify(redisTemplate).execute(
                script.capture(), eq(List.of(KEY)), eq("120"), eq("45"), eq("2000"), eq("172800"));
        assertThat(String.valueOf(script.getValue().getScriptAsString()))
                .contains("HINCRBY', KEYS[1], 'tokens'")
                .contains("rerankTokens")
                .contains("reservedTokens");
    }

    @Test
    void releaseCanRefundTheQuestionWithoutGoingBelowZero() {
        store.release(USER_ID, DAY, 2_000L, true);

        ArgumentCaptor<RedisScript<Long>> script = ArgumentCaptor.forClass(RedisScript.class);
        verify(redisTemplate).execute(script.capture(), eq(List.of(KEY)), eq("2000"), eq("1"), eq("172800"));
        assertThat(String.valueOf(script.getValue().getScriptAsString()))
                .contains("if questions > 0 then")
                .contains("HINCRBY', KEYS[1], 'questions', -1")
                .contains("reservedTokens");
    }

    @Test
    void releaseWithoutRefundKeepsTheQuestionCount() {
        store.release(USER_ID, DAY, 2_000L, false);

        verify(redisTemplate).execute(
                any(RedisScript.class), eq(List.of(KEY)), eq("2000"), eq("0"), eq("172800"));
    }

    @Test
    void propagatesRedisFailures() {
        when(redisTemplate.execute(
                any(RedisScript.class), anyList(), anyString(), anyString(), anyString(), anyString(), anyString()))
                .thenThrow(new RedisConnectionFailureException("redis down"));

        assertThatThrownBy(() -> store.tryReserve(USER_ID, DAY, 30L, null, 2_000L, true))
                .isInstanceOf(RedisConnectionFailureException.class);
    }
}
