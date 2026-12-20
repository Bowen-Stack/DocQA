package com.docqa.user.dto;

import com.docqa.user.domain.UserRole;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotNull;
import java.time.Instant;

/** 管理员生成邀请码的请求：角色、最大使用次数与过期时刻。 */
public record CreateInviteCodeRequest(
        @NotNull
        UserRole role,

        @NotNull
        @Min(1)
        @Max(1000)
        Integer maxUses,

        @NotNull
        Instant expiresAt) {
}