package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/** 并发收尾只能有一个终态：结算/退还/释放互斥，且已生成内容后不能退还问答次数。 */
class QuotaChargeTest {

    @Test
    void concurrentRefundClaimsHappenOnlyOnce() throws Exception {
        QuotaCharge charge = QuotaCharge.reserved();
        ExecutorService pool = Executors.newFixedThreadPool(8);
        CountDownLatch start = new CountDownLatch(1);
        AtomicInteger claims = new AtomicInteger();
        try {
            Future<?>[] futures = new Future<?>[8];
            for (int i = 0; i < futures.length; i++) {
                futures[i] = pool.submit(() -> {
                    start.await();
                    if (charge.claimRefund()) {
                        claims.incrementAndGet();
                    }
                    return null;
                });
            }
            start.countDown();
            for (Future<?> future : futures) {
                future.get();
            }
        } finally {
            pool.shutdownNow();
        }
        assertThat(claims).hasValue(1);
        assertThat(charge.claimSettlement()).isFalse();
        assertThat(charge.claimRelease()).isFalse();
    }

    @Test
    void contentGeneratedBlocksRefundButAllowsSettlementOrRelease() {
        QuotaCharge settled = QuotaCharge.reserved();
        settled.markContentGenerated();
        assertThat(settled.claimRefund()).isFalse();
        assertThat(settled.claimSettlement()).isTrue();
        assertThat(settled.claimRelease()).isFalse();

        QuotaCharge released = QuotaCharge.reserved();
        released.markContentGenerated();
        assertThat(released.claimRefund()).isFalse();
        assertThat(released.claimRelease()).isTrue();
        assertThat(released.claimSettlement()).isFalse();
    }

    @Test
    void unorderedChargeNeverClaimsAnything() {
        QuotaCharge none = QuotaCharge.none();
        assertThat(none.claimRefund()).isFalse();
        assertThat(none.claimSettlement()).isFalse();
        assertThat(none.claimRelease()).isFalse();
    }
}
