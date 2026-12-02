package com.docqa.agentgateway.web;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.agentgateway.config.AdminProperties;
import com.docqa.agentgateway.service.AuthenticatedUser;
import com.docqa.agentgateway.service.JwtAuthenticator;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.error.ProblemDetailFactory;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.web.PublicPaths;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.List;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class JwtAuthenticationFilter extends OncePerRequestFilter {

    public static final String USER_ID_ATTRIBUTE = "docqa.userId";

    static final String ADMIN_PATH_PREFIX = "/api/v1/admin/";
    static final String GLOBAL_KILL_SWITCH_PATH = "/api/v1/admin/ai/controls";

    private final JwtAuthenticator jwtAuthenticator;
    private final ObjectMapper objectMapper;
    private final AdminProperties adminProperties;

    public JwtAuthenticationFilter(
            JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper, AdminProperties adminProperties) {
        this.jwtAuthenticator = jwtAuthenticator;
        this.objectMapper = objectMapper;
        this.adminProperties = adminProperties;
    }

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String path = request.getRequestURI();
        if ("OPTIONS".equalsIgnoreCase(request.getMethod())) {
            return true;
        }
        if (!path.startsWith("/api/v1/")) {
            return true;
        }
        return PublicPaths.isBearerExempt(path);
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain filterChain) throws ServletException, IOException {
        try {
            AuthenticatedUser user = jwtAuthenticator.authenticateIdentity(
                    request.getHeader(HttpHeaders.AUTHORIZATION));
            String path = request.getRequestURI();

            // Only the exact un-suffixed route is platform-wide. The /tenant subresource
            // remains available to tenant administrators; unknown subresources still
            // require ADMIN and are ultimately rejected by the controller route table.
            if (path.equals(GLOBAL_KILL_SWITCH_PATH) || path.equals(GLOBAL_KILL_SWITCH_PATH + "/")) {
                if (!adminProperties.isPlatformOperator(user.userId())) {
                    writeProblem(request, response, ErrorCode.USR_FORBIDDEN_001);
                    return;
                }
            } else if (path.startsWith(ADMIN_PATH_PREFIX) && !user.isAdmin()) {
                writeProblem(request, response, ErrorCode.USR_FORBIDDEN_001);
                return;
            }

            request.setAttribute(USER_ID_ATTRIBUTE, user.userId());
            request.setAttribute(TenantContext.REQUEST_ATTRIBUTE, user.tenantId());
            TenantContext.set(user.tenantId());
            try {
                filterChain.doFilter(request, response);
            } finally {
                TenantContext.clear();
            }
        } catch (BusinessException ex) {
            writeProblem(request, response, ErrorCode.USR_AUTH_001);
        }
    }

    private void writeProblem(
            HttpServletRequest request,
            HttpServletResponse response,
            ErrorCode errorCode) throws IOException {
        ProblemDetail problem = ProblemDetailFactory.create(
                errorCode,
                null,
                List.of(),
                request.getRequestURI());
        response.setStatus(errorCode.status().value());
        response.setContentType(MediaType.APPLICATION_PROBLEM_JSON_VALUE);
        objectMapper.writeValue(response.getOutputStream(), problem);
    }
}
