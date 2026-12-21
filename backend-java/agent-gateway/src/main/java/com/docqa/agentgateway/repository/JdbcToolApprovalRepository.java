package com.docqa.agentgateway.repository;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcToolApprovalRepository implements ToolApprovalRepository {

    private static final TypeReference<List<UUID>> UUID_LIST_TYPE = new TypeReference<>() {
    };

    static final String COLUMNS = """
            id, tenant_id, conversation_id, requester_id, trace_id, question_hash, question,
            document_ids_json, tool_name, tool_input, status, approver_id, decided_at,
            created_at, updated_at
            """;

    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper;
    private final RowMapper<ToolApprovalRow> rowMapper = this::mapRow;

    public JdbcToolApprovalRepository(JdbcTemplate jdbcTemplate, ObjectMapper objectMapper) {
        this.jdbcTemplate = jdbcTemplate;
        this.objectMapper = objectMapper;
    }

    @Override
    public void insert(ToolApprovalRow row) {
        jdbcTemplate.update("""
                        INSERT INTO tool_approval
                          (id, tenant_id, conversation_id, requester_id, trace_id, question_hash, question,
                           document_ids_json, tool_name, tool_input, status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                        """,
                row.id().toString(),
                row.tenantId().toString(),
                row.conversationId().toString(),
                row.requesterId().toString(),
                row.traceId(),
                row.questionHash(),
                row.question(),
                documentIdsJson(row.documentIds()),
                row.toolName(),
                row.toolInput(),
                Timestamp.from(row.createdAt()),
                Timestamp.from(row.updatedAt()));
    }

    @Override
    public Optional<ToolApprovalRow> findById(UUID tenantId, UUID id) {
        return jdbcTemplate.query(
                        "SELECT " + COLUMNS + " FROM tool_approval WHERE tenant_id = ? AND id = ?",
                        rowMapper,
                        tenantId.toString(),
                        id.toString())
                .stream()
                .findFirst();
    }

    @Override
    public Optional<ToolApprovalRow> findLatestPending(
            UUID tenantId, UUID conversationId, String questionHash, UUID requesterId) {
        return jdbcTemplate.query("""
                        SELECT %s FROM tool_approval
                        WHERE tenant_id = ? AND conversation_id = ? AND question_hash = ?
                          AND requester_id = ? AND status = 'PENDING'
                        ORDER BY created_at DESC, id DESC LIMIT 1
                        """.formatted(COLUMNS),
                rowMapper,
                tenantId.toString(),
                conversationId.toString(),
                questionHash,
                requesterId.toString())
                .stream()
                .findFirst();
    }

    @Override
    public Optional<ToolApprovalRow> findApproved(
            UUID tenantId, UUID conversationId, String questionHash, UUID requesterId) {
        return jdbcTemplate.query("""
                        SELECT %s FROM tool_approval
                        WHERE tenant_id = ? AND conversation_id = ? AND question_hash = ?
                          AND requester_id = ? AND status = 'APPROVED'
                          AND approver_id IS NOT NULL AND approver_id <> requester_id
                        ORDER BY decided_at DESC, id DESC LIMIT 1
                        """.formatted(COLUMNS),
                rowMapper,
                tenantId.toString(),
                conversationId.toString(),
                questionHash,
                requesterId.toString())
                .stream()
                .findFirst();
    }

    @Override
    public int decide(UUID tenantId, UUID id, UUID approverId, String status, Instant now) {
        return jdbcTemplate.update("""
                        UPDATE tool_approval
                        SET status = ?, approver_id = ?, decided_at = ?, updated_at = ?
                        WHERE tenant_id = ? AND id = ? AND status = 'PENDING'
                          AND requester_id <> ?
                        """,
                status,
                approverId.toString(),
                Timestamp.from(now),
                Timestamp.from(now),
                tenantId.toString(),
                id.toString(),
                approverId.toString());
    }

    @Override
    public int markConsumed(UUID tenantId, UUID id, Instant now) {
        return jdbcTemplate.update("""
                        UPDATE tool_approval
                        SET status = 'CONSUMED', updated_at = ?
                        WHERE tenant_id = ? AND id = ? AND status = 'APPROVED'
                        """,
                Timestamp.from(now),
                tenantId.toString(),
                id.toString());
    }

    @Override
    public List<ToolApprovalRow> findPage(UUID tenantId, String status, int limit) {
        if (status == null || status.isBlank()) {
            return jdbcTemplate.query(
                    "SELECT " + COLUMNS + " FROM tool_approval WHERE tenant_id = ?"
                            + " ORDER BY created_at DESC, id DESC LIMIT ?",
                    rowMapper,
                    tenantId.toString(),
                    limit);
        }
        return jdbcTemplate.query(
                "SELECT " + COLUMNS + " FROM tool_approval WHERE tenant_id = ? AND status = ?"
                        + " ORDER BY created_at DESC, id DESC LIMIT ?",
                rowMapper,
                tenantId.toString(),
                status,
                limit);
    }

    @Override
    public int deleteAllByUser(UUID tenantId, UUID userId) {
        // 注销时彻底清除该用户的审批记录（含 PENDING），其 question/tool_input
        // 可能含敏感内容，此前永远残留。删除范围由 tenant_id + requester_id 限定。
        return jdbcTemplate.update(
                "DELETE FROM tool_approval WHERE tenant_id = ? AND requester_id = ?",
                tenantId.toString(),
                userId.toString());
    }

    @Override
    public int deleteTerminalBefore(Instant cutoff, int limit) {
        return jdbcTemplate.update("""
                        DELETE FROM tool_approval
                        WHERE status <> 'PENDING' AND created_at < ?
                        ORDER BY created_at, id
                        LIMIT ?
                        """,
                Timestamp.from(cutoff),
                limit);
    }

    @Override
    public long countTerminalBefore(Instant cutoff) {
        Long count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM tool_approval WHERE status <> 'PENDING' AND created_at < ?",
                Long.class,
                Timestamp.from(cutoff));
        return count == null ? 0L : count;
    }

    @Override
    public Instant oldestTerminalBefore(Instant cutoff) {
        Timestamp oldest = jdbcTemplate.queryForObject("""
                        SELECT MIN(created_at) FROM tool_approval
                        WHERE status <> 'PENDING' AND created_at < ?
                        """,
                Timestamp.class,
                Timestamp.from(cutoff));
        return oldest == null ? null : oldest.toInstant();
    }

    private String documentIdsJson(List<UUID> documentIds) {
        if (documentIds == null || documentIds.isEmpty()) {
            return null;
        }
        try {
            return objectMapper.writeValueAsString(documentIds);
        } catch (JsonProcessingException ex) {
            throw new IllegalStateException("Unable to serialize approval document ids", ex);
        }
    }

    private List<UUID> readDocumentIds(String json) throws SQLException {
        if (json == null || json.isBlank()) {
            return List.of();
        }
        try {
            return objectMapper.readValue(json, UUID_LIST_TYPE);
        } catch (JsonProcessingException | IllegalArgumentException ex) {
            throw new SQLException("Unable to parse approval document ids", ex);
        }
    }

    private ToolApprovalRow mapRow(ResultSet rs, int rowNum) throws SQLException {
        return new ToolApprovalRow(
                UUID.fromString(rs.getString("id")),
                UUID.fromString(rs.getString("tenant_id")),
                UUID.fromString(rs.getString("conversation_id")),
                UUID.fromString(rs.getString("requester_id")),
                rs.getString("trace_id"),
                rs.getString("question_hash"),
                rs.getString("question"),
                readDocumentIds(rs.getString("document_ids_json")),
                rs.getString("tool_name"),
                rs.getString("tool_input"),
                rs.getString("status"),
                rs.getString("approver_id") == null ? null : UUID.fromString(rs.getString("approver_id")),
                toInstant(rs.getTimestamp("decided_at")),
                toInstant(rs.getTimestamp("created_at")),
                toInstant(rs.getTimestamp("updated_at")));
    }

    private static Instant toInstant(Timestamp timestamp) {
        return timestamp == null ? null : timestamp.toInstant();
    }
}
