package com.docqa.user.repository;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;

import com.docqa.common.trace.TraceIdContext;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.jdbc.core.JdbcTemplate;

class JdbcAuditEventRepositoryTest {

    private static final UUID TENANT_ID = UUID.fromString("00000000-0000-0000-0000-0000000000d4");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final String TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";

    private final JdbcTemplate jdbcTemplate = mock(JdbcTemplate.class);
    private final JdbcAuditEventRepository repository =
            new JdbcAuditEventRepository(jdbcTemplate, new ObjectMapper());

    @AfterEach
    void tearDown() {
        TraceIdContext.clear();
    }

    @Test
    void insertAppendsAuditEventWithTraceAndJsonPayload() {
        TraceIdContext.set(TRACE_ID);

        repository.insert(TENANT_ID, USER_ID, "INVITE_CODE_USED",
                Map.of("inviteCodeId", "00000000-0000-0000-0000-0000000000f1", "role", "USER"), NOW);

        ArgumentCaptor<String> sql = ArgumentCaptor.forClass(String.class);
        ArgumentCaptor<Object[]> args = ArgumentCaptor.forClass(Object[].class);
        verify(jdbcTemplate).update(sql.capture(), args.capture());
        assertThat(sql.getValue()).contains("INSERT INTO audit_event").contains("tenant_id");
        Object[] values = args.getValue();
        assertThat(values[0]).isEqualTo(TENANT_ID.toString());
        assertThat(values[1]).isNotNull();
        assertThat(values[2]).isEqualTo(TRACE_ID);
        assertThat(values[3]).isEqualTo(USER_ID.toString());
        assertThat(values[4]).isEqualTo("INVITE_CODE_USED");
        assertThat(values[5]).isEqualTo(JdbcAuditEventRepository.AGENT_NAME);
        assertThat(values[6]).isEqualTo("JAVA");
        assertThat(values[7]).isEqualTo("INFO");
        assertThat(String.valueOf(values[8])).contains("inviteCodeId").contains("USER");
        assertThat(values[9]).isEqualTo(Timestamp.from(NOW));
        assertThat(values[10]).isEqualTo(Timestamp.from(NOW));
    }
}