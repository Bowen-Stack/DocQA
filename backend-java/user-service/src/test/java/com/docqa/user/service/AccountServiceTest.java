package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.UserCredentials;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import com.docqa.user.dto.AccountPasswordRequest;
import com.docqa.user.error.RateLimitedException;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.UserRepository;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

@ExtendWith(MockitoExtension.class)
class AccountServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");
    private static final String PASSWORD = "correct-horse-9";

    @Mock
    private UserRepository userRepository;
    @Mock
    private RefreshTokenService refreshTokenService;
    @Mock
    private AccessTokenAuthenticator accessTokenAuthenticator;
    @Mock
    private LoginRateLimiter loginRateLimiter;
    @Mock
    private AuditEventRepository auditEventRepository;

    private final BCryptPasswordEncoder encoder = new BCryptPasswordEncoder(4);
    private AccountService service;

    @BeforeEach
    void setUp() {
        service = new AccountService(
                userRepository,
                refreshTokenService,
                accessTokenAuthenticator,
                loginRateLimiter,
                encoder,
                auditEventRepository,
                Clock.fixed(NOW, ZoneOffset.UTC));
        org.mockito.Mockito.lenient().when(loginRateLimiter.check(anyString(), anyString()))
                .thenReturn(RateLimitDecision.permit());
    }

    @Test
    void verifyRejectsWrongPasswordAndCountsTheFailure() {
        when(userRepository.findCredentialsById(TENANT_ID, USER_ID)).thenReturn(Optional.of(credentials(UserStatus.ACTIVE)));

        assertThatThrownBy(() -> service.verifyDeletion(identity(Set.of(UserRole.USER)), request("wrong"), "127.0.0.1"))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_AUTH_001));
        verify(loginRateLimiter).recordFailure(anyString(), eq("127.0.0.1"));
        verify(userRepository, never()).deleteById(any(), any());
    }

    @Test
    void verifyRejectsWhenTheRateLimiterRefuses() {
        org.mockito.Mockito.lenient().when(loginRateLimiter.check(anyString(), anyString()))
                .thenReturn(RateLimitDecision.reject(30));

        assertThatThrownBy(() -> service.verifyDeletion(identity(Set.of(UserRole.USER)), request(PASSWORD), "127.0.0.1"))
                .isInstanceOf(RateLimitedException.class);
    }

    @Test
    void lastTenantAdministratorCannotDeleteTheirAccount() {
        when(userRepository.findCredentialsById(TENANT_ID, USER_ID)).thenReturn(Optional.of(credentials(UserStatus.ACTIVE)));
        when(userRepository.countOtherActiveAdmins(TENANT_ID, USER_ID)).thenReturn(0L);

        assertThatThrownBy(() -> service.verifyDeletion(
                identity(Set.of(UserRole.USER, UserRole.ADMIN)), request(PASSWORD), "127.0.0.1"))
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_VALIDATION_001);
                    assertThat(ex.getDetail()).contains("管理员");
                });
    }

    @Test
    void administratorWithAnotherActiveAdminMayDelete() {
        when(userRepository.findCredentialsById(TENANT_ID, USER_ID)).thenReturn(Optional.of(credentials(UserStatus.ACTIVE)));
        when(userRepository.countOtherActiveAdmins(TENANT_ID, USER_ID)).thenReturn(1L);

        service.verifyDeletion(identity(Set.of(UserRole.USER, UserRole.ADMIN)), request(PASSWORD), "127.0.0.1");

        verify(userRepository, never()).deleteById(any(), any());
    }

    @Test
    void deleteRemovesAccountRevokesTokensAndAudits() {
        when(userRepository.findCredentialsById(TENANT_ID, USER_ID)).thenReturn(Optional.of(credentials(UserStatus.ACTIVE)));
        when(userRepository.deleteById(TENANT_ID, USER_ID)).thenReturn(1);

        service.deleteAccount(identity(Set.of(UserRole.USER)), request(PASSWORD), "127.0.0.1");

        verify(refreshTokenService).revokeAllForUser(TENANT_ID, USER_ID);
        verify(userRepository).deleteById(TENANT_ID, USER_ID);
        verify(accessTokenAuthenticator).revokeAllIssuedBefore(USER_ID, NOW);
        verify(auditEventRepository).insert(eq(TENANT_ID), eq(USER_ID), eq("ACCOUNT_DELETED"), any(), eq(NOW));
    }

    private UserCredentials credentials(UserStatus status) {
        return new UserCredentials(USER_ID, "alice", encoder.encode(PASSWORD), status);
    }

    private static JwtIdentity identity(Set<UserRole> roles) {
        return new JwtIdentity(USER_ID, TENANT_ID, roles, "jti-1", NOW, NOW.plusSeconds(900));
    }

    private static AccountPasswordRequest request(String password) {
        return new AccountPasswordRequest(password);
    }
}
