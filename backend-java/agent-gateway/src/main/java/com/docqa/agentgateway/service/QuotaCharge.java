package com.docqa.agentgateway.service;

import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 一次问答请求的配额预扣状态，保证结算/退还/释放最多发生一次，且模型已生成内容后不再退还问答次数。
 *
 * <p>三个终态互斥：{@link #claimRefund()}（未生成内容且失败：释放预占并退还 1 次问答）、
 * {@link #claimSettlement()}（成功拿到回答：按真实 token 结算）、{@link #claimRelease()}
 * （已生成内容但未成功结束：只释放 token 预占，不退还问答次数）。
 */
final class QuotaCharge {

    private static final QuotaCharge NONE = new QuotaCharge(false);

    private final boolean reserved;
    private final AtomicBoolean contentGenerated = new AtomicBoolean(false);
    private final AtomicBoolean finalized = new AtomicBoolean(false);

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

    /** 模型尚未生成内容、且本次预扣还没结算/退还时原子领取退还资格。 */
    boolean claimRefund() {
        return reserved && !contentGenerated.get() && finalized.compareAndSet(false, true);
    }

    /** 成功拿到回答（含缓存命中）时原子领取结算资格。 */
    boolean claimSettlement() {
        return reserved && finalized.compareAndSet(false, true);
    }

    /** 失败或客户端断开但不再满足退还条件时，原子领取「只释放预占、不退问答次数」资格。 */
    boolean claimRelease() {
        return reserved && finalized.compareAndSet(false, true);
    }
}
