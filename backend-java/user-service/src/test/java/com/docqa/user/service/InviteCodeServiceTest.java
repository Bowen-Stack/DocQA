package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.common.api.KeysetCursor;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.InviteCodeStatus;
import com.docqa.user.domain.UserRole;
import com.docqa.user.dto.InviteCodeCreatedData;
import com.docqa.user.dto.InviteCodeData;
import com.docqa.user.dto.InviteCodeListData;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.InviteCodeRepository;
import com.docqa.user.support.Fingerprints;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

class InviteCodeServiceTest {

    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final UUID TENANT_ID = UUID.fromString("00000000-0000-0000-0000-0000000000d4");
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID INVITE_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f1");

    private InviteCodeRepository repository;
    private AuditEventRepository auditRepository;
    private InviteCodeService service;

    @BeforeEach
    void setUp() {
        repository = mock(InviteCodeRepository.class);
        auditRepository = mock(AuditEventRepository.class);
        service = new InviteCodeService(repository, auditRepository, java.time.Clock.fixed(NOW, java.time.ZoneOffset.UTC));
    }

    @Test
    void createStoresOnlyHashAndPrefixAndReturnsPlaintextOnce() {
        Instant expiresAt = NOW.plus(Duration.ofDays(7));

        InviteCodeCreatedData created = service.create(TENANT_ID, ADMIN_ID, UserRole.USER, 3, expiresAt);

        assertThat(created.code()).startsWith("INV-").hasSize(36);
        assertThat(created.maskedCode()).isEqualTo(created.code().substring(0, 12) + "********");
        assertThat(created.maskedCode()).doesNotContain(created.code().substring(12));
        assertThat(created.role()).isEqualTo(UserRole.USER);
        assertThat(created.maxUses()).isEqualTo(3);
        assertThat(created.usedCount()).isZero();
        assertThat(created.status()).isEqualTo(InviteCodeStatus.ACTIVE);
        assertThat(created.expiresAt()).isEqualTo(expiresAt);
        assertThat(created.createdBy()).isEqualTo(ADMIN_ID);
        assertThat(created.createdAt()).isEqualTo(NOW);

        ArgumentCaptor<InviteCodeRow> rowCaptor = ArgumentCaptor.forClass(InviteCodeRow.class);
        verify(repository).insert(eq(TENANT_ID), rowCaptor.capture());
        InviteCodeRow stored = rowCaptor.getValue();
        assertThat(stored.codeHash()).isEqualTo(Fingerprints.sha256(created.code()));
        assertThat(stored.codeHash()).isNotEqualTo(created.code()).hasSize(64);
        assertThat(stored.codePrefix()).isEqualTo(created.code().substring(0, 12));
        assertThat(stored.revoked()).isFalse();

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> payload = ArgumentCaptor.forClass(Map.class);
        verify(auditRepository).insert(
                eq(TENANT_ID), eq(ADMIN_ID), eq(InviteCodeService.EVENT_CREATED), payload.capture(), eq(NOW));
        assertThat(payload.getValue())
                .containsEntry("inviteCodeId", created.inviteCodeId().toString())
                .containsEntry("role", "USER")
                .doesNotContainValue(created.code())
                .doesNotContainValue(stored.codeHash());
    }

    @Test
    void createRejectsInvalidUsesAndExpiryWindows() {
        assertValidation(() -> service.create(TENANT_ID, ADMIN_ID, UserRole.USER, 0, NOW.plusSeconds(60)), "maxUses");
        assertValidation(() -> service.create(TENANT_ID, ADMIN_ID, UserRole.USER, 1001, NOW.plusSeconds(60)), "maxUses");
        assertValidation(() -> service.create(TENANT_ID, ADMIN_ID, UserRole.USER, 1, NOW), "expiresAt");
        assertValidation(() -> service.create(
                TENANT_ID, ADMIN_ID, UserRole.USER, 1, NOW.plus(Duration.ofDays(366))), "expiresAt");
        verify(repository, never()).insert(any(), any());
    }

    @Test
    void listReturnsMaskedRowsWithDerivedStatusAndKeysetCursor() {
        Instant expiresAt = NOW.plus(Duration.ofDays(1));
        List<InviteCodeRow> rows = List.of(
                row(INVITE_ID, false, expiresAt, 1, 0, NOW.minusSeconds(1)),
                row(UUID.randomUUID(), false, expiresAt, 1, 1, NOW.minusSeconds(2)),
                row(UUID.randomUUID(), true, expiresAt, 1, 0, NOW.minusSeconds(3)));
        when(repository.findPage(TENANT_ID, null, null, 3)).thenReturn(rows);

        InviteCodeListData page = service.list(TENANT_ID, null, 2);

        assertThat(page.items()).hasSize(2);
        assertThat(page.items().get(0).status()).isEqualTo(InviteCodeStatus.ACTIVE);
        assertThat(page.items().get(1).status()).isEqualTo(InviteCodeStatus.EXHAUSTED);
        assertThat(page.items()).allSatisfy(item -> {
            assertThat(item.maskedCode()).endsWith("********");
            assertThat(item.createdBy()).isEqualTo(ADMIN_ID);
        });
        assertThat(page.limit()).isEqualTo(2);
        assertThat(KeysetCursor.decode(page.nextCursor())).hasValueSatisfying(cursor -> {
            assertThat(cursor.id()).isEqualTo(rows.get(1).id());
            assertThat(cursor.sortKey()).isEqualTo(rows.get(1).createdAt());
        });
    }

    @Test
    void listRejectsInvalidLimitAndCursor() {
        assertValidation(() -> service.list(TENANT_ID, null, 0), "limit");
        assertValidation(() -> service.list(TENANT_ID, null, 101), "limit");
        assertValidation(() -> service.list(TENANT_ID, "not-a-cursor", 20), "cursor");
        verify(repository, never()).findPage(any(), any(), any(), org.mockito.ArgumentMatchers.anyInt());
    }

    @Test
    void revokeMarksOnceAndAudits() {
        InviteCodeRow active = row(INVITE_ID, false, NOW.plus(Duration.ofDays(1)), 2, 0, NOW.minusSeconds(1));
        when(repository.findById(TENANT_ID, INVITE_ID)).thenReturn(Optional.of(active));
        when(repository.revoke(TENANT_ID, INVITE_ID, ADMIN_ID, NOW)).thenReturn(1);

        InviteCodeData revoked = service.revoke(TENANT_ID, ADMIN_ID, INVITE_ID);

        assertThat(revoked.status()).isEqualTo(InviteCodeStatus.REVOKED);
        assertThat(revoked.revokedAt()).isEqualTo(NOW);
        verify(auditRepository).insert(
                eq(TENANT_ID),
                eq(ADMIN_ID),
                eq(InviteCodeService.EVENT_REVOKED),
                eq(Map.of("inviteCodeId", INVITE_ID.toString())),
                eq(NOW));
    }

    @Test
    void revokingAnAlreadyRevokedCodeIsIdempotentAndDoesNotReAudit() {
        InviteCodeRow revokedRow = new InviteCodeRow(
                INVITE_ID, TENANT_ID, "hash", "INV-abcdefgh", UserRole.USER, 1, 0,
                NOW.plus(Duration.ofDays(1)), ADMIN_ID, true, NOW.minusSeconds(5), ADMIN_ID, NOW.minusSeconds(9));
        when(repository.findById(TENANT_ID, INVITE_ID)).thenReturn(Optional.of(revokedRow));

        InviteCodeData result = service.revoke(TENANT_ID, ADMIN_ID, INVITE_ID);

        assertThat(result.status()).isEqualTo(InviteCodeStatus.REVOKED);
        verify(repository, never()).revoke(any(), any(), any(), any());
        verify(auditRepository, never()).insert(any(), any(), any(), any(), any());
    }

    @Test
    void revokingUnknownCodeReturnsNotFound() {
        when(repository.findById(TENANT_ID, INVITE_ID)).thenReturn(Optional.empty());

        assertThatThrownBy(() -> service.revoke(TENANT_ID, ADMIN_ID, INVITE_ID))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.COM_NOT_FOUND_001));
    }

    private static InviteCodeRow row(
            UUID id, boolean revoked, Instant expiresAt, int maxUses, int usedCount, Instant createdAt) {
        return new InviteCodeRow(
                id, TENANT_ID, "hash-" + id, "INV-abcdefgh", UserRole.USER, maxUses, usedCount,
                expiresAt, ADMIN_ID, revoked, revoked ? NOW.minusSeconds(1) : null,
                revoked ? ADMIN_ID : null, createdAt);
    }

    private static void assertValidation(
            org.assertj.core.api.ThrowableAssert.ThrowingCallable callable, String field) {
        assertThatThrownBy(callable)
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.COM_VALIDATION_001);
                    assertThat(ex.getFieldViolations()).singleElement()
                            .satisfies(v -> assertThat(v.field()).isEqualTo(field));
                });
    }
}