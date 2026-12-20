package com.docqa.document.messaging;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.common.metrics.BusinessMetrics;
import com.docqa.common.trace.TraceIdContext;
import com.docqa.document.config.DocumentProperties;
import com.docqa.document.config.RocketMqProperties;
import com.docqa.document.repository.ChunkRepository;
import com.docqa.document.repository.DocumentRepository;
import com.docqa.document.repository.VectorCleanupTaskRepository;
import com.docqa.document.service.QuotaUsageRecorder;
import com.docqa.document.transaction.TransactionRunner;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Supplier;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.common.message.MessageExt;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;

/**
 * DQ-R3-03 回归：处理失败后消费者释放的键必须与处理器占位的键完全一致，
 * 同一条消息重投时必须再次进入处理；占位使用短 TTL，成功后写长期 done 标记。
 */
class ParseResultConsumerTest {

    private static final UUID TENANT_ID = UUID.fromString("0192f3a4-a1b2-7c33-9d01-1234567890ab");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");
    private static final String MESSAGE_ID = "message-retry-1";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private final Map<String, String> redis = new ConcurrentHashMap<>();
    private DocumentRepository documentRepository;
    private ParseResultConsumer consumer;
    private StringRedisTemplate redisTemplate;

    @BeforeEach
    @SuppressWarnings("unchecked")
    void setUp() {
        redisTemplate = mock(StringRedisTemplate.class);
        ValueOperations<String, String> ops = valueOperations();
        when(redisTemplate.delete(any(String.class))).thenAnswer(invocation ->
                redis.remove(invocation.getArgument(0, String.class)) != null);
        when(redisTemplate.opsForValue()).thenReturn(ops);

        DocumentProperties documentProperties = new DocumentProperties();
        documentProperties.setMqIdempotencyTtl(Duration.ofDays(7));
        documentProperties.setMqProcessingTtl(Duration.ofMinutes(3));

        documentRepository = mock(DocumentRepository.class);
        ChunkRepository chunkRepository = mock(ChunkRepository.class);
        ParseResultHandler handler = new ParseResultHandler(
                documentRepository,
                chunkRepository,
                new NoopDocumentEventPublisher(),
                new TransactionRunner() {
                    @Override
                    public <T> T execute(Supplier<T> action) {
                        return action.get();
                    }
                },
                new MqIdempotencyMarker(redisTemplate, documentProperties),
                new ObjectMapper().findAndRegisterModules(),
                Clock.fixed(NOW, ZoneOffset.UTC),
                new BusinessMetrics(new SimpleMeterRegistry()),
                mock(VectorCleanupTaskRepository.class),
                mock(QuotaUsageRecorder.class));

        RocketMqProperties properties = new RocketMqProperties();
        properties.setNamesrv("127.0.0.1:9876");
        properties.setProducerGroup("test-producer");
        properties.setConsumerGroup("test-consumer");
        properties.setParseRequestedTopic("parse-requested");
        properties.setParseCompletedTopic("parse-completed");
        properties.setParseFailedTopic("parse-failed");
        properties.setVectorChangeRequestedTopic("vector-change-requested");
        properties.setVectorChangeCompletedTopic("vector-change-completed");
        properties.setMaxReconsumeTimes(16);

        consumer = new ParseResultConsumer(properties, handler, new BusinessMetrics(new SimpleMeterRegistry()),
                new MqIdempotencyMarker(redisTemplate, documentProperties));
    }

    @Test
    void failedProcessingReleasesTheSameKeyAndRedeliveryIsProcessedAgain() {
        when(documentRepository.findTenantDocumentById(DOCUMENT_ID))
                .thenThrow(new IllegalStateException("transient database failure"))
                .thenReturn(Optional.empty());

        MessageExt message = message();

        ConsumeConcurrentlyStatus first = consumer.consumeMessage(List.of(message), null);
        assertThat(first).isEqualTo(ConsumeConcurrentlyStatus.RECONSUME_LATER);
        // 失败后占位必须被释放，不能留下会跳过重投的键
        assertThat(redis).doesNotContainKey("mq:idem:parse-completed:" + MESSAGE_ID);

        ConsumeConcurrentlyStatus second = consumer.consumeMessage(List.of(message), null);
        assertThat(second).isEqualTo(ConsumeConcurrentlyStatus.CONSUME_SUCCESS);
        verify(documentRepository, times(2)).findTenantDocumentById(DOCUMENT_ID);
        // 成功处理后才写长期 done 标记
        assertThat(redis.get("mq:idem:parse-completed:" + MESSAGE_ID)).isEqualTo(MqIdempotencyMarker.DONE);
    }

    @Test
    void completedMessageIsSkippedAfterDoneMarkerIsWritten() {
        when(documentRepository.findTenantDocumentById(DOCUMENT_ID)).thenReturn(Optional.empty());
        MessageExt message = message();

        assertThat(consumer.consumeMessage(List.of(message), null))
                .isEqualTo(ConsumeConcurrentlyStatus.CONSUME_SUCCESS);
        assertThat(consumer.consumeMessage(List.of(message), null))
                .isEqualTo(ConsumeConcurrentlyStatus.CONSUME_SUCCESS);

        verify(documentRepository, times(1)).findTenantDocumentById(DOCUMENT_ID);
    }

    @Test
    void failureForConfiguredCustomTopicReleasesTheTopicKeyUsedByTheHandler() {
        // 处理器与消费者必须都使用消息的实际主题名，不能一边写常量一边用配置值。
        RocketMqProperties properties = new RocketMqProperties();
        properties.setNamesrv("127.0.0.1:9876");
        properties.setProducerGroup("test-producer");
        properties.setConsumerGroup("test-consumer");
        properties.setParseRequestedTopic("parse-requested");
        properties.setParseCompletedTopic("custom-parse-completed");
        properties.setParseFailedTopic("parse-failed");
        properties.setVectorChangeRequestedTopic("vector-change-requested");
        properties.setVectorChangeCompletedTopic("vector-change-completed");
        DocumentProperties documentProperties = new DocumentProperties();
        ParseResultHandler failingHandler = mock(ParseResultHandler.class);
        org.mockito.Mockito.doThrow(new IllegalStateException("boom"))
                .when(failingHandler).handleCompleted(any(String.class), any(String.class), any(byte[].class));
        ParseResultConsumer customConsumer = new ParseResultConsumer(
                properties, failingHandler, new BusinessMetrics(new SimpleMeterRegistry()),
                new MqIdempotencyMarker(redisTemplate, documentProperties));

        MessageExt message = message("custom-parse-completed", "m-custom", "{}".getBytes(StandardCharsets.UTF_8));
        customConsumer.consumeMessage(List.of(message), null);

        verify(failingHandler).handleCompleted("custom-parse-completed", "m-custom",
                "{}".getBytes(StandardCharsets.UTF_8));
        assertThat(redis).doesNotContainKey("mq:idem:custom-parse-completed:m-custom");
    }

    @Test
    void restoresTraceContextFromTheMessageTraceparent() {
        String traceId = "0af7651916cd43dd8448eb211c80319c";
        AtomicReference<String> observed = new AtomicReference<>();
        when(documentRepository.findTenantDocumentById(DOCUMENT_ID)).thenAnswer(invocation -> {
            observed.set(TraceIdContext.current());
            return Optional.empty();
        });
        byte[] body = """
                {"eventId":"00000000-0000-0000-0000-000000000001","traceId":"not-valid",
                 "documentId":"00000000-0000-0000-0000-000000000002","indexVersion":"v1","status":"INDEXED",
                 "chunks":null,"vectorRows":null,"occurredAt":"2026-01-01T00:00:00Z"}
                """.getBytes(StandardCharsets.UTF_8);
        MessageExt message = message("parse-completed", "m-trace", body);
        when(message.getUserProperty("traceparent"))
                .thenReturn("00-" + traceId + "-b7ad6b7169203331-01");

        assertThat(consumer.consumeMessage(List.of(message), null))
                .isEqualTo(ConsumeConcurrentlyStatus.CONSUME_SUCCESS);
        assertThat(observed.get()).isEqualTo(traceId);
        assertThat(TraceIdContext.current()).isNull();
    }

    private ValueOperations<String, String> valueOperations() {
        ValueOperations<String, String> ops = mock(ValueOperations.class);
        when(ops.setIfAbsent(any(String.class), any(String.class), any(Duration.class))).thenAnswer(invocation ->
                redis.putIfAbsent(invocation.getArgument(0), invocation.getArgument(1)) == null);
        org.mockito.Mockito.doAnswer(invocation -> {
            redis.put(invocation.getArgument(0), invocation.getArgument(1));
            return null;
        }).when(ops).set(any(String.class), any(String.class), any(Duration.class));
        return ops;
    }

    private MessageExt message() {
        return message("parse-completed", MESSAGE_ID, """
                {"eventId":"00000000-0000-0000-0000-000000000001","traceId":"4bf92f3577b34da6a3ce929d0e0e4736",
                 "documentId":"00000000-0000-0000-0000-000000000002","indexVersion":"v1","status":"INDEXED",
                 "chunks":null,"vectorRows":null,"occurredAt":"2026-01-01T00:00:00Z"}
                """.getBytes(StandardCharsets.UTF_8));
    }

    private static MessageExt message(String topic, String messageId, byte[] body) {
        MessageExt message = mock(MessageExt.class);
        when(message.getTopic()).thenReturn(topic);
        when(message.getMsgId()).thenReturn(messageId);
        when(message.getBody()).thenReturn(body);
        when(message.getReconsumeTimes()).thenReturn(0);
        return message;
    }
}