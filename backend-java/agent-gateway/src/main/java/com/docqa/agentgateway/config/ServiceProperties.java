package com.docqa.agentgateway.config;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import java.time.Duration;

/** 网关调用内部 Java 服务（账号注销编排、文档批量清理）的地址与共享令牌。 */
@org.springframework.boot.context.properties.ConfigurationProperties(prefix = "docqa.services")
@org.springframework.validation.annotation.Validated
public class ServiceProperties {

    @NotBlank
    private String userBaseUrl = "http://127.0.0.1:8081";

    @NotBlank
    private String documentBaseUrl = "http://127.0.0.1:8082";

    @NotNull
    private Duration timeout = Duration.ofSeconds(20);

    /** 与 user-service 的 DOCQA_AI_INTERNAL_TOKEN 同值；空表示本地兼容期不校验。 */
    private String internalToken = "";

    public String getUserBaseUrl() {
        return userBaseUrl;
    }

    public void setUserBaseUrl(String userBaseUrl) {
        this.userBaseUrl = userBaseUrl;
    }

    public String getDocumentBaseUrl() {
        return documentBaseUrl;
    }

    public void setDocumentBaseUrl(String documentBaseUrl) {
        this.documentBaseUrl = documentBaseUrl;
    }

    public Duration getTimeout() {
        return timeout;
    }

    public void setTimeout(Duration timeout) {
        this.timeout = timeout;
    }

    public String getInternalToken() {
        return internalToken;
    }

    public void setInternalToken(String internalToken) {
        this.internalToken = internalToken;
    }
}
