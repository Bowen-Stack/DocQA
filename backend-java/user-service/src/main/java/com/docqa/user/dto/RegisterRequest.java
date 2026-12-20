package com.docqa.user.dto;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;

/**
 * 注册请求。格式问题返回 400，口令强度问题由 PasswordPolicy 返回 422，两类错误刻意分开。
 * 用户名允许大写输入，服务端统一小写归一后按大小写不敏感判重。
 * tenantSlug 可选：决定新账号归属哪个租户，缺省为默认租户。
 * inviteCode 可选：仅在 invite 注册模式下使用；open 模式忽略，closed 模式统一拒绝。
 */
public record RegisterRequest(
        @NotBlank
        @Pattern(regexp = "^[A-Za-z0-9_.-]{3,32}$")
        String username,

        @NotBlank
        String password,

        @Pattern(regexp = "^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
        @Size(max = 64) String tenantSlug,

        @Size(max = 64) String inviteCode) {

    /** 兼容的两参调用（测试与旧客户端）：不指定租户即默认租户。 */
    public RegisterRequest(String username, String password) {
        this(username, password, null, null);
    }

    /** 兼容的三参调用（既有测试与仍只传 tenantSlug 的客户端）。 */
    public RegisterRequest(String username, String password, String tenantSlug) {
        this(username, password, tenantSlug, null);
    }
}
