package com.docqa.user.dto;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;

/** 注销账号前再次确认当前口令（内部接口与网关契约共用）。 */
public record AccountPasswordRequest(
        @NotBlank @Size(max = 256) String currentPassword) {
}
