package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.ServiceProperties;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.netty.channel.ChannelOption;
import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.WebClientRequestException;
import reactor.netty.http.client.HttpClient;

/**
 * 网关 → user-service / document-service 的内部 HTTP 客户端，用于账号注销编排与文档批量清理。
 * 只携带调用者自己的 Bearer 令牌；内部账号端点额外带共享令牌。
 */
@Component
public class JavaServiceClient {

    private static final Logger LOGGER = LoggerFactory.getLogger(JavaServiceClient.class);
    private static final int MAX_ERROR_BODY = 4096;

    private final ServiceProperties properties;
    private final ObjectMapper objectMapper;
    private final WebClient client;

    public JavaServiceClient(ServiceProperties properties, ObjectMapper objectMapper, WebClient.Builder builder) {
        this.properties = properties;
        this.objectMapper = objectMapper;
        HttpClient httpClient = HttpClient.create()
                .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 3000)
                .responseTimeout(properties.getTimeout());
        this.client = builder.clone()
                .clientConnector(new ReactorClientHttpConnector(httpClient))
                .codecs(configurer -> configurer.defaultCodecs().maxInMemorySize(1024 * 1024))
                .build();
    }

    public void verifyAccountDeletion(String authorization, String currentPassword) {
        String body = writeBody(Map.of("currentPassword", currentPassword));
        postInternal(
                properties.getUserBaseUrl() + "/internal/account/verify",
                authorization,
                body,
                "账号服务暂不可用，请稍后重试。");
    }

    public List<String> deleteAccount(String authorization, String currentPassword) {
        String body = writeBody(Map.of("currentPassword", currentPassword));
        try {
            return client.post()
                    .uri(properties.getUserBaseUrl() + "/internal/account/delete")
                    .header(HttpHeaders.AUTHORIZATION, authorization)
                    .header("X-Internal-Token", properties.getInternalToken())
                    .contentType(MediaType.APPLICATION_JSON)
                    .accept(MediaType.APPLICATION_JSON)
                    .bodyValue(body)
                    .exchangeToMono(response -> {
                        if (response.statusCode().isError()) {
                            return response.bodyToMono(String.class)
                                    .defaultIfEmpty("")
                                    .flatMap(errorBody -> reactor.core.publisher.Mono.error(
                                            mapProblem(response.statusCode(), errorBody)));
                        }
                        List<String> cookies = response.headers().asHttpHeaders().get(HttpHeaders.SET_COOKIE);
                        return response.releaseBody()
                                .thenReturn(cookies == null ? List.<String>of() : List.copyOf(cookies));
                    })
                    .timeout(properties.getTimeout())
                    .block();
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.COM_INTERNAL_001, "账号服务暂不可用，请稍后重试。", ex);
        } catch (RuntimeException ex) {
            throw mapTransportError(ex, "账号服务暂不可用，请稍后重试。");
        }
    }

    public void purgeUserDocuments(String authorization) {
        try {
            client.delete()
                    .uri(properties.getDocumentBaseUrl() + "/api/v1/documents")
                    .header(HttpHeaders.AUTHORIZATION, authorization)
                    .accept(MediaType.APPLICATION_JSON)
                    .exchangeToMono(response -> {
                        if (response.statusCode().isError()) {
                            return response.bodyToMono(String.class)
                                    .defaultIfEmpty("")
                                    .flatMap(errorBody -> reactor.core.publisher.Mono.error(
                                            mapProblem(response.statusCode(), errorBody)));
                        }
                        return response.releaseBody().then();
                    })
                    .timeout(properties.getTimeout())
                    .block();
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.COM_INTERNAL_001, "文档服务暂不可用，账号未注销，请稍后重试。", ex);
        } catch (RuntimeException ex) {
            throw mapTransportError(ex, "文档服务暂不可用，账号未注销，请稍后重试。");
        }
    }

    private void postInternal(String url, String authorization, String body, String unavailableMessage) {
        try {
            client.post()
                    .uri(url)
                    .header(HttpHeaders.AUTHORIZATION, authorization)
                    .header("X-Internal-Token", properties.getInternalToken())
                    .contentType(MediaType.APPLICATION_JSON)
                    .accept(MediaType.APPLICATION_JSON)
                    .bodyValue(body)
                    .exchangeToMono(response -> {
                        if (response.statusCode().isError()) {
                            return response.bodyToMono(String.class)
                                    .defaultIfEmpty("")
                                    .flatMap(errorBody -> reactor.core.publisher.Mono.error(
                                            mapProblem(response.statusCode(), errorBody)));
                        }
                        return response.releaseBody().then();
                    })
                    .timeout(properties.getTimeout())
                    .block();
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.COM_INTERNAL_001, unavailableMessage, ex);
        } catch (RuntimeException ex) {
            throw mapTransportError(ex, unavailableMessage);
        }
    }

    private RuntimeException mapTransportError(RuntimeException ex, String unavailableMessage) {
        if (ex instanceof BusinessException businessException) {
            return businessException;
        }
        if (ex instanceof IllegalStateException && ex.getMessage() != null
                && ex.getMessage().toLowerCase().contains("timeout")) {
            return new BusinessException(ErrorCode.COM_INTERNAL_001, unavailableMessage, ex);
        }
        return new BusinessException(ErrorCode.COM_INTERNAL_001, unavailableMessage, ex);
    }

    private BusinessException mapProblem(HttpStatusCode statusCode, String errorBody) {
        String detail = null;
        String code = null;
        if (errorBody != null && !errorBody.isBlank()) {
            try {
                JsonNode node = objectMapper.readTree(errorBody);
                if (node.hasNonNull("code")) {
                    code = node.get("code").asText();
                }
                if (node.hasNonNull("detail")) {
                    detail = node.get("detail").asText();
                }
            } catch (Exception ex) {
                LOGGER.warn("Unparseable internal service error body: status={}", statusCode.value());
            }
        }
        ErrorCode errorCode = code == null ? null : ErrorCode.find(code).orElse(null);
        if (errorCode == null) {
            errorCode = statusCode.value() == 401
                    ? ErrorCode.USR_AUTH_001
                    : ErrorCode.COM_INTERNAL_001;
        }
        if (detail != null && detail.length() > 300) {
            detail = detail.substring(0, 300);
        }
        return new BusinessException(errorCode, detail);
    }

    private String writeBody(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception ex) {
            throw new IllegalStateException("Unable to serialize internal request", ex);
        }
    }
}
