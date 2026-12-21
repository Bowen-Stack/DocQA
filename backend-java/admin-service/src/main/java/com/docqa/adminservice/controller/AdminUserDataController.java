package com.docqa.adminservice.controller;

import com.docqa.adminservice.dto.UserDataExportData;
import com.docqa.adminservice.dto.UserUsageSummary;
import com.docqa.adminservice.service.UserDataExportService;
import com.docqa.common.api.ApiResponse;
import com.docqa.common.tenant.TenantContext;
import java.util.UUID;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** 管理面：按用户查看 AI 用量与导出用户数据。ADMIN 角色由路径守卫统一强制。 */
@RestController
@RequestMapping("/api/v1/admin/users")
public class AdminUserDataController {

    private final UserDataExportService exportService;

    public AdminUserDataController(UserDataExportService exportService) {
        this.exportService = exportService;
    }

    @GetMapping("/{userId}/usage")
    public ApiResponse<UserUsageSummary> usage(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @PathVariable UUID userId,
            @RequestParam(name = "from", required = false) String from,
            @RequestParam(name = "to", required = false) String to,
            @RequestParam(name = "bucket", required = false) String bucket) {
        return ApiResponse.ok(exportService.usage(tenantId, userId, from, to, bucket));
    }

    @GetMapping("/{userId}/export")
    public ApiResponse<UserDataExportData> export(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute("docqa.userId") UUID actorId,
            @PathVariable UUID userId) {
        return ApiResponse.ok(exportService.export(tenantId, userId, actorId));
    }
}
