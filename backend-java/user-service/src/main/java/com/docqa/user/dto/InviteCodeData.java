package com.docqa.user.dto;

import com.docqa.user.domain.InviteCodeStatus;
import com.docqa.user.domain.UserRole;
import java.time.Instant;
import java.util.UUID;

/** 邀请码列表项：明文邀请码永不出现在这里，只返回打码后的 codePrefix。 */
public record InviteCodeData(
        UUID inviteCodeId,
        String maskedCode,
        UserRole role,
        int maxUses,
        int usedCount,
        InviteCodeStatus status,
        Instant expiresAt,
        UUID createdBy,
        Instant createdAt,
        Instant revokedAt) {
}