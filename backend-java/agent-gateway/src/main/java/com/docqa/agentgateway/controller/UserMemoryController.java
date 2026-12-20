package com.docqa.agentgateway.controller;

import com.docqa.agentgateway.dto.UserMemoryListData;
import com.docqa.agentgateway.service.UserMemoryClient;
import com.docqa.agentgateway.web.JwtAuthenticationFilter;
import com.docqa.common.api.ApiResponse;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.trace.TraceIdContext;
import java.util.UUID;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 用户查看与删除自己的长期记忆（目前原本只有管理员接口）。 */
@RestController
@RequestMapping("/api/v1/memories")
public class UserMemoryController {

    private final UserMemoryClient memoryClient;

    public UserMemoryController(UserMemoryClient memoryClient) {
        this.memoryClient = memoryClient;
    }

    @GetMapping
    public ApiResponse<UserMemoryListData> list(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE) UUID userId) {
        return ApiResponse.ok(memoryClient.list(tenantId, userId, TraceIdContext.currentOrCreate()));
    }

    @DeleteMapping("/{memoryKey}")
    public ResponseEntity<Void> delete(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE) UUID userId,
            @PathVariable UUID memoryKey) {
        if (!memoryClient.delete(tenantId, userId, memoryKey, TraceIdContext.currentOrCreate())) {
            throw new BusinessException(ErrorCode.COM_NOT_FOUND_001, "记忆不存在或已被删除。");
        }
        return ResponseEntity.noContent().build();
    }
}
