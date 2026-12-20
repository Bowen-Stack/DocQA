package com.docqa.user.controller;

import com.docqa.common.api.ApiResponse;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.dto.CreateTenantRequest;
import com.docqa.user.dto.TenantCreatedData;
import com.docqa.user.error.RateLimitedException;
import com.docqa.user.service.RateLimitDecision;
import com.docqa.user.service.RegistrationRateLimiter;
import com.docqa.user.service.TenantProvisioningService;
import com.docqa.user.web.ClientIpResolver;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 租户供给端点。不受 JWT 守卫——引导期还没有任何租户存在；
 * 由独立共享令牌保护，令牌未配置时 service 层一律 403。
 *
 * <p>路径登记在 {@code PublicPaths} 免 Bearer 白名单里，网关与 user-service 的 Bearer 门禁
 * 都会放行；真正的鉴权仍是控制器/服务层的 {@code X-Bootstrap-Token} 校验。请求进入业务逻辑前
 * 复用注册接口的 Redis 固定窗口限流（按解析后的客户端 IP + 固定 scope 计数），避免共享令牌被在线爆破。
 *
 * <p>刻意不放进 AuthController：登录/注册是「租户内身份」，供给是「创建租户本身」，
 * 两者的鉴权模型不同，混在一起容易让人误以为普通用户可以自助建租户。
 */
@RestController
@RequestMapping("/api/v1/admin/tenants")
public class TenantAdminController {

    public static final String TOKEN_HEADER = "X-Bootstrap-Token";
    private static final String RATE_LIMIT_SCOPE = "tenant-provisioning";

    private final TenantProvisioningService provisioningService;
    private final ClientIpResolver clientIpResolver;
    private final RegistrationRateLimiter rateLimiter;

    public TenantAdminController(
            TenantProvisioningService provisioningService,
            ClientIpResolver clientIpResolver,
            RegistrationRateLimiter rateLimiter) {
        this.provisioningService = provisioningService;
        this.clientIpResolver = clientIpResolver;
        this.rateLimiter = rateLimiter;
    }

    @PostMapping
    public ResponseEntity<ApiResponse<TenantCreatedData>> create(
            @RequestHeader(value = TOKEN_HEADER, required = false) String bootstrapToken,
            @Valid @RequestBody CreateTenantRequest request,
            HttpServletRequest httpRequest) {
        RateLimitDecision decision =
                rateLimiter.check(clientIpResolver.resolve(httpRequest), RATE_LIMIT_SCOPE);
        if (!decision.allowed()) {
            throw new RateLimitedException(ErrorCode.COM_RATE_LIMIT_001, decision.retryAfterSeconds());
        }
        TenantCreatedData created = provisioningService.create(bootstrapToken, request);
        return ResponseEntity.status(HttpStatus.CREATED).body(ApiResponse.ok(created));
    }
}
