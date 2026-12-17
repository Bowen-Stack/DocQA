package com.docqa.document.web;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.common.security.JwtAuthenticator;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;

/**
 * 文档服务的 Bearer 门禁。判定形态与 {@code agent-gateway} 的同名过滤器共享同一基类：
 * <strong>默认拦截</strong>{@code /api/v1/} 下的全部请求，只放行预检与 {@code PublicPaths} 登记的免 Bearer 端点。
 *
 * <p>此处曾是「只拦已知前缀」的白名单（仅 {@code /api/v1/documents}），覆盖守卫也因此只能守住一条路径；
 * 白名单要人记得来登记，默认拦截则由结构本身保证新端点落到鉴权一侧。
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
public class JwtAuthenticationFilter extends com.docqa.common.security.JwtAuthenticationFilter {

    public JwtAuthenticationFilter(JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper) {
        super(jwtAuthenticator, objectMapper);
    }
}
