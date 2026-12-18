package com.docqa.agentgateway.config;

import java.time.Duration;
import java.util.Arrays;
import java.util.List;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.cors.CorsConfiguration;
import org.springframework.web.cors.UrlBasedCorsConfigurationSource;
import org.springframework.web.filter.CorsFilter;

/**
 * 全链路唯一 CORS 出口。默认白名单为空，同源部署不返回任何跨域授权头；
 * 只有部署显式配置精确 Origin 才允许浏览器携凭据跨域，避免 "*" + credentials 的伪配置。
 */
@Configuration
public class GatewayCorsConfiguration {

    private final String allowedOrigins;

    public GatewayCorsConfiguration(@Value("${docqa.cors.allowed-origins:}") String allowedOrigins) {
        this.allowedOrigins = allowedOrigins;
    }

    @Bean
    public CorsFilter corsFilter() {
        List<String> origins = Arrays.stream(allowedOrigins.split(","))
                .map(String::trim)
                .filter(value -> !value.isEmpty())
                .distinct()
                .toList();
        if (origins.contains("*")) {
            throw new IllegalArgumentException("docqa.cors.allowed-origins requires exact origins, not '*'");
        }
        CorsConfiguration configuration = new CorsConfiguration();
        configuration.setAllowedOrigins(origins);
        configuration.setAllowedMethods(List.of("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"));
        configuration.setAllowedHeaders(List.of("*"));
        // 凭据只在非空精确白名单内开启；空配置保持同源语义，不引入跨域 Cookie 面。
        configuration.setAllowCredentials(!origins.isEmpty());
        configuration.setMaxAge(Duration.ofMinutes(30));
        UrlBasedCorsConfigurationSource source = new UrlBasedCorsConfigurationSource();
        source.registerCorsConfiguration("/**", configuration);
        return new CorsFilter(source);
    }
}
