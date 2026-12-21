package com.docqa.adminservice.repository;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

/**
 * 管理动作审计写入（DQ4-03）。admin-service 与 agent-gateway 共用 {@code docqa} 主库，
 * 直接 INSERT {@code audit_event}（只追加，与审计消费链路并行）。
 */
@Component
public class AdminAuditWriter {

    private static final String AGENT_NAME = "admin_service";
    private static final String SOURCE = "JAVA";

    private static final String INSERT_SQL = """
            INSERT INTO audit_event (
                tenant_id, id, trace_id, user_id, event_type, agent_name,
                source, severity, payload_redacted, occurred_at, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """;

    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper;

    public AdminAuditWriter(JdbcTemplate jdbcTemplate, ObjectMapper objectMapper) {
        this.jdbcTemplate = jdbcTemplate;
        this.objectMapper = objectMapper;
    }

    public void record(UUID tenantId, UUID actorId, String traceId, String eventType,
                       String severity, Map<String, Object> payload, Instant occurredAt) {
        String body;
        try {
            body = objectMapper.writeValueAsString(payload);
        } catch (JsonProcessingException ex) {
            throw new IllegalStateException("Unable to serialize admin audit payload", ex);
        }
        jdbcTemplate.update(
                INSERT_SQL,
                tenantId.toString(),
                UUID.randomUUID().toString(),
                traceId,
                actorId.toString(),
                eventType,
                AGENT_NAME,
                SOURCE,
                severity,
                body,
                Timestamp.from(occurredAt),
                Timestamp.from(Instant.now()));
    }
}
