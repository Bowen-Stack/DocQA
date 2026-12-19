package com.docqa.agentgateway.service;

import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 一次问答请求的配额预扣状态，保证失败退还最多发生一次，且模型已生成内容后不再退还。
 */
final class QuotaCharge {

    private static final QuotaCharge NONE = new QuotaCharge(false);

    private final boolean reserved;
    private final AtomicBoolean contentGenerated = new AtomicBoolean(false);
    private final AtomicBoolean refunded = new AtomicBoolean(false);

    private QuotaCharge(boolean reserved) {
        this.reserved = reserved;
    }

    static QuotaCharge none() {
        return NONE;
    }

    static QuotaCharge reserved() {
        return new QuotaCharge(true);
    }

    void markContentGenerated() {
        if (reserved) {
            contentGenerated.set(true);
        }
    }

    /** 模型尚未生成内容、且本次预扣还没退过时原子领取退还资格。 */
    boolean claimRefund() {
        return reserved && !contentGenerated.get() && refunded.compareAndSet(false, true);
    }
}
