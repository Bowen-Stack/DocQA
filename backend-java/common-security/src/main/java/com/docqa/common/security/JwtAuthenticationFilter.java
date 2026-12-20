package com.docqa.common.security;

import com.fasterxml.jackson.databind.ObjectMapper;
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
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * 边缘服务的 Bearer 门禁基类：<strong>默认拦截</strong> {@code /api/v1/} 下的全部请求，
 * 只放行预检与 {@link PublicPaths} 登记的免 Bearer 端点；白名单要人记得来登记，
 * 默认拦截则由结构本身保证新端点落到鉴权一侧。
 *
 * <p>子类只需要（1）自行加 {@code @Component}/{@code @Order} 注册为 Bean，
 * （2）覆盖 {@link #authorize(HttpServletRequest, AuthenticatedUser)} 添加服务特有的角色路径规则。
 * 身份属性、租户上下文与 401/403 的 ProblemDetail 输出形态在基类统一，避免两个服务各写一份再漂移。
 */
public abstract class JwtAuthenticationFilter extends OncePerRequestFilter {

    public static final String USER_ID_ATTRIBUTE = "docqa.userId";
    public static final String ROLES_ATTRIBUTE = "docqa.roles";

    /** 业务 API 的统一前缀；{@code /actuator/**} 等非 API 路径不在此门禁之内。 */
    private static final String API_PATH_PREFIX = "/api/v1/";

    private final JwtAuthenticator jwtAuthenticator;
    private final ObjectMapper objectMapper;

    protected JwtAuthenticationFilter(JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper) {
        this.jwtAuthenticator = jwtAuthenticator;
        this.objectMapper = objectMapper;
    }

    @Override
    public boolean shouldNotFilter(HttpServletRequest request) {
        String path = request.getRequestURI();
        if ("OPTIONS".equalsIgnoreCase(request.getMethod())) {
            return true;
        }
        if (!path.startsWith(API_PATH_PREFIX)) {
            return true;
        }
        return PublicPaths.isBearerExempt(path);
    }

    /**
     * 认证通过后、进入业务链前的授权钩子。返回非 null 错误码表示拒绝该请求；
     * 默认放行（只做认证，不做路径级角色约束）。
     */
    protected ErrorCode authorize(HttpServletRequest request, AuthenticatedUser user) {
        return null;
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain filterChain) throws ServletException, IOException {
        try {
            AuthenticatedUser user = jwtAuthenticator.authenticateIdentity(
                    request.getHeader(HttpHeaders.AUTHORIZATION));
            ErrorCode denied = authorize(request, user);
            if (denied != null) {
                writeProblem(request, response, denied);
                return;
            }
            request.setAttribute(USER_ID_ATTRIBUTE, user.userId());
            request.setAttribute(ROLES_ATTRIBUTE, user.roles());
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

    protected final void writeProblem(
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
