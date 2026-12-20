package com.docqa.agentgateway.controller;

import com.docqa.agentgateway.dto.ToolApprovalData;
import com.docqa.agentgateway.dto.ToolApprovalDecisionRequest;
import com.docqa.agentgateway.dto.ToolApprovalListData;
import com.docqa.agentgateway.service.ToolApprovalService;
import com.docqa.agentgateway.web.JwtAuthenticationFilter;
import com.docqa.common.api.ApiResponse;
import com.docqa.common.tenant.TenantContext;
import jakarta.validation.Valid;
import java.util.Set;
import java.util.UUID;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * 高风险工具审批独立接口（DQ-11）。只有 ADMIN 或配置的审批人可访问；
 * 审批人不能是发起人，裁决与审批人落库到 tool_approval。
 */
@RestController
@RequestMapping("/api/v1/approvals")
public class ToolApprovalController {

    private final ToolApprovalService service;

    public ToolApprovalController(ToolApprovalService service) {
        this.service = service;
    }

    @GetMapping
    public ApiResponse<ToolApprovalListData> list(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE) UUID callerId,
            @RequestAttribute(JwtAuthenticationFilter.ROLES_ATTRIBUTE) Set<String> roles,
            @RequestParam(name = "status", required = false, defaultValue = "PENDING") String status,
            @RequestParam(name = "limit", defaultValue = "50") int limit) {
        return ApiResponse.ok(new ToolApprovalListData(service.list(tenantId, callerId, roles, status, limit), limit));
    }

    @PostMapping("/{approvalId}/decision")
    public ApiResponse<ToolApprovalData> decide(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE) UUID approverId,
            @RequestAttribute(JwtAuthenticationFilter.ROLES_ATTRIBUTE) Set<String> roles,
            @PathVariable UUID approvalId,
            @Valid @RequestBody ToolApprovalDecisionRequest request) {
        return ApiResponse.ok(service.decide(
                tenantId, approverId, roles, approvalId, Boolean.TRUE.equals(request.approved())));
    }
}
