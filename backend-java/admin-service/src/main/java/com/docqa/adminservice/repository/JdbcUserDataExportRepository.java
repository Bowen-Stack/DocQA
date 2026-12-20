package com.docqa.adminservice.repository;

import com.docqa.adminservice.dto.UserDataExportData;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcUserDataExportRepository implements UserDataExportRepository {

    private final JdbcTemplate jdbcTemplate;

    public JdbcUserDataExportRepository(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @Override
    public Optional<UserProfile> findUser(UUID tenantId, UUID userId) {
        return jdbcTemplate.query("""
                        SELECT id, username, status, created_at, last_login_at
                        FROM app_user WHERE tenant_id = ? AND id = ?
                        """,
                (rs, rowNum) -> new UserProfile(
                        UUID.fromString(rs.getString("id")),
                        rs.getString("username"),
                        rs.getString("status"),
                        toInstant(rs.getTimestamp("created_at")),
                        toInstant(rs.getTimestamp("last_login_at"))),
                tenantId.toString(),
                userId.toString())
                .stream()
                .findFirst();
    }

    @Override
    public List<String> findRoles(UUID tenantId, UUID userId) {
        return jdbcTemplate.query(
                "SELECT role FROM app_user_role WHERE tenant_id = ? AND user_id = ? ORDER BY role",
                (rs, rowNum) -> rs.getString("role"),
                tenantId.toString(),
                userId.toString());
    }

    @Override
    public Optional<UserDataExportData.QuotaSnapshot> findQuota(UUID tenantId, UUID userId) {
        return jdbcTemplate.query("""
                        SELECT daily_question_limit, daily_token_limit, updated_at
                        FROM ai_quota WHERE tenant_id = ? AND user_id = ?
                        """,
                (rs, rowNum) -> new UserDataExportData.QuotaSnapshot(
                        nullableLong(rs, "daily_question_limit"),
                        nullableLong(rs, "daily_token_limit"),
                        toInstant(rs.getTimestamp("updated_at"))),
                tenantId.toString(),
                userId.toString())
                .stream()
                .findFirst();
    }

    @Override
    public List<UserDataExportData.DocumentSnapshot> findDocuments(UUID tenantId, UUID userId) {
        Map<UUID, List<String>> tags = documentTags(tenantId, userId);
        return jdbcTemplate.query("""
                        SELECT id, file_name, title, content_type, size_bytes, status, created_at, deleted_at
                        FROM document WHERE tenant_id = ? AND user_id = ? ORDER BY created_at, id
                        """,
                (rs, rowNum) -> {
                    UUID id = UUID.fromString(rs.getString("id"));
                    return new UserDataExportData.DocumentSnapshot(
                            id,
                            rs.getString("file_name"),
                            rs.getString("title"),
                            rs.getString("content_type"),
                            rs.getLong("size_bytes"),
                            rs.getString("status"),
                            tags.getOrDefault(id, List.of()),
                            toInstant(rs.getTimestamp("created_at")),
                            toInstant(rs.getTimestamp("deleted_at")));
                },
                tenantId.toString(),
                userId.toString());
    }

    @Override
    public List<UserDataExportData.ConversationSnapshot> findConversations(UUID tenantId, UUID userId) {
        Map<UUID, List<UserDataExportData.MessageSnapshot>> messages = messages(tenantId, userId);
        return jdbcTemplate.query("""
                        SELECT id, title, created_at, last_message_at, deleted_at
                        FROM conversation WHERE tenant_id = ? AND user_id = ? ORDER BY created_at, id
                        """,
                (rs, rowNum) -> {
                    UUID id = UUID.fromString(rs.getString("id"));
                    return new UserDataExportData.ConversationSnapshot(
                            id,
                            rs.getString("title"),
                            toInstant(rs.getTimestamp("created_at")),
                            toInstant(rs.getTimestamp("last_message_at")),
                            toInstant(rs.getTimestamp("deleted_at")),
                            messages.getOrDefault(id, List.of()));
                },
                tenantId.toString(),
                userId.toString());
    }

    private Map<UUID, List<String>> documentTags(UUID tenantId, UUID userId) {
        Map<UUID, List<String>> tags = new LinkedHashMap<>();
        jdbcTemplate.query("""
                        SELECT l.document_id, t.name
                        FROM document_tag_link l
                        JOIN document d ON d.id = l.document_id AND d.tenant_id = l.tenant_id
                        JOIN document_tag t ON t.id = l.tag_id AND t.tenant_id = l.tenant_id
                        WHERE l.tenant_id = ? AND d.user_id = ?
                        ORDER BY t.created_at, t.id
                        """,
                rs -> {
                    UUID documentId = UUID.fromString(rs.getString("document_id"));
                    tags.computeIfAbsent(documentId, key -> new ArrayList<>()).add(rs.getString("name"));
                },
                tenantId.toString(),
                userId.toString());
        Map<UUID, List<String>> copy = new LinkedHashMap<>();
        tags.forEach((key, value) -> copy.put(key, List.copyOf(value)));
        return copy;
    }

    private Map<UUID, List<UserDataExportData.MessageSnapshot>> messages(UUID tenantId, UUID userId) {
        Map<UUID, List<UserDataExportData.MessageSnapshot>> messages = new LinkedHashMap<>();
        jdbcTemplate.query("""
                        SELECT m.conversation_id, m.id, m.role, m.content, m.token_count, m.created_at
                        FROM message m
                        JOIN conversation c ON c.id = m.conversation_id AND c.tenant_id = m.tenant_id
                        WHERE m.tenant_id = ? AND c.user_id = ?
                        ORDER BY m.conversation_id, m.created_at, m.id
                        """,
                rs -> {
                    UUID conversationId = UUID.fromString(rs.getString("conversation_id"));
                    messages.computeIfAbsent(conversationId, key -> new ArrayList<>()).add(
                            new UserDataExportData.MessageSnapshot(
                                    UUID.fromString(rs.getString("id")),
                                    rs.getString("role"),
                                    rs.getString("content"),
                                    rs.getInt("token_count"),
                                    toInstant(rs.getTimestamp("created_at"))));
                },
                tenantId.toString(),
                userId.toString());
        Map<UUID, List<UserDataExportData.MessageSnapshot>> copy = new LinkedHashMap<>();
        messages.forEach((key, value) -> copy.put(key, List.copyOf(value)));
        return copy;
    }

    private static Long nullableLong(ResultSet rs, String column) throws SQLException {
        Object value = rs.getObject(column);
        return value == null ? null : ((Number) value).longValue();
    }

    private static Instant toInstant(Timestamp timestamp) {
        return timestamp == null ? null : timestamp.toInstant();
    }
}
