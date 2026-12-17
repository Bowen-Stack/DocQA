package com.docqa.common.security;

import jakarta.validation.constraints.NotBlank;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

/**
 * 平台 access token 的验签参数。agent-gateway 与 document-service 共用同一条 HS256 约定，
 * 参数解析仍由各服务显式 {@code @EnableConfigurationProperties(JwtProperties.class)} 注册。
 */
@Validated
@ConfigurationProperties(prefix = "docqa.jwt")
public class JwtProperties {

    @NotBlank
    private String issuer;

    @NotBlank
    private String audience;

    @NotBlank
    private String secret;

    public String getIssuer() {
        return issuer;
    }

    public void setIssuer(String issuer) {
        this.issuer = issuer;
    }

    public String getAudience() {
        return audience;
    }

    public void setAudience(String audience) {
        this.audience = audience;
    }

    public String getSecret() {
        return secret;
    }

    public void setSecret(String secret) {
        this.secret = secret;
    }
}
