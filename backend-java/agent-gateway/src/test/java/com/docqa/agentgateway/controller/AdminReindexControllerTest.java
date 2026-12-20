package com.docqa.agentgateway.controller;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.docqa.agentgateway.dto.ReindexJobCreateRequest;
import com.docqa.agentgateway.dto.ReindexJobData;
import com.docqa.agentgateway.service.PythonReindexClient;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.web.GlobalExceptionHandler;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

@ExtendWith(MockitoExtension.class)
class AdminReindexControllerTest {

    private static final UUID TENANT_ID = UUID.randomUUID();
    private static final UUID JOB_ID = UUID.randomUUID();

    @Mock
    private PythonReindexClient client;

    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.standaloneSetup(new AdminReindexController(client))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @Test
    void createReturns201WithJob() throws Exception {
        when(client.create(eq(TENANT_ID), any(ReindexJobCreateRequest.class))).thenReturn(job("PENDING"));

        mockMvc.perform(post("/api/v1/admin/ai/reindex/jobs")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"documentIds\":[\"" + JOB_ID + "\"]}"))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.data.jobId").value(JOB_ID.toString()))
                .andExpect(jsonPath("$.data.status").value("PENDING"));
    }

    @Test
    void createRejectsInvalidTableName() throws Exception {
        mockMvc.perform(post("/api/v1/admin/ai/reindex/jobs")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"targetTable\":\"bad-table;drop\"}"))
                .andExpect(status().isBadRequest());
    }

    @Test
    void listReturnsItemsAndLimit() throws Exception {
        when(client.list(TENANT_ID, 50)).thenReturn(List.of(job("RUNNING")));

        mockMvc.perform(get("/api/v1/admin/ai/reindex/jobs")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.items[0].jobId").value(JOB_ID.toString()))
                .andExpect(jsonPath("$.data.limit").value(50));
    }

    @Test
    void unknownJobReturns404() throws Exception {
        when(client.get(TENANT_ID, JOB_ID))
                .thenThrow(new BusinessException(ErrorCode.COM_NOT_FOUND_001, "重建任务不存在。"));

        mockMvc.perform(get("/api/v1/admin/ai/reindex/jobs/" + JOB_ID)
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.code").value("COM-NOT_FOUND-001"));
    }

    private static ReindexJobData job(String status) {
        Instant now = Instant.parse("2026-12-20T10:00:00Z");
        return new ReindexJobData(
                JOB_ID, TENANT_ID, List.of(JOB_ID), "chunk_embedding_1024", "chunk_embedding_1024",
                "txt-embedding", status, 1, 0, 0, 10, 0, 1, false, null, now, null, null, now);
    }
}
