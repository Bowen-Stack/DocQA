package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.dto.AiQuota;
import com.docqa.agentgateway.repository.AiQuotaRepository;
import com.docqa.common.tenant.TenantContext;
import java.time.Clock;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class QuotaGuardTest {

    private static final UUID TENANT_ID = TenantContext.DEFAULT_TENANT_ID;
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final Instant NOW = Instant.parse("2026-11-03T10:00:00Z");
    private static final LocalDate DAY = LocalDate.of(2026, 11, 3);

    @Mock
    private AiQuotaRepository quotaRepository;
    @Mock
    private QuotaUsageStore usageStore;

    private final AgentProperties properties = new AgentProperties();

    @BeforeEach
    void setUp() {
        TenantContext.set(TENANT_ID);
    }

    @AfterEach
    void tearDown() {
        TenantContext.clear();
    }

    @Test
    void appliesDefaultQuotasAndReservesTokensWhenNoOverrideExists() {
        when(quotaRepository.findByUserId(TENANT_ID, USER_ID)).thenReturn(Optional.empty());
        when(usageStore.tryReserve(USER_ID, DAY, 100L, 500_000L, 2_000L, true)).thenReturn(true);
        QuotaGuard guard = guardAt(NOW);

        guard.reserve(USER_ID);

        verify(usageStore).tryReserve(USER_ID, DAY, 100L, 500_000L, 2_000L, true);
    }

    @Test
    void defaultQuotaAndReservationAndAuxiliarySwitchAreConfigurable() {
        properties.setDefaultDailyQuestionLimit(7L);
        properties.setDefaultDailyTokenLimit(null);
        properties.setQuotaReservationTokens(123L);
        properties.setAuxiliaryTokensCounted(false);
        when(quotaRepository.findByUserId(TENANT_ID, USER_ID)).thenReturn(Optional.empty());
        when(usageStore.tryReserve(USER_ID, DAY, 7L, null, 123L, false)).thenReturn(true);
        QuotaGuard guard = guardAt(NOW);

        guard.reserve(USER_ID);

        verify(usageStore).tryReserve(USER_ID, DAY, 7L, null, 123L, false);
    }

    @Test
    void forwardsTheConfiguredLimitsToTheStore() {
        when(quotaRepository.findByUserId(TENANT_ID, USER_ID)).thenReturn(Optional.of(quota(30L, 60_000L)));
        when(usageStore.tryReserve(USER_ID, DAY, 30L, 60_000L, 2_000L, true)).thenReturn(true);
        QuotaGuard guard = guardAt(NOW);

        guard.reserve(USER_ID);

        verify(usageStore).tryReserve(USER_ID, DAY, 30L, 60_000L, 2_000L, true);
    }

    @Test
    void rejectsWithRetryAfterUntilTheNextUtcMidnight() {
        when(quotaRepository.findByUserId(TENANT_ID, USER_ID)).thenReturn(Optional.of(quota(1L, null)));
        when(usageStore.tryReserve(eq(USER_ID), eq(DAY), eq(1L), eq(null), anyLong(), anyBoolean()))
                .thenReturn(false);
        QuotaGuard guard = guardAt(Instant.parse("2026-11-03T23:59:00Z"));

        assertThatThrownBy(() -> guard.reserve(USER_ID))
                .isInstanceOf(QuotaExceededException.class)
                .satisfies(ex -> {
                    QuotaExceededException quotaExceeded = (QuotaExceededException) ex;
                    assertThat(quotaExceeded.getRetryAfterSeconds()).isEqualTo(60);
                    assertThat(quotaExceeded.getDetail()).isEqualTo(QuotaExceededException.DETAIL);
                });
    }

    @Test
    void readsTheQuotaOnEveryReservation() {
        when(quotaRepository.findByUserId(TENANT_ID, USER_ID)).thenReturn(Optional.empty());
        when(usageStore.tryReserve(USER_ID, DAY, 100L, 500_000L, 2_000L, true)).thenReturn(true);
        QuotaGuard guard = guardAt(NOW);

        guard.reserve(USER_ID);
        guard.reserve(USER_ID);

        verify(quotaRepository, times(2)).findByUserId(TENANT_ID, USER_ID);
    }

    @Test
    void settlesActualTokensAndRerankCost() {
        QuotaGuard guard = guardAt(NOW);

        guard.settle(USER_ID, 120L, 40L);

        verify(usageStore).settle(USER_ID, DAY, 2_000L, 120L, 40L);
    }

    @Test
    void settlementFailureDoesNotDiscardAnAlreadyProducedAnswer() {
        doThrow(new IllegalStateException("redis down"))
                .when(usageStore).settle(eq(USER_ID), eq(DAY), anyLong(), anyLong(), anyLong());
        QuotaGuard guard = guardAt(NOW);

        assertThatCode(() -> guard.settle(USER_ID, 120L, 0L)).doesNotThrowAnyException();
    }

    @Test
    void releaseFreesReservationWithoutRefundingTheQuestion() {
        QuotaGuard guard = guardAt(NOW);

        guard.release(USER_ID);

        verify(usageStore).release(USER_ID, DAY, 2_000L, false);
    }

    @Test
    void releaseFailureIsLoggedWithoutThrowing() {
        doThrow(new IllegalStateException("redis down"))
                .when(usageStore).release(USER_ID, DAY, 2_000L, false);
        QuotaGuard guard = guardAt(NOW);

        assertThatCode(() -> guard.release(USER_ID)).doesNotThrowAnyException();
    }

    @Test
    void refundsTheReservedQuestionAndReleasesReservation() {
        QuotaGuard guard = guardAt(NOW);

        guard.refund(USER_ID);

        verify(usageStore).release(USER_ID, DAY, 2_000L, true);
    }

    @Test
    void refundFailureIsLoggedWithoutMaskingTheOriginalError() {
        doThrow(new IllegalStateException("redis down"))
                .when(usageStore).release(USER_ID, DAY, 2_000L, true);
        QuotaGuard guard = guardAt(NOW);

        assertThatCode(() -> guard.refund(USER_ID)).doesNotThrowAnyException();
    }

    private QuotaGuard guardAt(Instant instant) {
        return new QuotaGuard(quotaRepository, usageStore, properties, Clock.fixed(instant, ZoneOffset.UTC));
    }

    private static AiQuota quota(Long questionLimit, Long tokenLimit) {
        return new AiQuota(
                USER_ID, "zhang.wei", questionLimit, tokenLimit, NOW, ADMIN_ID);
    }
}
