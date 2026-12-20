package com.docqa.user.repository;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.common.trace.TraceIdContext;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

@Repository
public class JdbcAuditEventRepository implements AuditEventRepository {

    public static final String AGENT_NAME = "user_service";
    public static final String SOURCE = "JAVA";
    public static final String SEVERITY = "INFO";

    static final String INSERT_SQL = """
            INSERT INTO audit_event (
                tenant_id, id, trace_id, user_id, event_type, agent_name,
                source, severity, payload_redacted, occurred_at, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """;

    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper;

    public JdbcAuditEventRepository(JdbcTemplate jdbcTemplate, ObjectMapper objectMapper) {
        this.jdbcTemplate = jdbcTemplate;
        this.objectMapper = objectMapper;
    }

    @Override
    public void insert(
            UUID tenantId, UUID userId, String eventType, Map<String, Object> payload, Instant occurredAt) {
        Instant timestamp = occurredAt == null ? Instant.now() : occurredAt;
        Timestamp sqlTimestamp = Timestamp.from(timestamp);
        jdbcTemplate.update(
                INSERT_SQL,
                tenantId.toString(),
                UUID.randomUUID().toString(),
                TraceIdContext.currentOrCreate(),
                userId.toString(),
                eventType,
                AGENT_NAME,
                SOURCE,
                SEVERITY,
                serialize(payload),
                sqlTimestamp,
                sqlTimestamp);
    }

    private String serialize(Map<String, Object> payload) {
        try {
            return objectMapper.writeValueAsString(payload == null ? Map.of() : payload);
        } catch (JsonProcessingException ex) {
            throw new IllegalStateException("Unable to serialize user audit payload", ex);
        }
    }
}