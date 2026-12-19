package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import com.docqa.user.config.AuthProperties;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.InviteGrant;
import com.docqa.user.domain.NewUser;
import com.docqa.user.domain.TenantRecord;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.TenantRepository;
import com.docqa.user.repository.UserRepository;
import com.docqa.user.support.Fingerprints;
import com.docqa.user.support.InMemoryInviteCodeRepository;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

class InviteRegistrationServiceTest {

    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final UUID DEFAULT_TENANT = TenantContext.DEFAULT_TENANT_ID;
    private static final UUID OTHER_TENANT = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID INVITE_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f1");
    private static final String RAW_CODE = "INV-abcdefghijklmnopqrstuvwxyz012345";

    private final InMemoryInviteCodeRepository inviteCodeRepository = new InMemoryInviteCodeRepository();
    private UserRepository userRepository;
    private AuditEventRepository auditEventRepository;
    private TenantRepository tenantRepository;
    private AuthProperties authProperties;
    private InviteRegistrationService service;
    private List<NewUser> insertedUsers;
    private List<Set<UserRole>> insertedRoles;

    @BeforeEach
    void setUp() {
        userRepository = mock(UserRepository.class);
        auditEventRepository = mock(AuditEventRepository.class);
        tenantRepository = mock(TenantRepository.class);
        authProperties = new AuthProperties();
        insertedUsers = new CopyOnWriteArrayList<>();
        insertedRoles = new CopyOnWriteArrayList<>();
        when(userRepository.existsByUsername(any(), anyString())).thenReturn(false);
        doAnswer(invocation -> {
            insertedUsers.add(invocation.getArgument(1));
            insertedRoles.add(invocation.getArgument(2));
            return null;
        }).when(userRepository).insert(any(), any(), any());

        service = new InviteRegistrationService(
                inviteCodeRepository,
                userRepository,
                auditEventRepository,
                new TenantResolver(tenantRepository, authProperties),
                new BCryptPasswordEncoder(4),
                java.time.Clock.fixed(NOW, java.time.ZoneOffset.UTC),
                org.springframework.transaction.support.TransactionOperations.withoutTransaction());
    }

    @Test
    void validCodeConsumesOneUseCreatesUserWithRoleAndAuditsWithoutPlaintext() {
        InviteCodeRow row = seed(RAW_CODE, DEFAULT_TENANT, UserRole.ADMIN, 2, 0, NOW.plus(Duration.ofHours(1)), false);

        InviteGrant grant = service.register(RAW_CODE, "zhang.wei", "correct-horse-9", DEFAULT_TENANT);

        assertThat(grant.tenantId()).isEqualTo(DEFAULT_TENANT);
        assertThat(grant.role()).isEqualTo(UserRole.ADMIN);
        assertThat(grant.inviteCodeId()).isEqualTo(row.id());
        assertThat(inviteCodeRepository.raw(row.id())).get().extracting(InviteCodeRow::usedCount).isEqualTo(1);
        assertThat(insertedUsers).singleElement().satisfies(user -> {
            assertThat(user.id()).isEqualTo(grant.userId());
            assertThat(user.username()).isEqualTo("zhang.wei");
            assertThat(user.status()).isEqualTo(UserStatus.ACTIVE);
            assertThat(user.passwordHash()).startsWith("$2");
        });
        assertThat(insertedRoles).containsExactly(Set.of(UserRole.USER, UserRole.ADMIN));

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> payload = ArgumentCaptor.forClass(Map.class);
        verify(auditEventRepository).insert(
                org.mockito.ArgumentMatchers.eq(DEFAULT_TENANT),
                org.mockito.ArgumentMatchers.eq(grant.userId()),
                org.mockito.ArgumentMatchers.eq(InviteRegistrationService.EVENT_USED),
                payload.capture(),
                org.mockito.ArgumentMatchers.eq(NOW));
        assertThat(payload.getValue())
                .containsEntry("inviteCodeId", row.id().toString())
                .containsEntry("role", "ADMIN")
                .doesNotContainValue(RAW_CODE)
                .doesNotContainValue(Fingerprints.sha256(RAW_CODE));
    }

    @Test
    void userRoleInviteGrantsOnlyUserRole() {
        seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        service.register(RAW_CODE, "li.na", "correct-horse-9", null);

        assertThat(insertedRoles).containsExactly(Set.of(UserRole.USER));
    }

    @Test
    void unknownCodeIsRejectedWithoutSideEffects() {
        assertInvalid(() -> service.register("INV-does-not-exist", "zhang.wei", "correct-horse-9", null));
        assertThat(insertedUsers).isEmpty();
        verify(auditEventRepository, never()).insert(any(), any(), any(), any(), any());
    }

    @Test
    void expiredCodeIsRejected() {
        InviteCodeRow row = seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 4, 0, NOW, false);

        assertInvalid(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", null));
        assertThat(inviteCodeRepository.raw(row.id()).orElseThrow().usedCount()).isZero();
        assertThat(insertedUsers).isEmpty();
    }

    @Test
    void revokedCodeIsRejected() {
        InviteCodeRow row = seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 4, 0, NOW.plus(Duration.ofHours(1)), true);

        assertInvalid(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", null));
        assertThat(inviteCodeRepository.raw(row.id()).orElseThrow().usedCount()).isZero();
        assertThat(insertedUsers).isEmpty();
    }

    @Test
    void exhaustedCodeIsRejected() {
        seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 1, NOW.plus(Duration.ofHours(1)), false);

        assertInvalid(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", null));
        assertThat(insertedUsers).isEmpty();
    }

    @Test
    void singleUseCodeCannotBeReusedForAnotherAccount() {
        seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        service.register(RAW_CODE, "first.user", "correct-horse-9", null);

        assertInvalid(() -> service.register(RAW_CODE, "second.user", "correct-horse-9", null));
        assertThat(insertedUsers).extracting(NewUser::username).containsExactly("first.user");
    }

    @Test
    void codeBelongingToUnlistedTenantIsTreatedAsInvalid() {
        when(tenantRepository.findById(OTHER_TENANT))
                .thenReturn(Optional.of(new TenantRecord(OTHER_TENANT, "acme", "ACTIVE")));
        InviteCodeRow row = seed(RAW_CODE, OTHER_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        assertInvalid(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", null));
        assertThat(inviteCodeRepository.raw(row.id()).orElseThrow().usedCount()).isZero();
        assertThat(insertedUsers).isEmpty();
    }

    @Test
    void requestedTenantMustMatchInviteTenant() {
        InviteCodeRow row = seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        assertInvalid(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", OTHER_TENANT));
        assertThat(inviteCodeRepository.raw(row.id()).orElseThrow().usedCount()).isZero();
    }

    @Test
    void resolveTenantIdReadsScopeWithoutConsumingTheCode() {
        InviteCodeRow row = seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        assertThat(service.resolveTenantId("  " + RAW_CODE + "  ")).isEqualTo(DEFAULT_TENANT);
        assertThat(inviteCodeRepository.raw(row.id()).orElseThrow().usedCount()).isZero();
    }

    @Test
    void duplicateUsernameFailsWithConflict() {
        seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);
        when(userRepository.existsByUsername(DEFAULT_TENANT, "zhang.wei")).thenReturn(true);

        assertThatThrownBy(() -> service.register(RAW_CODE, "zhang.wei", "correct-horse-9", null))
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_CONFLICT_001);
                    assertThat(ex.getFieldViolations()).singleElement()
                            .satisfies(v -> assertThat(v.field()).isEqualTo("username"));
                });
    }

    @Test
    void concurrentRedemptionOfTheLastUseAllowsExactlyOneSuccess() throws Exception {
        seed(RAW_CODE, DEFAULT_TENANT, UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);
        int threads = 8;
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch ready = new CountDownLatch(threads);
        CountDownLatch start = new CountDownLatch(1);
        List<Callable<Boolean>> tasks = new ArrayList<>();
        for (int i = 0; i < threads; i++) {
            String username = "user." + i;
            tasks.add(() -> {
                ready.countDown();
                start.await(5, TimeUnit.SECONDS);
                try {
                    service.register(RAW_CODE, username, "correct-horse-9", null);
                    return true;
                } catch (BusinessException ex) {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_INVITE_001);
                    return false;
                }
            });
        }
        List<Future<Boolean>> futures = tasks.stream().map(pool::submit).toList();
        assertThat(ready.await(5, TimeUnit.SECONDS)).isTrue();
        start.countDown();
        int successes = 0;
        for (Future<Boolean> future : futures) {
            if (future.get(10, TimeUnit.SECONDS)) {
                successes++;
            }
        }
        pool.shutdownNow();

        assertThat(successes).isEqualTo(1);
        assertThat(insertedUsers).hasSize(1);
        assertThat(inviteCodeRepository.findByHash(Fingerprints.sha256(RAW_CODE)))
                .get().extracting(InviteCodeRow::usedCount).isEqualTo(1);
    }

    private InviteCodeRow seed(
            String rawCode,
            UUID tenantId,
            UserRole role,
            int maxUses,
            int usedCount,
            Instant expiresAt,
            boolean revoked) {
        InviteCodeRow row = new InviteCodeRow(
                INVITE_ID,
                tenantId,
                Fingerprints.sha256(rawCode),
                rawCode.substring(0, 12),
                role,
                maxUses,
                usedCount,
                expiresAt,
                ADMIN_ID,
                revoked,
                revoked ? NOW.minusSeconds(10) : null,
                revoked ? ADMIN_ID : null,
                NOW.minusSeconds(20));
        inviteCodeRepository.insert(tenantId, row);
        return row;
    }

    private static void assertInvalid(org.assertj.core.api.ThrowableAssert.ThrowingCallable callable) {
        assertThatThrownBy(callable)
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_INVITE_001);
                    assertThat(ex.getDetail()).contains("邀请码");
                });
    }
}