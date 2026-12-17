package com.docqa.common.security;

import java.util.Set;
import java.util.UUID;

/**
 * 已验签令牌的身份视图。userId 与 tenantId 均来自令牌声明，不接受外部传参；
 * roles 只保留字符串元素，未知角色忽略。只需身份的服务可用两参构造（roles 为空集）。
 */
public record AuthenticatedUser(UUID userId, UUID tenantId, Set<String> roles) {

    public static final String ADMIN = "ADMIN";

    public AuthenticatedUser {
        roles = roles == null ? Set.of() : Set.copyOf(roles);
    }

    public AuthenticatedUser(UUID userId, UUID tenantId) {
        this(userId, tenantId, Set.of());
    }

    public boolean isAdmin() {
        return roles.contains(ADMIN);
    }
}
