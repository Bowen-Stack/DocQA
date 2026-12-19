package com.docqa.user.repository;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.UserRole;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;

class JdbcInviteCodeRepositoryTest {

    private static final UUID TENANT_ID = UUID.fromString("00000000-0000-0000-0000-0000000000d4");
    private static final UUID INVITE_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f1");
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID CURSOR_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f2");
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private final JdbcTemplate jdbcTemplate = mock(JdbcTemplate.class);
    private final JdbcInviteCodeRepository repository = new JdbcInviteCodeRepository(jdbcTemplate);

    @Test
    void insertWritesTenantAndDigestColumns() {
        InviteCodeRow row = row(INVITE_ID, NOW);

        repository.insert(TENANT_ID, row);

        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        ArgumentCaptor<Object[]> args = ArgumentCaptor.forClass(Object[].class);
        verify(jdbcTemplate).update(sql.capture(), args.capture());
        assertThat(sql.getValue())
                .contains("INSERT INTO invite_code")
                .contains("tenant_id")
                .contains("code_hash")
                .contains("revoked");
        assertThat(args.getValue()).containsExactly(
                TENANT_ID.toString(),
                INVITE_ID.toString(),
                row.codeHash(),
                row.codePrefix(),
                "USER",
                2,
                0,
                Timestamp.from(row.expiresAt()),
                ADMIN_ID.toString(),
                false,
                null,
                null,
                Timestamp.from(NOW),
                Timestamp.from(NOW));
    }

    @Test
    void findByHashLooksUpByDigestOnly() {
        InviteCodeRow row = row(INVITE_ID, NOW);
        when(jdbcTemplate.query(anyString(), any(RowMapper.class), eq("digest")))
                .thenReturn(List.of(row));

        Optional<InviteCodeRow> found = repository.findByHash("digest");

        assertThat(found).contains(row);
        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        verify(jdbcTemplate).query(sql.capture(), any(RowMapper.class), eq("digest"));
        assertThat(sql.getValue())
                .contains("FROM invite_code WHERE code_hash = ?")
                .doesNotContain("digest");
    }

    @Test
    void findByIdScopesByTenant() {
        InviteCodeRow row = row(INVITE_ID, NOW);
        when(jdbcTemplate.query(anyString(), any(RowMapper.class),
                eq(TENANT_ID.toString()), eq(INVITE_ID.toString())))
                .thenReturn(List.of(row));

        assertThat(repository.findById(TENANT_ID, INVITE_ID)).contains(row);
        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        verify(jdbcTemplate).query(sql.capture(), any(RowMapper.class),
                eq(TENANT_ID.toString()), eq(INVITE_ID.toString()));
        assertThat(sql.getValue()).contains("WHERE tenant_id = ? AND id = ?");
    }

    @Test
    void findPageBindsTenantCursorAndLimitInOrder() {
        repository.findPage(TENANT_ID, NOW, CURSOR_ID, 21);

        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        verify(jdbcTemplate).query(sql.capture(), any(RowMapper.class),
                eq(TENANT_ID.toString()),
                eq(Timestamp.from(NOW)),
                eq(Timestamp.from(NOW)),
                eq(CURSOR_ID.toString()),
                eq(21));
        assertThat(sql.getValue())
                .contains("FROM invite_code WHERE tenant_id = ?")
                .contains("AND (created_at < ? OR (created_at = ? AND id < ?))")
                .contains("ORDER BY created_at DESC, id DESC LIMIT ?");
    }

    @Test
    void consumeUsesConditionalAtomicIncrement() {
        when(jdbcTemplate.update(anyString(), any(), any(), any(), any())).thenReturn(1);

        int updated = repository.consume(TENANT_ID, "digest", NOW);

        assertThat(updated).isEqualTo(1);
        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        ArgumentCaptor<Object[]> args = ArgumentCaptor.forClass(Object[].class);
        verify(jdbcTemplate).update(sql.capture(), args.capture());
        assertThat(sql.getValue())
                .contains("SET used_count = used_count + 1")
                .contains("WHERE tenant_id = ? AND code_hash = ?")
                .contains("revoked = FALSE")
                .contains("expires_at > ?")
                .contains("used_count < max_uses");
        assertThat(args.getValue()).containsExactly(
                Timestamp.from(NOW), TENANT_ID.toString(), "digest", Timestamp.from(NOW));
    }

    @Test
    void revokeOnlyTransitionsNonRevokedRowInTenant() {
        when(jdbcTemplate.update(anyString(), any(), any(), any(), any(), any())).thenReturn(1);

        int updated = repository.revoke(TENANT_ID, INVITE_ID, ADMIN_ID, NOW);

        assertThat(updated).isEqualTo(1);
        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        ArgumentCaptor<Object[]> args = ArgumentCaptor.forClass(Object[].class);
        verify(jdbcTemplate).update(sql.capture(), args.capture());
        assertThat(sql.getValue())
                .contains("SET revoked = TRUE, revoked_at = ?, revoked_by = ?, updated_at = ?")
                .contains("WHERE tenant_id = ? AND id = ? AND revoked = FALSE");
        assertThat(args.getValue()).containsExactly(
                Timestamp.from(NOW),
                ADMIN_ID.toString(),
                Timestamp.from(NOW),
                TENANT_ID.toString(),
                INVITE_ID.toString());
    }

    private static InviteCodeRow row(UUID id, Instant createdAt) {
        return new InviteCodeRow(
                id,
                TENANT_ID,
                "digest",
                "INV-abcdefgh",
                UserRole.USER,
                2,
                0,
                NOW.plusSeconds(3600),
                ADMIN_ID,
                false,
                null,
                null,
                createdAt);
    }
}