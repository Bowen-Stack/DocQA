package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.dto.AuthorizedDocument;
import com.docqa.agentgateway.dto.Citation;
import com.docqa.agentgateway.repository.ModelConnectionRepository;
import com.docqa.agentgateway.repository.ModelConnectionRow;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;

@ExtendWith(MockitoExtension.class)
class QaCacheServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");
    private static final UUID OTHER_ID = UUID.fromString("00000000-0000-0000-0000-000000000003");

    @Mock
    private StringRedisTemplate redisTemplate;
    @Mock
    private ValueOperations<String, String> valueOperations;
    @Mock
    private ModelConnectionRepository modelConnectionRepository;

    private QaCacheService service;
    private PythonProperties pythonProperties;

    @BeforeEach
    void setUp() {
        pythonProperties = new PythonProperties();
        org.mockito.Mockito.lenient().when(modelConnectionRepository.findActive(TENANT_ID))
                .thenReturn(java.util.Optional.empty());
        service = new QaCacheService(
                redisTemplate,
                new ObjectMapper().findAndRegisterModules(),
                new AgentProperties(),
                pythonProperties,
                new PiiMasker(),
                modelConnectionRepository);
    }

    @Test
    void returnsEmptyWhenKeyIsMissing() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(null);

        assertThat(service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题")).isEmpty();
    }

    @Test
    void discardsMalformedEntry() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn("{not-json");

        assertThat(service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题")).isEmpty();
    }

    @Test
    void readsSerializedAnswer() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(
                "{\"answer\":\"答案\",\"citations\":[],\"confidence\":0.9}");

        Optional<CachedAnswer> cached = service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");

        assertThat(cached).isPresent();
        assertThat(cached.orElseThrow().answer()).isEqualTo("答案");
    }

    @Test
    void writesWithConfiguredTtl() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        AgentProperties properties = new AgentProperties();
        properties.setQaCacheTtl(Duration.ofMinutes(3));
        QaCacheService cache = new QaCacheService(
                redisTemplate,
                new ObjectMapper().findAndRegisterModules(),
                properties,
                pythonProperties,
                new PiiMasker(),
                modelConnectionRepository);

        cache.put(TENANT_ID, USER_ID, documents(), List.of(), "问题", new CachedAnswer("答案", List.of(), 0.9));

        verify(valueOperations).set(anyString(), anyString(), eq(Duration.ofMinutes(3)));
    }

    @Test
    void cacheKeyIgnoresDocumentOrder() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(null);

        service.find(TENANT_ID, USER_ID,
                List.of(new AuthorizedDocument(DOCUMENT_ID, "v1"), new AuthorizedDocument(OTHER_ID, "v1")),
                List.of(), "问题");
        service.find(TENANT_ID, USER_ID,
                List.of(new AuthorizedDocument(OTHER_ID, "v1"), new AuthorizedDocument(DOCUMENT_ID, "v1")),
                List.of(), "问题");

        ArgumentCaptor<String> keys = ArgumentCaptor.forClass(String.class);
        verify(valueOperations, org.mockito.Mockito.times(2)).get(keys.capture());
        List<String> captured = keys.getAllValues();
        assertThat(captured.get(0)).isEqualTo(captured.get(1));
    }

    @Test
    void cacheKeyIncludesPromptVersion() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(null);

        service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");
        pythonProperties.setPromptVersion("p2");
        service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");

        ArgumentCaptor<String> keys = ArgumentCaptor.forClass(String.class);
        verify(valueOperations, org.mockito.Mockito.times(2)).get(keys.capture());
        assertThat(keys.getAllValues().get(0)).endsWith(":p1:baseline:text-embedding-v3/bge-reranker-v2-m3:env");
        assertThat(keys.getAllValues().get(1)).endsWith(":p2:baseline:text-embedding-v3/bge-reranker-v2-m3:env");
    }

    @Test
    void cacheKeyIncludesGraphMode() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(null);

        service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");
        pythonProperties.setAgentGraphMode("agentic");
        service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");

        ArgumentCaptor<String> keys = ArgumentCaptor.forClass(String.class);
        verify(valueOperations, org.mockito.Mockito.times(2)).get(keys.capture());
        List<String> captured = keys.getAllValues();
        assertThat(captured.get(0)).endsWith(":p1:baseline:text-embedding-v3/bge-reranker-v2-m3:env");
        assertThat(captured.get(1)).endsWith(":p1:agentic:text-embedding-v3/bge-reranker-v2-m3:env");
        assertThat(captured.get(0)).isNotEqualTo(captured.get(1));
    }


    @Test
    void cacheKeyIncludesModelConnectionIdAndVersion() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(valueOperations.get(anyString())).thenReturn(null);
        Instant updatedAt = Instant.parse("2026-12-20T10:00:00Z");
        UUID connectionId = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
        when(modelConnectionRepository.findActive(TENANT_ID)).thenReturn(Optional.of(new ModelConnectionRow(
                connectionId, TENANT_ID, "main", null, "https://api.example.com/v1", "m1",
                true, true, null, null, "OK", null, updatedAt, updatedAt, USER_ID)));

        service.find(TENANT_ID, USER_ID, documents(), List.of(), "问题");

        ArgumentCaptor<String> key = ArgumentCaptor.forClass(String.class);
        verify(valueOperations).get(key.capture());
        assertThat(key.getValue())
                .startsWith("qa:" + TENANT_ID + ":" + USER_ID + ":")
                .endsWith(":p1:baseline:text-embedding-v3/bge-reranker-v2-m3:" + connectionId + "@" + updatedAt.toEpochMilli());
    }

    @Test
    void evictTenantOnlyScansThatTenantsPrefix() {
        @SuppressWarnings("unchecked")
        org.springframework.data.redis.core.Cursor<String> cursor =
                org.mockito.Mockito.mock(org.springframework.data.redis.core.Cursor.class);
        org.mockito.Mockito.doAnswer(invocation -> {
            java.util.function.Consumer<String> consumer = invocation.getArgument(0);
            consumer.accept("qa:" + TENANT_ID + ":u:1");
            consumer.accept("qa:" + TENANT_ID + ":u:2");
            return null;
        }).when(cursor).forEachRemaining(org.mockito.ArgumentMatchers.any());
        when(redisTemplate.scan(any())).thenReturn(cursor);

        service.evictTenant(TENANT_ID);

        ArgumentCaptor<org.springframework.data.redis.core.ScanOptions> options =
                ArgumentCaptor.forClass(org.springframework.data.redis.core.ScanOptions.class);
        verify(redisTemplate).scan(options.capture());
        assertThat(options.getValue().getPattern()).isEqualTo("qa:" + TENANT_ID + ":*");
        verify(redisTemplate).delete(java.util.Set.of("qa:" + TENANT_ID + ":u:1", "qa:" + TENANT_ID + ":u:2"));
    }

    @Test
    void evictUserOnlyScansThatUsersPrefix() {
        @SuppressWarnings("unchecked")
        org.springframework.data.redis.core.Cursor<String> cursor =
                org.mockito.Mockito.mock(org.springframework.data.redis.core.Cursor.class);
        org.mockito.Mockito.doAnswer(invocation -> {
            java.util.function.Consumer<String> consumer = invocation.getArgument(0);
            consumer.accept("qa:" + TENANT_ID + ":" + USER_ID + ":a");
            return null;
        }).when(cursor).forEachRemaining(org.mockito.ArgumentMatchers.any());
        when(redisTemplate.scan(any())).thenReturn(cursor);

        service.evictUser(TENANT_ID, USER_ID);

        ArgumentCaptor<org.springframework.data.redis.core.ScanOptions> options =
                ArgumentCaptor.forClass(org.springframework.data.redis.core.ScanOptions.class);
        verify(redisTemplate).scan(options.capture());
        assertThat(options.getValue().getPattern()).isEqualTo("qa:" + TENANT_ID + ":" + USER_ID + ":*");
        verify(redisTemplate).delete(java.util.Set.of("qa:" + TENANT_ID + ":" + USER_ID + ":a"));
    }

    private List<AuthorizedDocument> documents() {
        return List.of(new AuthorizedDocument(DOCUMENT_ID, "v1"));
    }

    @Test
    void cachesCitations() {
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        CachedAnswer answer = new CachedAnswer(
                "答案", List.of(new Citation(DOCUMENT_ID, 0, 0.9, "片段")), 0.9);

        service.put(TENANT_ID, USER_ID, documents(), List.of(), "问题", answer);

        verify(valueOperations).set(anyString(), anyString(), any(Duration.class));
    }
}
