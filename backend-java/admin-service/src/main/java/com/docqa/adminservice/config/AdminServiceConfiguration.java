package com.docqa.adminservice.config;

import com.docqa.common.error.ErrorCode;
import com.docqa.common.security.AuthenticatedUser;
import com.docqa.common.security.JwtAuthenticator;
import com.docqa.common.security.JwtProperties;
import com.docqa.common.security.TokenRevocationStore;
import com.docqa.common.web.GlobalExceptionHandler;
import com.docqa.common.web.TraceIdFilter;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Clock;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;

/** 管理服务装配：验签器、时钟、链路过滤器与 Python 管理代理客户端。 */
@Configuration
@EnableConfigurationProperties({JwtProperties.class, PythonProperties.class, ObservabilityProperties.class})
public class AdminServiceConfiguration {

    @Bean
    public Clock clock() {
        return Clock.systemUTC();
    }

    @Bean
    public TraceIdFilter traceIdFilter() {
        return new TraceIdFilter();
    }

    @Bean
    public GlobalExceptionHandler globalExceptionHandler() {
        return new GlobalExceptionHandler();
    }

    @Bean
    public JwtAuthenticator jwtAuthenticator(
            JwtProperties properties, Clock clock, TokenRevocationStore revocationStore) {
        return new JwtAuthenticator(properties, clock, revocationStore);
    }

    @Bean
    public WebClient pythonWebClient(
            WebClient.Builder builder,
            PythonProperties properties,
            @Value("${docqa.ai.internal-token:${DOCQA_AI_INTERNAL_TOKEN:}}") String internalToken) {
        WebClient.Builder configured = builder.baseUrl(properties.getBaseUrl());
        if (internalToken != null && !internalToken.isBlank()) {
            configured.defaultHeader("X-Internal-Token", internalToken);
        }
        return configured.build();
    }

    /** 管理面路径守卫：认证沿用公共过滤器，这里只补 ADMIN 角色约束。 */
    @Component
    @Order(Ordered.HIGHEST_PRECEDENCE + 10)
    public static class AdminJwtAuthenticationFilter
            extends com.docqa.common.security.JwtAuthenticationFilter {

        static final String ADMIN_PATH_PREFIX = "/api/v1/admin/";

        public AdminJwtAuthenticationFilter(
                JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper) {
            super(jwtAuthenticator, objectMapper);
        }

        @Override
        protected ErrorCode authorize(
                jakarta.servlet.http.HttpServletRequest request, AuthenticatedUser user) {
            String path = request.getRequestURI();
            if (path.startsWith(ADMIN_PATH_PREFIX) && !user.isAdmin()) {
                return ErrorCode.USR_FORBIDDEN_001;
            }
            return null;
        }
    }
}
