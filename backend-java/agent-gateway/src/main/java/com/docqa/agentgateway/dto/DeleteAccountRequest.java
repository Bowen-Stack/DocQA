package com.docqa.agentgateway.dto;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;

/** 用户注销账号前的口令确认。 */
public record DeleteAccountRequest(
        @NotBlank @Size(max = 256) String currentPassword) {
}
