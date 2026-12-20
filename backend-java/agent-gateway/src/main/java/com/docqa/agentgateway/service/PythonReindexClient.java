package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.dto.ReindexJobCreateRequest;
import com.docqa.agentgateway.dto.ReindexJobData;
import com.docqa.agentgateway.security.HmacRequestSigner;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.WebClientRequestException;
import org.springframework.web.reactive.function.client.WebClientResponseException;

/**
 * 管理员批量向量重建任务的数据面代理。租户由网关从 JWT 取得并放进内部请求；
 * 单任务查询/取消/重试前先读取任务归属租户，跨租户任务一律按不存在处理。
 */
@Component
public class PythonReindexClient {

    private static final Logger LOGGER = LoggerFactory.getLogger(PythonReindexClient.class);
    private static final String BASE_PATH = "/internal/reindex/jobs";

    private final WebClient webClient;
    private final PythonProperties properties;
    private final ObjectMapper objectMapper;

    public PythonReindexClient(WebClient pythonWebClient, PythonProperties properties, ObjectMapper objectMapper) {
        this.webClient = pythonWebClient;
        this.properties = properties;
        this.objectMapper = objectMapper;
    }

    public ReindexJobData create(UUID tenantId, ReindexJobCreateRequest request) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenantId", tenantId.toString());
        if (request.documentIds() != null && !request.documentIds().isEmpty()) {
            payload.put("documentIds", request.documentIds().stream().map(UUID::toString).toList());
        }
        if (request.sourceTable() != null && !request.sourceTable().isBlank()) {
            payload.put("sourceTable", request.sourceTable());
        }
        if (request.targetTable() != null && !request.targetTable().isBlank()) {
            payload.put("targetTable", request.targetTable());
        }
        if (request.embeddingModel() != null && !request.embeddingModel().isBlank()) {
            payload.put("embeddingModel", request.embeddingModel());
        }
        JsonNode node = send("POST", BASE_PATH, "", payload);
        return parseJob(requireData(node));
    }

    public List<ReindexJobData> list(UUID tenantId, int limit) {
        int bounded = Math.max(1, Math.min(limit, 200));
        String query = "tenantId=" + tenantId + "&limit=" + bounded;
        JsonNode node = send("GET", BASE_PATH, query, null);
        JsonNode items = node == null ? null : node.get("items");
        if (items == null || !items.isArray()) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_004, "数据面重建任务响应缺少 items");
        }
        List<ReindexJobData> result = new ArrayList<>();
        for (JsonNode item : items) {
            result.add(parseJob(item));
        }
        return result;
    }

    public ReindexJobData get(UUID tenantId, UUID jobId) {
        return requireTenant(tenantId, fetchRaw(jobId));
    }

    public ReindexJobData cancel(UUID tenantId, UUID jobId) {
        requireTenant(tenantId, fetchRaw(jobId));
        JsonNode node = send("POST", BASE_PATH + "/" + jobId + "/cancel", "", Map.of());
        return parseJob(requireData(node));
    }

    public ReindexJobData retry(UUID tenantId, UUID jobId) {
        requireTenant(tenantId, fetchRaw(jobId));
        JsonNode node = send("POST", BASE_PATH + "/" + jobId + "/retry", "", Map.of());
        return parseJob(requireData(node));
    }

    private ReindexJobData fetchRaw(UUID jobId) {
        JsonNode node = send("GET", BASE_PATH + "/" + jobId, "", null);
        return parseJob(requireData(node));
    }

    private ReindexJobData requireTenant(UUID tenantId, ReindexJobData job) {
        if (!tenantId.equals(job.tenantId())) {
            throw new BusinessException(ErrorCode.COM_NOT_FOUND_001, "重建任务不存在。");
        }
        return job;
    }

    private JsonNode send(String method, String path, String query, Object body) {
        try {
            byte[] bodyBytes = body == null ? new byte[0] : HmacRequestSigner.bodyBytes(objectMapper, body);
            WebClient.RequestBodySpec spec = webClient.method(org.springframework.http.HttpMethod.valueOf(method))
                    .uri(query.isEmpty() ? path : path + "?" + query)
                    .header("X-Trace-Id", com.docqa.common.trace.TraceIdContext.currentOrCreate())
                    .headers(h -> HmacRequestSigner.apply(
                            h, properties.getInternalHmacSecret(), method, path, query, bodyBytes));
            JsonNode response;
            if (body != null) {
                response = spec.contentType(org.springframework.http.MediaType.APPLICATION_JSON)
                        .bodyValue(body)
                        .retrieve()
                        .bodyToMono(JsonNode.class)
                        .block(properties.getResponseTimeout().plusMillis(500));
            } else {
                response = spec.retrieve()
                        .bodyToMono(JsonNode.class)
                        .block(properties.getResponseTimeout().plusMillis(500));
            }
            return response;
        } catch (WebClientResponseException ex) {
            throw mapHttpError(ex.getStatusCode().value(), ex.getResponseBodyAsString());
        } catch (WebClientRequestException ex) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "数据面暂不可用，请稍后重试。", ex);
        } catch (IllegalStateException ex) {
            if (ex.getMessage() != null && ex.getMessage().toLowerCase().contains("timeout")) {
                throw new BusinessException(ErrorCode.AGT_UPSTREAM_002, "数据面响应超时，请稍后重试。", ex);
            }
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_001, "数据面暂不可用，请稍后重试。", ex);
        }
    }

    private BusinessException mapHttpError(int status, String body) {
        String detail = extractDetail(body);
        if (status == 400 || status == 422) {
            return new BusinessException(ErrorCode.COM_VALIDATION_001, detail);
        }
        if (status == 404) {
            return new BusinessException(ErrorCode.COM_NOT_FOUND_001, "重建任务不存在。");
        }
        if (status == 409) {
            return new BusinessException(ErrorCode.AGT_CONFLICT_001,
                    detail == null || detail.isBlank() ? "重建任务当前状态不允许该操作。" : detail);
        }
        if (status == 504) {
            return new BusinessException(ErrorCode.AGT_UPSTREAM_002, "数据面响应超时，请稍后重试。");
        }
        if (status == 500 || status == 502 || status == 503) {
            if (body != null && body.toLowerCase().contains("not available")) {
                return new BusinessException(ErrorCode.AGT_UPSTREAM_001, "批量重建索引功能未启用或数据面不可用。");
            }
            return new BusinessException(ErrorCode.AGT_UPSTREAM_001, "数据面暂不可用，请稍后重试。");
        }
        return new BusinessException(ErrorCode.AGT_UPSTREAM_004, "数据面返回异常状态 " + status);
    }

    private String extractDetail(String body) {
        if (body == null || body.isBlank()) {
            return null;
        }
        try {
            JsonNode node = objectMapper.readTree(body);
            if (node.hasNonNull("detail")) {
                String detail = node.get("detail").asText();
                return detail.length() > 300 ? detail.substring(0, 300) : detail;
            }
            if (node.has("errors") && node.get("errors").isArray() && !node.get("errors").isEmpty()) {
                JsonNode first = node.get("errors").get(0);
                if (first.hasNonNull("message")) {
                    return first.get("message").asText();
                }
            }
        } catch (Exception ex) {
            LOGGER.warn("Unparseable reindex error body");
        }
        return null;
    }

    private JsonNode requireData(JsonNode node) {
        JsonNode data = node == null ? null : node.get("data");
        if (data == null || !data.isObject()) {
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_004, "数据面重建任务响应缺少 data");
        }
        return data;
    }

    private ReindexJobData parseJob(JsonNode node) {
        try {
            List<UUID> documentIds = new ArrayList<>();
            JsonNode ids = node.get("documentIds");
            if (ids != null && ids.isArray()) {
                for (JsonNode id : ids) {
                    documentIds.add(UUID.fromString(id.asText()));
                }
            }
            return new ReindexJobData(
                    UUID.fromString(node.get("jobId").asText()),
                    UUID.fromString(node.get("tenantId").asText()),
                    documentIds,
                    text(node, "sourceTable"),
                    text(node, "targetTable"),
                    text(node, "embeddingModel"),
                    text(node, "status"),
                    node.path("totalDocuments").asInt(0),
                    node.path("processedDocuments").asInt(0),
                    node.path("failedDocuments").asInt(0),
                    node.path("totalChunks").asInt(0),
                    node.path("processedChunks").asInt(0),
                    node.path("attempt").asInt(1),
                    node.path("cancelRequested").asBoolean(false),
                    text(node, "errorMessage"),
                    instant(node, "createdAt"),
                    instant(node, "startedAt"),
                    instant(node, "finishedAt"),
                    instant(node, "updatedAt"));
        } catch (RuntimeException ex) {
            LOGGER.warn("Malformed reindex job payload from data plane");
            throw new BusinessException(ErrorCode.AGT_UPSTREAM_004, "数据面重建任务响应格式非法。", ex);
        }
    }

    private static String text(JsonNode node, String field) {
        return node.hasNonNull(field) ? node.get(field).asText() : null;
    }

    private static Instant instant(JsonNode node, String field) {
        if (!node.hasNonNull(field)) {
            return null;
        }
        String value = node.get(field).asText();
        try {
            return Instant.parse(value);
        } catch (RuntimeException ex) {
            return OffsetDateTime.parse(value).toInstant();
        }
    }
}
