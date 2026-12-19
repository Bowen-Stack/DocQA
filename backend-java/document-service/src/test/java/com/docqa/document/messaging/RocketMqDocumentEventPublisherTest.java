package com.docqa.document.messaging;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.document.config.RocketMqProperties;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.apache.rocketmq.common.message.Message;
import org.junit.jupiter.api.Test;

class RocketMqDocumentEventPublisherTest {

    private static final String TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";

    @Test
    void stampsW3cTraceparentAlongsideTheLegacyTraceIdProperty() throws Exception {
        RocketMqProperties properties = new RocketMqProperties();
        properties.setNamesrv("127.0.0.1:9876");
        properties.setProducerGroup("test-document-producer");
        RocketMqDocumentEventPublisher publisher =
                new RocketMqDocumentEventPublisher(properties, new ObjectMapper().findAndRegisterModules());
        UUID documentId = UUID.randomUUID();
        UUID userId = UUID.randomUUID();
        UUID tenantId = UUID.randomUUID();
        ParseRequestedEvent event = new ParseRequestedEvent(
                UUID.randomUUID(),
                TRACE_ID,
                documentId,
                userId,
                tenantId,
                "v1",
                "documents/source",
                "notes.pdf",
                "application/pdf",
                1024L,
                "d41d8cd98f00b204e9800998ecf8427e",
                0,
                Instant.parse("2026-01-01T00:00:00Z"));

        Message message = publisher.toMessage("parse-requested", event, documentId, TRACE_ID, 0);

        assertThat(message.getUserProperty("traceId")).isEqualTo(TRACE_ID);
        assertThat(message.getUserProperty("traceparent")).matches("^00-" + TRACE_ID + "-[0-9a-f]{16}-01$");
        assertThat(message.getTopic()).isEqualTo("parse-requested");
        assertThat(List.of(message.getKeys())).containsExactly(documentId.toString());
    }
}