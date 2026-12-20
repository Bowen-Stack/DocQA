package com.docqa.agentgateway.repository;

import com.docqa.agentgateway.dto.MessageHistoryRow;
import com.docqa.agentgateway.dto.StoredMessage;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcMessageRepository implements MessageRepository {

    private static final RowMapper<StoredMessage> ROW_MAPPER = JdbcMessageRepository::mapRow;

    private static final RowMapper<MessageHistoryRow> HISTORY_ROW_MAPPER =
            JdbcMessageRepository::mapHistoryRow;

    private final JdbcTemplate jdbcTemplate;

    public JdbcMessageRepository(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @Override
    public void insert(
            UUID tenantId,
            UUID id,
            UUID conversationId,
            String role,
            String content,
            int tokenCount,
            String clientRequestId,
            String traceId,
            String metadataJson,
            Instant createdAt) {
        jdbcTemplate.update("""
                        INSERT INTO message (
                            tenant_id, id, conversation_id, role, content, token_count,
                            client_request_id, trace_id, metadata, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                tenantId.toString(),
                id.toString(),
                conversationId.toString(),
                role,
                content,
                tokenCount,
                clientRequestId,
                traceId,
                metadataJson,
                Timestamp.from(createdAt));
    }

    @Override
    public List<StoredMessage> findRecent(UUID tenantId, UUID conversationId, int limit) {
        List<StoredMessage> messages = new ArrayList<>(jdbcTemplate.query("""
                        SELECT id, role, content, metadata, created_at
                        FROM message
                        WHERE tenant_id = ? AND conversation_id = ?
                        ORDER BY created_at DESC, id DESC
                        LIMIT ?
                        """,
                ROW_MAPPER,
                tenantId.toString(),
                conversationId.toString(),
                limit));
        Collections.reverse(messages);
        return messages;
    }

    @Override
    public List<MessageHistoryRow> findPage(UUID tenantId, UUID conversationId, Instant beforeCreatedAt,
            UUID beforeId, int limit) {
        StringBuilder sql = new StringBuilder("""
                        SELECT id, role, content, token_count, trace_id, created_at
                        FROM message
                        WHERE tenant_id = ? AND conversation_id = ?
                        """);
        List<Object> args = new ArrayList<>();
        args.add(tenantId.toString());
        args.add(conversationId.toString());
        if (beforeCreatedAt != null && beforeId != null) {
            sql.append(" AND (created_at < ? OR (created_at = ? AND id < ?))");
            Timestamp cursorCreatedAt = Timestamp.from(beforeCreatedAt);
            args.add(cursorCreatedAt);
            args.add(cursorCreatedAt);
            args.add(beforeId.toString());
        }
        sql.append(" ORDER BY created_at DESC, id DESC LIMIT ?");
        args.add(limit);
        return jdbcTemplate.query(sql.toString(), HISTORY_ROW_MAPPER, args.toArray());
    }

    private static MessageHistoryRow mapHistoryRow(ResultSet rs, int rowNum) throws SQLException {
        return new MessageHistoryRow(
                UUID.fromString(rs.getString("id")),
                rs.getString("role"),
                rs.getString("content"),
                rs.getInt("token_count"),
                rs.getString("trace_id"),
                rs.getTimestamp("created_at").toInstant());
    }

    private static StoredMessage mapRow(ResultSet rs, int rowNum) throws SQLException {
        Instant createdAt = rs.getTimestamp("created_at").toInstant();
        return new StoredMessage(
                UUID.fromString(rs.getString("id")),
                rs.getString("role"),
                rs.getString("content"),
                createdAt,
                rs.getString("metadata"));
    }

    @Override
    public java.util.Optional<StoredMessage> findAssistantByClientRequestId(
            UUID tenantId, UUID conversationId, String clientRequestId) {
        // 先找 user message 的 created_at，再找其后的最新 ASSISTANT message。
        // assistant message 的 client_request_id 为 null，不能直接按键查。
        List<StoredMessage> messages = jdbcTemplate.query("""
                        SELECT a.id, a.role, a.content, a.metadata, a.created_at
                        FROM message a
                        INNER JOIN message u ON u.conversation_id = a.conversation_id
                            AND u.tenant_id = a.tenant_id
                            AND u.client_request_id = ?
                            AND u.role = 'USER'
                        WHERE a.tenant_id = ? AND a.conversation_id = ?
                            AND a.role = 'ASSISTANT' AND a.created_at > u.created_at
                        ORDER BY a.created_at ASC
                        LIMIT 1
                        """,
                ROW_MAPPER,
                clientRequestId, tenantId.toString(), conversationId.toString());
        return messages.isEmpty() ? java.util.Optional.empty() : java.util.Optional.of(messages.get(0));
    }

    @Override
    public java.util.Optional<StoredMessage> findUserByClientRequestId(
            UUID tenantId, UUID conversationId, String clientRequestId) {
        List<StoredMessage> messages = jdbcTemplate.query("""
                        SELECT id, role, content, metadata, created_at
                        FROM message
                        WHERE tenant_id = ? AND conversation_id = ?
                            AND role = 'USER' AND client_request_id = ?
                        LIMIT 1
                        """,
                ROW_MAPPER,
                tenantId.toString(), conversationId.toString(), clientRequestId);
        return messages.isEmpty() ? java.util.Optional.empty() : java.util.Optional.of(messages.get(0));
    }

    @Override
    public int deleteById(UUID tenantId, UUID conversationId, UUID id) {
        return jdbcTemplate.update(
                "DELETE FROM message WHERE tenant_id = ? AND conversation_id = ? AND id = ?",
                tenantId.toString(),
                conversationId.toString(),
                id.toString());
    }

    @Override
    public int deleteCreatedBefore(Instant cutoff, int limit) {
        return jdbcTemplate.update("""
                        DELETE FROM message
                        WHERE created_at < ?
                        ORDER BY created_at, id
                        LIMIT ?
                        """,
                Timestamp.from(cutoff),
                limit);
    }

    @Override
    public Instant oldestCreatedBefore(Instant cutoff) {
        Timestamp oldest = jdbcTemplate.queryForObject("""
                        SELECT MIN(created_at) FROM message WHERE created_at < ?
                        """,
                Timestamp.class,
                Timestamp.from(cutoff));
        return oldest == null ? null : oldest.toInstant();
    }

    @Override
    public long countCreatedBefore(Instant cutoff) {
        Long count = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM message WHERE created_at < ?", Long.class, Timestamp.from(cutoff));
        return count == null ? 0L : count;
    }
}
