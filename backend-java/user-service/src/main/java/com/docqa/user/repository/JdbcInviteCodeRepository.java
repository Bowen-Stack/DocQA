package com.docqa.user.repository;

import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.UserRole;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcInviteCodeRepository implements InviteCodeRepository {

    private static final String COLUMNS = "id, tenant_id, code_hash, code_prefix, role, max_uses, used_count, "
            + "expires_at, created_by, revoked, revoked_at, revoked_by, created_at";

    private static final RowMapper<InviteCodeRow> ROW_MAPPER = JdbcInviteCodeRepository::mapRow;

    private final JdbcTemplate jdbcTemplate;

    public JdbcInviteCodeRepository(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @Override
    public void insert(UUID tenantId, InviteCodeRow row) {
        Timestamp createdAt = Timestamp.from(row.createdAt());
        Timestamp expiresAt = Timestamp.from(row.expiresAt());
        jdbcTemplate.update("""
                        INSERT INTO invite_code (
                            tenant_id, id, code_hash, code_prefix, role, max_uses, used_count,
                            expires_at, created_by, revoked, revoked_at, revoked_by, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                tenantId.toString(),
                row.id().toString(),
                row.codeHash(),
                row.codePrefix(),
                row.role().name(),
                row.maxUses(),
                row.usedCount(),
                expiresAt,
                row.createdBy().toString(),
                row.revoked(),
                row.revokedAt() == null ? null : Timestamp.from(row.revokedAt()),
                row.revokedBy() == null ? null : row.revokedBy().toString(),
                createdAt,
                createdAt);
    }

    @Override
    public Optional<InviteCodeRow> findByHash(String codeHash) {
        // 控制面：邀请码摘要本身即凭证作用域，注册时尚无 tenantId；随后的消费/吊销都带 tenant_id 谓词。
        return jdbcTemplate.query(
                        "SELECT " + COLUMNS + " FROM invite_code WHERE code_hash = ?",
                        ROW_MAPPER,
                        codeHash)
                .stream()
                .findFirst();
    }

    @Override
    public Optional<InviteCodeRow> findById(UUID tenantId, UUID id) {
        return jdbcTemplate.query(
                        "SELECT " + COLUMNS + " FROM invite_code WHERE tenant_id = ? AND id = ?",
                        ROW_MAPPER,
                        tenantId.toString(), id.toString())
                .stream()
                .findFirst();
    }

    @Override
    public List<InviteCodeRow> findPage(
            UUID tenantId, Instant beforeCreatedAt, UUID beforeId, int limit) {
        StringBuilder sql = new StringBuilder("SELECT ").append(COLUMNS)
                .append(" FROM invite_code WHERE tenant_id = ?");
        List<Object> args = new ArrayList<>();
        args.add(tenantId.toString());
        if (beforeCreatedAt != null && beforeId != null) {
            sql.append(" AND (created_at < ? OR (created_at = ? AND id < ?))");
            Timestamp cursor = Timestamp.from(beforeCreatedAt);
            args.add(cursor);
            args.add(cursor);
            args.add(beforeId.toString());
        }
        sql.append(" ORDER BY created_at DESC, id DESC LIMIT ?");
        args.add(limit);
        return jdbcTemplate.query(sql.toString(), ROW_MAPPER, args.toArray());
    }

    @Override
    public int consume(UUID tenantId, String codeHash, Instant now) {
        return jdbcTemplate.update("""
                        UPDATE invite_code
                        SET used_count = used_count + 1, updated_at = ?
                        WHERE tenant_id = ? AND code_hash = ?
                          AND revoked = FALSE AND expires_at > ? AND used_count < max_uses
                        """,
                Timestamp.from(now),
                tenantId.toString(),
                codeHash,
                Timestamp.from(now));
    }

    @Override
    public int revoke(UUID tenantId, UUID id, UUID revokedBy, Instant now) {
        Timestamp timestamp = Timestamp.from(now);
        return jdbcTemplate.update("""
                        UPDATE invite_code
                        SET revoked = TRUE, revoked_at = ?, revoked_by = ?, updated_at = ?
                        WHERE tenant_id = ? AND id = ? AND revoked = FALSE
                        """,
                timestamp,
                revokedBy.toString(),
                timestamp,
                tenantId.toString(),
                id.toString());
    }

    private static InviteCodeRow mapRow(ResultSet rs, int rowNum) throws SQLException {
        String revokedBy = rs.getString("revoked_by");
        Timestamp revokedAt = rs.getTimestamp("revoked_at");
        return new InviteCodeRow(
                UUID.fromString(rs.getString("id")),
                UUID.fromString(rs.getString("tenant_id")),
                rs.getString("code_hash"),
                rs.getString("code_prefix"),
                UserRole.from(rs.getString("role")),
                rs.getInt("max_uses"),
                rs.getInt("used_count"),
                rs.getTimestamp("expires_at").toInstant(),
                UUID.fromString(rs.getString("created_by")),
                rs.getBoolean("revoked"),
                revokedAt == null ? null : revokedAt.toInstant(),
                revokedBy == null ? null : UUID.fromString(revokedBy),
                rs.getTimestamp("created_at").toInstant());
    }
}