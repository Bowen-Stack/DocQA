package com.docqa.agentgateway.controller;

import com.docqa.agentgateway.dto.ReindexJobCreateRequest;
import com.docqa.agentgateway.dto.ReindexJobData;
import com.docqa.agentgateway.dto.ReindexJobListData;
import com.docqa.agentgateway.service.PythonReindexClient;
import com.docqa.common.api.ApiResponse;
import com.docqa.common.tenant.TenantContext;
import jakarta.validation.Valid;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * 管理员批量向量重建任务接口：租户取自 JWT（路径守卫统一要求 ADMIN），
 * 代理数据面 /internal/reindex/jobs 内部端点，支持按文档范围重建、查看、取消与重试。
 */
@RestController
@RequestMapping("/api/v1/admin/ai/reindex/jobs")
public class AdminReindexController {

    private final PythonReindexClient client;

    public AdminReindexController(PythonReindexClient client) {
        this.client = client;
    }

    @PostMapping
    public ResponseEntity<ApiResponse<ReindexJobData>> create(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @Valid @RequestBody ReindexJobCreateRequest request) {
        return ResponseEntity.status(HttpStatus.CREATED).body(ApiResponse.ok(client.create(tenantId, request)));
    }

    @GetMapping
    public ApiResponse<ReindexJobListData> list(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestParam(name = "limit", defaultValue = "50") int limit) {
        int bounded = Math.max(1, Math.min(limit, 200));
        return ApiResponse.ok(new ReindexJobListData(client.list(tenantId, bounded), bounded));
    }

    @GetMapping("/{jobId}")
    public ApiResponse<ReindexJobData> get(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @PathVariable UUID jobId) {
        return ApiResponse.ok(client.get(tenantId, jobId));
    }

    @PostMapping("/{jobId}/cancel")
    public ApiResponse<ReindexJobData> cancel(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @PathVariable UUID jobId) {
        return ApiResponse.ok(client.cancel(tenantId, jobId));
    }

    @PostMapping("/{jobId}/retry")
    public ApiResponse<ReindexJobData> retry(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @PathVariable UUID jobId) {
        return ApiResponse.ok(client.retry(tenantId, jobId));
    }
}
