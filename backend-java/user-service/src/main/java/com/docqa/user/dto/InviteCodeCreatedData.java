package com.docqa.user.dto;

import com.docqa.user.domain.InviteCodeStatus;
import com.docqa.user.domain.UserRole;
import java.time.Instant;
import java.util.UUID;

/** 生成邀请码的一次性响应：仅本次携带明文 code，后续列表与其他接口都不再返回它。 */
public record InviteCodeCreatedData(
        UUID inviteCodeId,
        String code,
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