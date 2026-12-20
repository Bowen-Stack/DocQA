package com.docqa.agentgateway.messaging;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.agentgateway.config.AuditProperties;
import com.docqa.agentgateway.dto.AuditEvent;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.apache.rocketmq.common.message.Message;
import org.junit.jupiter.api.Test;

class RocketMqAuditEventPublisherTest {

    private static final String TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";

    @Test
    void stampsW3cTraceparentAlongsideTheLegacyTraceIdProperty() throws Exception {
        AuditProperties properties = new AuditProperties();
        properties.setProducerGroup("test-audit-producer");
        RocketMqAuditEventPublisher publisher =
                new RocketMqAuditEventPublisher(properties, new ObjectMapper().findAndRegisterModules());
        AuditEvent event = new AuditEvent(
                UUID.randomUUID(),
                "AGENT_ASK_COMPLETED",
                "agent-gateway",
                "agent",
                "INFO",
                Instant.parse("2026-01-01T00:00:00Z"),
                TRACE_ID,
                UUID.randomUUID(),
                UUID.randomUUID(),
                Map.of(),
                UUID.randomUUID());

        Message message = publisher.toMessage(event);

        assertThat(message.getUserProperty("traceId")).isEqualTo(TRACE_ID);
        assertThat(message.getUserProperty("traceparent")).matches("^00-" + TRACE_ID + "-[0-9a-f]{16}-01$");
    }
}