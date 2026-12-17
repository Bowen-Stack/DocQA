package com.docqa.agentgateway.config;

import com.docqa.common.security.JwtAuthenticator;
import com.docqa.common.security.JwtProperties;
import com.docqa.common.security.TokenRevocationStore;
import java.time.Clock;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * 显式装配公共验签器：{@code JwtAuthenticator} 已移入 common-security（不在本服务的组件扫描根下），
 * 因此属性绑定与 Bean 定义都在这里声明，扫描范围保持只覆盖 {@code com.docqa.agentgateway}。
 */
@Configuration
@EnableConfigurationProperties(JwtProperties.class)
public class SecurityConfiguration {

    @Bean
    public JwtAuthenticator jwtAuthenticator(
            JwtProperties properties, Clock clock, TokenRevocationStore revocationStore) {
        return new JwtAuthenticator(properties, clock, revocationStore);
    }
}
