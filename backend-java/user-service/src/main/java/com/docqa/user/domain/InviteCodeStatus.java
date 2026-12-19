package com.docqa.user.domain;

import java.time.Instant;

/** 邀请码展示状态；由吊销位、过期时间与使用次数即时推导，不单独落库。 */
public enum InviteCodeStatus {
    ACTIVE,
    REVOKED,
    EXPIRED,
    EXHAUSTED;

    public static InviteCodeStatus of(boolean revoked, Instant expiresAt, int usedCount, int maxUses, Instant now) {
        if (revoked) {
            return REVOKED;
        }
        if (expiresAt == null || !expiresAt.isAfter(now)) {
            return EXPIRED;
        }
        if (usedCount >= maxUses) {
            return EXHAUSTED;
        }
        return ACTIVE;
    }
}