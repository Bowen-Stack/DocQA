package com.docqa.agentgateway.web;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Enumeration;
import java.util.List;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * 把真实对端地址追加到 {@code X-Forwarded-For}（DQ5-01）。
 *
 * <p>spring-cloud-gateway-mvc 转发时只原样透传请求头，不会像 WebFlux 网关那样自动把
 * 客户端地址追加进 XFF。因此 user-service 看到的 {@code remoteAddr} 恒为网关地址，若未
 * 显式配置可信代理，其「来源 IP」限流维度会塌缩成全站共享一个桶。本过滤器把网关看到的
 * 对端地址（客户端，或更上游的可信代理）追加到 XFF 最右，使下游 {@code ClientIpResolver}
 * 的「从右向左跳过可信代理」算法能取到真实客户端。
 *
 * <p>配套：user-service 的 {@code DOCQA_TRUSTED_PROXIES} 必须登记网关（及更上游代理）的
 * 内网地址，XFF 解析才会生效；直接来自公网的请求仍可能伪造 XFF 最左跳，但最右一跳是网关
 * 追加的、无法伪造的对端地址。
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class ForwardedForAppenderFilter extends OncePerRequestFilter {

    static final String FORWARDED_FOR = "X-Forwarded-For";

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        String remote = request.getRemoteAddr();
        if (remote == null || remote.isBlank()) {
            chain.doFilter(request, response);
            return;
        }
        String existing = request.getHeader(FORWARDED_FOR);
        String appended = (existing == null || existing.isBlank())
                ? remote
                : existing + ", " + remote;
        chain.doFilter(new HeaderOverrideRequest(request, FORWARDED_FOR, appended), response);
    }

    /** 只覆盖指定 header 的包装请求；其余 header 与方法原样透传。 */
    private static final class HeaderOverrideRequest extends HttpServletRequestWrapper {

        private final String headerName;
        private final String headerValue;

        HeaderOverrideRequest(HttpServletRequest request, String headerName, String headerValue) {
            super(request);
            this.headerName = headerName;
            this.headerValue = headerValue;
        }

        @Override
        public String getHeader(String name) {
            if (headerName.equalsIgnoreCase(name)) {
                return headerValue;
            }
            return super.getHeader(name);
        }

        @Override
        public Enumeration<String> getHeaders(String name) {
            if (headerName.equalsIgnoreCase(name)) {
                return Collections.enumeration(List.of(headerValue));
            }
            return super.getHeaders(name);
        }

        @Override
        public Enumeration<String> getHeaderNames() {
            List<String> names = new ArrayList<>();
            Enumeration<String> original = super.getHeaderNames();
            boolean present = false;
            while (original.hasMoreElements()) {
                String name = original.nextElement();
                names.add(name);
                if (headerName.equalsIgnoreCase(name)) {
                    present = true;
                }
            }
            if (!present) {
                names.add(headerName);
            }
            return Collections.enumeration(names);
        }
    }
}
