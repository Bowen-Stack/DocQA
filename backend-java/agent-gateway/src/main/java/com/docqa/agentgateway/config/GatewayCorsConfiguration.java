package com.docqa.agentgateway.config;

import com.docqa.common.error.ErrorCode;
import com.docqa.common.error.ProblemDetailFactory;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.time.Duration;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.server.ServerHttpResponse;
import org.springframework.web.cors.CorsConfiguration;
import org.springframework.web.cors.DefaultCorsProcessor;
import org.springframework.web.cors.UrlBasedCorsConfigurationSource;
import org.springframework.web.filter.CorsFilter;

/**
 * 全链路唯一 CORS 出口。默认白名单为空，同源部署不返回任何跨域授权头；
 * 只有部署显式配置精确 Origin 才允许浏览器携凭据跨域，避免 "*" + credentials 的伪配置。
 */
@Configuration
public class GatewayCorsConfiguration {

    private static final ObjectMapper ERROR_MAPPER = new ObjectMapper();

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
        CorsFilter filter = new CorsFilter(source);
        filter.setCorsProcessor(new ProblemDetailCorsProcessor());
        return filter;
    }

    /**
     * 未命中允许来源时返回与全局异常处理一致的 ProblemDetail（含 status/code/detail），
     * 前端按现有 isProblemDetail 判据即可显示可读的中文提示，而不是「无法解析的错误（HTTP 403）」。
     */
    private static final class ProblemDetailCorsProcessor extends DefaultCorsProcessor {

        @Override
        protected void rejectRequest(ServerHttpResponse response) throws IOException {
            ProblemDetail problem = ProblemDetailFactory.create(ErrorCode.COM_CORS_001, null, List.of(), "/");
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("type", problem.getType().toString());
            payload.put("title", problem.getTitle());
            payload.put("status", problem.getStatus());
            payload.put("detail", problem.getDetail());
            payload.put("instance", problem.getInstance().toString());
            payload.put("code", ErrorCode.COM_CORS_001.code());
            payload.put("traceId", problem.getProperties().get("traceId"));
            response.setStatusCode(HttpStatus.FORBIDDEN);
            response.getHeaders().setContentType(MediaType.APPLICATION_PROBLEM_JSON);
            try {
                response.getBody().write(ERROR_MAPPER.writeValueAsBytes(payload));
                response.getBody().flush();
            } catch (JsonProcessingException ex) {
                throw new IOException("Unable to serialize CORS rejection", ex);
            }
        }
    }
}
