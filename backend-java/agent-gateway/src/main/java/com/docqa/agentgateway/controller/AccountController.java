package com.docqa.agentgateway.controller;

import com.docqa.agentgateway.dto.DeleteAccountRequest;
import com.docqa.agentgateway.service.AccountDeletionService;
import com.docqa.agentgateway.service.IdempotencyKeys;
import com.docqa.agentgateway.web.JwtAuthenticationFilter;
import com.docqa.common.tenant.TenantContext;
import jakarta.validation.Valid;
import java.util.List;
import java.util.UUID;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 用户注销自己的账号（DQ-R3-09 / DQ-19 后端）。需要再次提供当前口令。 */
@RestController
@RequestMapping("/api/v1/auth/account")
public class AccountController {

    private final AccountDeletionService accountDeletionService;

    public AccountController(AccountDeletionService accountDeletionService) {
        this.accountDeletionService = accountDeletionService;
    }

    @DeleteMapping
    public ResponseEntity<Void> deleteAccount(
            @RequestAttribute(TenantContext.REQUEST_ATTRIBUTE) UUID tenantId,
            @RequestAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE) UUID userId,
            @RequestHeader(HttpHeaders.AUTHORIZATION) String authorization,
            @RequestHeader(name = "Idempotency-Key") String idempotencyKey,
            @Valid @RequestBody DeleteAccountRequest request) {
        IdempotencyKeys.validate(idempotencyKey);
        List<String> cookies = accountDeletionService.deleteAccount(
                tenantId, userId, authorization, request.currentPassword());
        HttpHeaders headers = new HttpHeaders();
        for (String cookie : cookies) {
            headers.add(HttpHeaders.SET_COOKIE, cookie);
        }
        return ResponseEntity.noContent().headers(headers).build();
    }
}
