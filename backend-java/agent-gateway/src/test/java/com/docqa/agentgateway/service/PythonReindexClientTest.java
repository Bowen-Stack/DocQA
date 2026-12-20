package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.dto.ReindexJobCreateRequest;
import com.docqa.agentgateway.dto.ReindexJobData;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.web.reactive.function.client.ClientRequest;
import org.springframework.web.reactive.function.client.ClientResponse;
import org.springframework.web.reactive.function.client.ExchangeFunction;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;

class PythonReindexClientTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID JOB_ID = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");

    private final ObjectMapper objectMapper = new ObjectMapper();
    private final PythonProperties properties = new PythonProperties();

    @BeforeEach
    void setUp() {
        properties.setResponseTimeout(Duration.ofSeconds(2));
    }

    @Test
    void createPostsTenantFromCallerAndParsesJob() {
        AtomicReference<ClientRequest> captured = new AtomicReference<>();
        PythonReindexClient client = client(request -> {
            captured.set(request);
            return Mono.just(json(HttpStatus.CREATED, "{\"data\":" + jobJson("RUNNING") + "}"));
        });

        ReindexJobData job = client.create(TENANT_ID,
                new ReindexJobCreateRequest(List.of(JOB_ID), "chunk_embedding_1024", "chunk_embedding_1024", null));

        assertThat(job.jobId()).isEqualTo(JOB_ID);
        assertThat(job.tenantId()).isEqualTo(TENANT_ID);
        assertThat(job.status()).isEqualTo("RUNNING");
        assertThat(job.documentIds()).containsExactly(JOB_ID);
        assertThat(captured.get().method().name()).isEqualTo("POST");
        assertThat(captured.get().url().getPath()).isEqualTo("/internal/reindex/jobs");
    }

    @Test
    void getHidesJobsBelongingToAnotherTenant() {
        String otherTenantJob = jobJson("RUNNING").replace(TENANT_ID.toString(),
                "22222222-2222-2222-2222-222222222222");
        PythonReindexClient client = client(request ->
                Mono.just(json(HttpStatus.OK, "{\"data\":" + otherTenantJob + "}")));

        assertThatThrownBy(() -> client.get(TENANT_ID, JOB_ID))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.COM_NOT_FOUND_001));
    }

    @Test
    void listScopesQueryToCallerTenantAndLimit() {
        AtomicReference<ClientRequest> captured = new AtomicReference<>();
        PythonReindexClient client = client(request -> {
            captured.set(request);
            return Mono.just(json(HttpStatus.OK, "{\"items\":[" + jobJson("COMPLETED") + "]}"));
        });

        List<ReindexJobData> jobs = client.list(TENANT_ID, 20);

        assertThat(jobs).hasSize(1);
        assertThat(captured.get().url().getQuery()).isEqualTo("tenantId=" + TENANT_ID + "&limit=20");
    }

    @Test
    void retryConflictIsMappedToConflict() {
        PythonReindexClient client = client(request -> {
            if ("GET".equals(request.method().name())) {
                return Mono.just(json(HttpStatus.OK, "{\"data\":" + jobJson("RUNNING") + "}"));
            }
            return Mono.just(json(HttpStatus.CONFLICT,
                    "{\"detail\":\"only failed or canceled reindex jobs can be retried\"}"));
        });

        assertThatThrownBy(() -> client.retry(TENANT_ID, JOB_ID))
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.AGT_CONFLICT_001);
                    assertThat(ex.getDetail()).contains("retried");
                });
    }

    @Test
    void unavailableDataPlaneMapsToUpstreamUnavailable() {
        PythonReindexClient client = client(request ->
                Mono.just(json(HttpStatus.SERVICE_UNAVAILABLE,
                        "{\"detail\":\"Vector reindex is not available on this data plane.\"}")));

        assertThatThrownBy(() -> client.list(TENANT_ID, 20))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.AGT_UPSTREAM_001));
    }

    private PythonReindexClient client(ExchangeFunction function) {
        WebClient webClient = WebClient.builder().exchangeFunction(function).build();
        return new PythonReindexClient(webClient, properties, objectMapper);
    }

    private static ClientResponse json(HttpStatus status, String body) {
        return ClientResponse.create(status)
                .header("Content-Type", MediaType.APPLICATION_JSON_VALUE)
                .body(body)
                .build();
    }

    private static String jobJson(String status) {
        return "{\"jobId\":\"" + JOB_ID + "\",\"tenantId\":\"" + TENANT_ID + "\",\"documentIds\":[\"" + JOB_ID
                + "\"],\"sourceTable\":\"chunk_embedding_1024\",\"targetTable\":\"chunk_embedding_1024\","
                + "\"embeddingModel\":\"txt-embedding\",\"status\":\"" + status + "\",\"totalDocuments\":1,"
                + "\"processedDocuments\":0,\"failedDocuments\":0,\"totalChunks\":10,\"processedChunks\":0,"
                + "\"attempt\":1,\"cancelRequested\":false,\"errorMessage\":null,"
                + "\"createdAt\":\"2026-12-20T10:00:00+00:00\",\"startedAt\":null,\"finishedAt\":null,"
                + "\"updatedAt\":\"2026-12-20T10:00:00+00:00\"}";
    }
}
