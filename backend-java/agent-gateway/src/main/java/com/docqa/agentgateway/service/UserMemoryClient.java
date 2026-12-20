package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.dto.UserMemoryItem;
import com.docqa.agentgateway.dto.UserMemoryListData;
import com.docqa.agentgateway.security.HmacRequestSigner;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.WebClientRequestException;
import org.springframework.web.reactive.function.client.WebClientResponseException;

/**
 * 网关 → Python 数据面长期记忆内部端点。用户端点按令牌里的 (tenantId, userId) 访问自己的记忆；
 * 账号注销与用户删除接口共用该客户端。数据面未启用记忆（503）时，查看接口明确报错、
 * 注销流程视为没有记忆可删。
 */
@Component
public class UserMemoryClient {

    private static final Logger LOGGER = LoggerFactory.getLogger(UserMemoryClient.class);
    private static final String MEMORIES_PATH = "/internal/memories";

    private final WebClient webClient;
    private final PythonProperties properties;
    private final ObjectMapper objectMapper;

    public UserMemoryClient(WebClient pythonWebClient, PythonProperties properties, ObjectMapper objectMapper) {
        this.webClient = pythonWebClient;
        this.properties = properties;
        this.objectMapper = objectMapper;
    }

    public UserMemoryListData list(UUID tenantId, UUID userId, String traceId) {
        try {
            JsonNode body = fetchList(tenantId, userId, traceId);
            List<UserMemoryItem> items = new ArrayList<>();
            JsonNode rawItems = body.get("items");
            if (rawItems != null && rawItems.isArray()) {
                for (JsonNode item : rawItems) {
                    JsonNode key = item.get("key");
                    JsonNode text = item.get("text");
                    if (key == null || text == null) {
                        continue;
                    }
                    Instant createdAt = item.hasNonNull("createdAt")
                            ? Instant.parse(item.get("createdAt").asText())
                            : null;
                    items.add(new UserMemoryItem(UUID.fromString(key.asText()), text.asText(), createdAt));
                }
            }
            return new UserMemoryListData(items);
        } catch (MemoryDisabledException ex) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆功能未启用。");
        } catch (RuntimeException ex) {
            if (ex instanceof BusinessException businessException) {
                throw businessException;
            }
            throw mapTransportError(ex);
        }
    }

    public boolean delete(UUID tenantId, UUID userId, UUID memoryKey, String traceId) {
        try {
            return deleteOne(tenantId, userId, memoryKey, traceId);
        } catch (MemoryDisabledException ex) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆功能未启用。");
        } catch (RuntimeException ex) {
            if (ex instanceof BusinessException businessException) {
                throw businessException;
            }
            throw mapTransportError(ex);
        }
    }

    /** 账号注销：记忆未启用时返回 0；不可达等故障抛出，让网关中止注销以便重试。 */
    public int deleteAll(UUID tenantId, UUID userId, String traceId) {
        JsonNode listed;
        try {
            listed = fetchList(tenantId, userId, traceId);
        } catch (MemoryDisabledException ex) {
            return 0;
        }
        int deleted = 0;
        JsonNode items = listed.get("items");
        if (items == null || !items.isArray()) {
            return 0;
        }
        for (JsonNode item : items) {
            JsonNode key = item.get("key");
            if (key == null || !key.isTextual()) {
                continue;
            }
            try {
                if (deleteOne(tenantId, userId, UUID.fromString(key.asText()), traceId)) {
                    deleted++;
                }
            } catch (MemoryDisabledException ex) {
                return deleted;
            }
        }
        return deleted;
    }

    private JsonNode fetchList(UUID tenantId, UUID userId, String traceId) {
        String query = "tenantId=" + tenantId + "&userId=" + userId;
        try {
            JsonNode body = webClient.get()
                    .uri(MEMORIES_PATH + "?" + query)
                    .header("X-Trace-Id", traceId)
                    .header("traceparent", traceparent(traceId))
                    .headers(h -> HmacRequestSigner.apply(h, properties.getInternalHmacSecret(),
                            "GET", MEMORIES_PATH, query, new byte[0]))
                    .retrieve()
                    .bodyToMono(JsonNode.class)
                    .block(properties.getResponseTimeout().plusMillis(500));
            if (body == null || !body.has("items")) {
                throw new BusinessException(ErrorCode.AGT_UPSTREAM_004, "Python memory response is missing items");
            }
            return body;
        } catch (WebClientResponseException ex) {
            throw mapHttpError(ex.getStatusCode().value(), ex.getResponseBodyAsString());
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆服务暂不可用。", ex);
        } catch (IllegalStateException ex) {
            throw mapBlockTimeout(ex);
        }
    }

    private boolean deleteOne(UUID tenantId, UUID userId, UUID memoryKey, String traceId) {
        String path = MEMORIES_PATH + "/" + memoryKey;
        String query = "tenantId=" + tenantId + "&userId=" + userId;
        try {
            Integer status = webClient.delete()
                    .uri(path + "?" + query)
                    .header("X-Trace-Id", traceId)
                    .header("traceparent", traceparent(traceId))
                    .headers(h -> HmacRequestSigner.apply(h, properties.getInternalHmacSecret(),
                            "DELETE", path, query, new byte[0]))
                    .exchangeToMono(response -> response.releaseBody()
                            .thenReturn(response.statusCode().value()))
                    .block(properties.getResponseTimeout().plusMillis(500));
            if (status == null) {
                throw new BusinessException(ErrorCode.AGT_UPSTREAM_004, "Python memory delete returned no status");
            }
            if (status == 204) {
                return true;
            }
            if (status == 404) {
                return false;
            }
            throw mapHttpError(status, "");
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆服务暂不可用。", ex);
        } catch (IllegalStateException ex) {
            throw mapBlockTimeout(ex);
        }
    }

    private RuntimeException mapHttpError(int status, String body) {
        if (status == 503 && body != null
                && body.toLowerCase().contains("not enabled")) {
            return new MemoryDisabledException();
        }
        if (status == 504) {
            return new BusinessException(ErrorCode.AGT_UPSTREAM_002, "长期记忆服务超时，请稍后重试。");
        }
        if (status == 500 || status == 502 || status == 503) {
            return new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆服务暂不可用，请稍后重试。");
        }
        return new BusinessException(ErrorCode.AGT_UPSTREAM_004, "长期记忆服务返回异常状态 " + status);
    }

    private BusinessException mapBlockTimeout(IllegalStateException ex) {
        return new BusinessException(ErrorCode.AGT_UPSTREAM_002, "长期记忆服务超时，请稍后重试。", ex);
    }

    private BusinessException mapTransportError(RuntimeException ex) {
        LOGGER.warn("Long-term memory call failed: {}", ex.getClass().getSimpleName());
        return new BusinessException(ErrorCode.AGT_UPSTREAM_001, "长期记忆服务暂不可用。", ex);
    }

    private String traceparent(String traceId) {
        String spanId = UUID.randomUUID().toString().replace("-", "").substring(0, 16);
        return "00-" + traceId + "-" + spanId + "-01";
    }

    private static final class MemoryDisabledException extends RuntimeException {
    }
}
