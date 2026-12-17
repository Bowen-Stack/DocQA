package com.docqa.agentgateway.web;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.agentgateway.config.AdminProperties;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.security.AuthenticatedUser;
import com.docqa.common.security.JwtAuthenticator;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;

/**
 * 网关的 Bearer 门禁：认证、租户上下文透传与 401 Problem 形态来自公共基类，
 * 这里只保留网关特有的平台运维路径规则——全局 kill switch 仅平台运维可操作，
 * 其余 {@code /api/v1/admin/**} 需要 ADMIN 角色。
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class JwtAuthenticationFilter extends com.docqa.common.security.JwtAuthenticationFilter {

    static final String ADMIN_PATH_PREFIX = "/api/v1/admin/";
    static final String GLOBAL_KILL_SWITCH_PATH = "/api/v1/admin/ai/controls";

    private final AdminProperties adminProperties;

    public JwtAuthenticationFilter(
            JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper, AdminProperties adminProperties) {
        super(jwtAuthenticator, objectMapper);
        this.adminProperties = adminProperties;
    }

    @Override
    protected ErrorCode authorize(HttpServletRequest request, AuthenticatedUser user) {
        String path = request.getRequestURI();
        // Only the exact un-suffixed route is platform-wide. The /tenant subresource
        // remains available to tenant administrators; unknown subresources still
        // require ADMIN and are ultimately rejected by the controller route table.
        if (path.equals(GLOBAL_KILL_SWITCH_PATH) || path.equals(GLOBAL_KILL_SWITCH_PATH + "/")) {
            return adminProperties.isPlatformOperator(user.userId()) ? null : ErrorCode.USR_FORBIDDEN_001;
        }
        if (path.startsWith(ADMIN_PATH_PREFIX) && !user.isAdmin()) {
            return ErrorCode.USR_FORBIDDEN_001;
        }
        return null;
    }
}
