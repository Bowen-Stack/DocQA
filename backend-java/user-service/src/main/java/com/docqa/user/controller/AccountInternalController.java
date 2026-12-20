package com.docqa.user.controller;

import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.config.AuthProperties;
import com.docqa.user.dto.AccountPasswordRequest;
import com.docqa.user.service.AccessTokenAuthenticator;
import com.docqa.user.service.AccountService;
import com.docqa.user.service.JwtIdentity;
import com.docqa.user.web.ClientIpResolver;
import com.docqa.user.web.RefreshCookieFactory;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.Valid;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 仅供 agent-gateway 调用的账号注销内部端点。路径不在 /api/v1 下，不会被网关转发给外部；
 * 仍要求用户自己的访问令牌，并在配置了共享令牌时校验 X-Internal-Token。
 *
 * <p>网关必须先在文档/会话/记忆清理完成后才调用 /delete，因此这里不暴露到对外路由。
 */
@RestController
@RequestMapping("/internal/account")
public class AccountInternalController {

    private final AccountService accountService;
    private final AccessTokenAuthenticator accessTokenAuthenticator;
    private final RefreshCookieFactory refreshCookieFactory;
    private final ClientIpResolver clientIpResolver;
    private final AuthProperties authProperties;

    public AccountInternalController(
            AccountService accountService,
            AccessTokenAuthenticator accessTokenAuthenticator,
            RefreshCookieFactory refreshCookieFactory,
            ClientIpResolver clientIpResolver,
            AuthProperties authProperties) {
        this.accountService = accountService;
        this.accessTokenAuthenticator = accessTokenAuthenticator;
        this.refreshCookieFactory = refreshCookieFactory;
        this.clientIpResolver = clientIpResolver;
        this.authProperties = authProperties;
    }

    @PostMapping("/verify")
    public ResponseEntity<Void> verify(
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization,
            @RequestHeader(value = "X-Internal-Token", required = false) String internalToken,
            @Valid @RequestBody AccountPasswordRequest request,
            HttpServletRequest httpRequest) {
        requireInternalToken(internalToken);
        JwtIdentity identity = accessTokenAuthenticator.authenticate(authorization);
        accountService.verifyDeletion(identity, request, clientIpResolver.resolve(httpRequest));
        return ResponseEntity.noContent().build();
    }

    @PostMapping("/delete")
    public ResponseEntity<Void> delete(
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization,
            @RequestHeader(value = "X-Internal-Token", required = false) String internalToken,
            @Valid @RequestBody AccountPasswordRequest request,
            HttpServletRequest httpRequest) {
        requireInternalToken(internalToken);
        JwtIdentity identity = accessTokenAuthenticator.authenticate(authorization);
        accountService.deleteAccount(identity, request, clientIpResolver.resolve(httpRequest));
        return ResponseEntity.noContent()
                .header(HttpHeaders.SET_COOKIE, refreshCookieFactory.clear().toString())
                .build();
    }

    private void requireInternalToken(String provided) {
        String expected = authProperties.getInternalToken();
        if (expected == null || expected.isBlank()) {
            return;
        }
        byte[] expectedBytes = expected.getBytes(StandardCharsets.UTF_8);
        byte[] providedBytes = provided == null ? new byte[0] : provided.getBytes(StandardCharsets.UTF_8);
        if (!MessageDigest.isEqual(expectedBytes, providedBytes)) {
            throw new BusinessException(ErrorCode.USR_FORBIDDEN_001);
        }
    }
}
