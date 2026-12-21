package com.docqa.agentgateway.service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.dto.AuthorizedDocument;
import com.docqa.agentgateway.repository.ModelConnectionRepository;
import com.docqa.agentgateway.repository.ModelConnectionRow;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.Cursor;
import org.springframework.data.redis.core.ScanOptions;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

@Component
public class QaCacheService {

    private static final Logger LOGGER = LoggerFactory.getLogger(QaCacheService.class);

    private final StringRedisTemplate redisTemplate;
    private final ObjectMapper objectMapper;
    private final AgentProperties agentProperties;
    private final PythonProperties pythonProperties;
    private final PiiMasker piiMasker;
    private final ModelConnectionRepository modelConnectionRepository;

    public QaCacheService(
            StringRedisTemplate redisTemplate,
            ObjectMapper objectMapper,
            AgentProperties agentProperties,
            PythonProperties pythonProperties,
            PiiMasker piiMasker,
            ModelConnectionRepository modelConnectionRepository) {
        this.redisTemplate = redisTemplate;
        this.objectMapper = objectMapper;
        this.agentProperties = agentProperties;
        this.pythonProperties = pythonProperties;
        this.piiMasker = piiMasker;
        this.modelConnectionRepository = modelConnectionRepository;
    }

    public Optional<CachedAnswer> find(
            UUID tenantId,
            UUID userId,
            List<AuthorizedDocument> documents,
            List<PythonHistoryMessageMask> history,
            String piiMaskedQuestion) {
        String value = redisTemplate.opsForValue().get(
                key(tenantId, userId, documents, history, piiMaskedQuestion, modelScope(tenantId)));
        if (value == null) {
            return Optional.empty();
        }
        try {
            return Optional.of(objectMapper.readValue(value, CachedAnswer.class));
        } catch (JsonProcessingException ex) {
            LOGGER.warn("Discarding malformed QA cache entry");
            return Optional.empty();
        }
    }

    public void put(
            UUID tenantId,
            UUID userId,
            List<AuthorizedDocument> documents,
            List<PythonHistoryMessageMask> history,
            String piiMaskedQuestion,
            CachedAnswer answer) {
        try {
            redisTemplate.opsForValue().set(
                    key(tenantId, userId, documents, history, piiMaskedQuestion, modelScope(tenantId)),
                    objectMapper.writeValueAsString(answer),
                    agentProperties.getQaCacheTtl());
        } catch (JsonProcessingException ex) {
            LOGGER.warn("Unable to serialize QA cache entry");
        }
    }

    /**
     * 只清理受影响的租户：键以 {@code qa:{tenantId}:} 开头，SCAN 匹配租户前缀即可，
     * 不会像旧实现那样在全库范围删除其他租户的缓存（DQ-14）。
     */
    public void evictTenant(UUID tenantId) {
        if (tenantId == null) {
            return;
        }
        try {
            Set<String> keys = new HashSet<>();
            try (Cursor<String> cursor = redisTemplate.scan(
                    ScanOptions.scanOptions().match(tenantPrefix(tenantId) + "*").count(200).build())) {
                cursor.forEachRemaining(keys::add);
            }
            if (!keys.isEmpty()) {
                redisTemplate.delete(keys);
            }
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to evict QA cache for tenant: tenantId={}", tenantId);
        }
    }

    /** 清理单个用户的问答缓存（删除会话/消息或注销账号时调用）。 */
    public void evictUser(UUID tenantId, UUID userId) {
        if (tenantId == null || userId == null) {
            return;
        }
        try {
            Set<String> keys = new HashSet<>();
            String prefix = tenantPrefix(tenantId) + userId + ":";
            try (Cursor<String> cursor = redisTemplate.scan(
                    ScanOptions.scanOptions().match(prefix + "*").count(200).build())) {
                cursor.forEachRemaining(keys::add);
            }
            if (!keys.isEmpty()) {
                redisTemplate.delete(keys);
            }
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to evict QA cache for user: tenantId={}, userId={}", tenantId, userId);
        }
    }

    /** 模型连接标识与版本（updatedAt 毫秒，与 Redis 分发载荷的 revision 同口径）；无生效连接记为 env。 */
    private String modelScope(UUID tenantId) {
        Optional<ModelConnectionRow> active = modelConnectionRepository.findActive(tenantId);
        return active
                .map(row -> row.id() + "@" + (row.updatedAt() == null ? 0L : row.updatedAt().toEpochMilli()))
                .orElse("env");
    }

    private static String tenantPrefix(UUID tenantId) {
        return "qa:" + tenantId + ":";
    }

    private String key(
            UUID tenantId,
            UUID userId,
            List<AuthorizedDocument> documents,
            List<PythonHistoryMessageMask> history,
            String piiMaskedQuestion,
            String modelScope) {
        String documentScope = documents.stream()
                .sorted(Comparator.comparing(AuthorizedDocument::documentId))
                .map(document -> document.documentId() + ":" + document.indexVersion())
                .collect(Collectors.joining(","));
        String historyValue = history.stream()
                .map(message -> message.role() + ":" + message.piiMaskedContent())
                .collect(Collectors.joining("\n"));
        String normalizedQuestion = piiMasker.normalize(piiMaskedQuestion).trim().replaceAll("\\s+", " ");
        // embedding/rerank 模型切换会改变向量空间，纳入缓存键避免旧向量空间
        // 的结果被命中。模型空间用「模型名」做显式维度（比手动 bump indexVersion 更不易漏）。
        String embeddingScope = pythonProperties.getEmbeddingModel()
                + "/" + pythonProperties.getRerankModel();
        return tenantPrefix(tenantId) + userId
                + ":" + Hashing.sha256(documentScope)
                + ":" + Hashing.sha256(historyValue)
                + ":" + Hashing.sha256(normalizedQuestion)
                + ":" + pythonProperties.getPromptVersion()
                + ":" + pythonProperties.getAgentGraphMode()
                + ":" + embeddingScope
                + ":" + modelScope;
    }

    public record PythonHistoryMessageMask(String role, String piiMaskedContent) {
    }
}
