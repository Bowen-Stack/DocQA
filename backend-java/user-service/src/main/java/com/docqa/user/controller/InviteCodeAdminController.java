package com.docqa.user.controller;

import com.docqa.common.api.ApiResponse;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.UserRole;
import com.docqa.user.dto.CreateInviteCodeRequest;
import com.docqa.user.dto.InviteCodeCreatedData;
import com.docqa.user.dto.InviteCodeData;
import com.docqa.user.dto.InviteCodeListData;
import com.docqa.user.service.AccessTokenAuthenticator;
import com.docqa.user.service.InviteCodeService;
import com.docqa.user.service.JwtIdentity;
import jakarta.validation.Valid;
import java.util.UUID;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * 邀请码管理面（ADMIN）。网关对 {@code /api/v1/admin/**} 统一做 ADMIN 门禁，
 * 这里再按已验签 JWT 的角色校验一次，防止绕过网关直连 user-service。
 * 写操作按值幂等/单次签发，不声明 Idempotency-Key：生成必须每次产生新码，不能把明文码存进幂等记录。
 */
@RestController
@RequestMapping("/api/v1/admin/invite-codes")
public class InviteCodeAdminController {

    private final InviteCodeService inviteCodeService;
    private final AccessTokenAuthenticator accessTokenAuthenticator;

    public InviteCodeAdminController(
            InviteCodeService inviteCodeService,
            AccessTokenAuthenticator accessTokenAuthenticator) {
        this.inviteCodeService = inviteCodeService;
        this.accessTokenAuthenticator = accessTokenAuthenticator;
    }

    @PostMapping
    public ResponseEntity<ApiResponse<InviteCodeCreatedData>> create(
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization,
            @Valid @RequestBody CreateInviteCodeRequest request) {
        JwtIdentity caller = requireAdmin(authorization);
        InviteCodeCreatedData created = inviteCodeService.create(
                caller.tenantId(), caller.userId(), request.role(), request.maxUses(), request.expiresAt());
        return ResponseEntity.status(HttpStatus.CREATED).body(ApiResponse.ok(created));
    }

    @GetMapping
    public ApiResponse<InviteCodeListData> list(
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization,
            @RequestParam(name = "cursor", required = false) String cursor,
            @RequestParam(name = "limit", defaultValue = "20") int limit) {
        JwtIdentity caller = requireAdmin(authorization);
        return ApiResponse.ok(inviteCodeService.list(caller.tenantId(), cursor, limit));
    }

    @PostMapping("/{inviteCodeId}/revoke")
    public ApiResponse<InviteCodeData> revoke(
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization,
            @PathVariable UUID inviteCodeId) {
        JwtIdentity caller = requireAdmin(authorization);
        return ApiResponse.ok(inviteCodeService.revoke(caller.tenantId(), caller.userId(), inviteCodeId));
    }

    private JwtIdentity requireAdmin(String authorization) {
        JwtIdentity identity = accessTokenAuthenticator.authenticate(authorization);
        if (!identity.hasRole(UserRole.ADMIN)) {
            throw new BusinessException(ErrorCode.USR_FORBIDDEN_001);
        }
        return identity;
    }
}