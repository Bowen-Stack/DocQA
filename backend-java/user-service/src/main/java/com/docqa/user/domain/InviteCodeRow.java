package com.docqa.user.domain;

import java.time.Instant;
import java.util.UUID;

/** 邀请码行。只携带摘要与展示前缀，明文不进入领域对象，避免被日志或响应意外序列化。 */
public record InviteCodeRow(
        UUID id,
        UUID tenantId,
        String codeHash,
        String codePrefix,
        UserRole role,
        int maxUses,
        int usedCount,
        Instant expiresAt,
        UUID createdBy,
        boolean revoked,
        Instant revokedAt,
        UUID revokedBy,
        Instant createdAt) {

    public InviteCodeStatus statusAt(Instant now) {
        return InviteCodeStatus.of(revoked, expiresAt, usedCount, maxUses, now);
    }

    public InviteCodeRow revokedBy(UUID adminId, Instant now) {
        return new InviteCodeRow(
                id,
                tenantId,
                codeHash,
                codePrefix,
                role,
                maxUses,
                usedCount,
                expiresAt,
                createdBy,
                true,
                now,
                adminId,
                createdAt);
    }
}