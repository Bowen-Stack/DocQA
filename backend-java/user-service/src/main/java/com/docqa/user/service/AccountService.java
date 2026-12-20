package com.docqa.user.service;

import com.docqa.common.api.FieldViolation;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.UserCredentials;
import com.docqa.user.domain.UserRole;
import com.docqa.user.dto.AccountPasswordRequest;
import com.docqa.user.error.RateLimitedException;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.UserRepository;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 账号注销的身份侧逻辑：再次校验口令与限流、禁止最后一个管理员注销、
 * 删除账号并写入审计。个人业务数据（文档/会话/记忆）由网关在调用最终删除前清理。
 */
@Service
public class AccountService {

    private static final Logger LOGGER = LoggerFactory.getLogger(AccountService.class);
    private static final int PASSWORD_MAX_BYTES = 72;

    private final UserRepository userRepository;
    private final RefreshTokenService refreshTokenService;
    private final AccessTokenAuthenticator accessTokenAuthenticator;
    private final LoginRateLimiter loginRateLimiter;
    private final PasswordEncoder passwordEncoder;
    private final AuditEventRepository auditEventRepository;
    private final Clock clock;

    public AccountService(
            UserRepository userRepository,
            RefreshTokenService refreshTokenService,
            AccessTokenAuthenticator accessTokenAuthenticator,
            LoginRateLimiter loginRateLimiter,
            PasswordEncoder passwordEncoder,
            AuditEventRepository auditEventRepository,
            Clock clock) {
        this.userRepository = userRepository;
        this.refreshTokenService = refreshTokenService;
        this.accessTokenAuthenticator = accessTokenAuthenticator;
        this.loginRateLimiter = loginRateLimiter;
        this.passwordEncoder = passwordEncoder;
        this.auditEventRepository = auditEventRepository;
        this.clock = clock;
    }

    /** 只校验不删除：网关在清理完业务数据后才会调用最终删除。 */
    public void verifyDeletion(JwtIdentity identity, AccountPasswordRequest request, String remoteAddress) {
        requireDeletable(identity, request, remoteAddress);
    }

    /** 最终删除账号（物理删除并在同事务写审计）；同时吊销所有在途访问令牌。 */
    @Transactional
    public void deleteAccount(JwtIdentity identity, AccountPasswordRequest request, String remoteAddress) {
        UserCredentials credentials = requireDeletable(identity, request, remoteAddress);
        Instant now = clock.instant();
        refreshTokenService.revokeAllForUser(identity.tenantId(), identity.userId());
        int deleted = userRepository.deleteById(identity.tenantId(), identity.userId());
        if (deleted == 0) {
            throw new BusinessException(ErrorCode.USR_NOT_FOUND_001);
        }
        auditEventRepository.insert(
                identity.tenantId(),
                identity.userId(),
                "ACCOUNT_DELETED",
                Map.of("selfService", true),
                now);
        accessTokenAuthenticator.revokeAllIssuedBefore(identity.userId(), now);
        LOGGER.info("Account deleted: tenantId={}, userId={}, username={}",
                identity.tenantId(), identity.userId(), credentials.username());
    }

    private UserCredentials requireDeletable(
            JwtIdentity identity, AccountPasswordRequest request, String remoteAddress) {
        String remote = remoteAddress == null ? "" : remoteAddress;
        // 先限流再查库：已认证用户的 userId 稳定，避免在限流前做昂贵的 BCrypt/查库。
        String principal = identity.tenantId() + ":" + identity.userId();
        RateLimitDecision decision = loginRateLimiter.check(principal, remote);
        if (!decision.allowed()) {
            throw new RateLimitedException(ErrorCode.USR_RATE_LIMIT_001, decision.retryAfterSeconds());
        }
        UserCredentials credentials = userRepository.findCredentialsById(identity.tenantId(), identity.userId())
                .orElseThrow(() -> new BusinessException(ErrorCode.USR_AUTH_001));
        if (credentials.status() != com.docqa.user.domain.UserStatus.ACTIVE) {
            throw new BusinessException(ErrorCode.USR_DISABLED_001);
        }
        String password = request == null ? null : request.currentPassword();
        if (password == null
                || password.getBytes(StandardCharsets.UTF_8).length > PASSWORD_MAX_BYTES
                || !passwordEncoder.matches(password, credentials.passwordHash())) {
            loginRateLimiter.recordFailure(principal, remote);
            throw new BusinessException(ErrorCode.USR_AUTH_001);
        }
        if (identity.hasRole(UserRole.ADMIN)) {
            long otherAdmins = userRepository.countOtherActiveAdmins(identity.tenantId(), identity.userId());
            if (otherAdmins == 0) {
                throw new BusinessException(
                        ErrorCode.USR_VALIDATION_001,
                        "租户最后一个管理员不能直接注销，请先指定或转移管理员角色。",
                        List.of(FieldViolation.of("admin", "last active administrator")));
            }
        }
        return credentials;
    }
}
