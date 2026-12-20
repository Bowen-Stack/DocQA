package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.agentgateway.config.RetentionProperties;
import com.docqa.agentgateway.repository.AgentExecutionRepository;
import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.MessageRepository;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.common.metrics.BusinessMetrics;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class DataRetentionJobTest {

    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");

    @Mock
    private ConversationRepository conversationRepository;
    @Mock
    private MessageRepository messageRepository;
    @Mock
    private AgentExecutionRepository agentExecutionRepository;
    @Mock
    private ToolApprovalRepository toolApprovalRepository;

    private final RetentionProperties properties = new RetentionProperties();
    private final SimpleMeterRegistry registry = new SimpleMeterRegistry();
    private DataRetentionJob job;

    @BeforeEach
    void setUp() {
        properties.setBatchSize(100);
        job = new DataRetentionJob(
                properties, conversationRepository, messageRepository, agentExecutionRepository,
                toolApprovalRepository, new BusinessMetrics(registry), Clock.fixed(NOW, ZoneOffset.UTC));
    }

    @Test
    void purgesExpiredConversationsMessagesExecutionsAndApprovalsInBatches() {
        Instant conversationCutoff = NOW.minus(Duration.ofDays(30));
        Instant messageCutoff = NOW.minus(Duration.ofDays(365));
        Instant executionCutoff = NOW.minus(Duration.ofDays(180));
        when(conversationRepository.countSoftDeletedBefore(conversationCutoff)).thenReturn(12L);
        when(conversationRepository.oldestSoftDeletedBefore(conversationCutoff))
                .thenReturn(conversationCutoff.minusSeconds(60));
        when(conversationRepository.deleteSoftDeletedBefore(conversationCutoff, 100)).thenReturn(12);
        when(messageRepository.countCreatedBefore(messageCutoff)).thenReturn(0L);
        when(agentExecutionRepository.countRecordedBefore(executionCutoff)).thenReturn(3L);
        when(agentExecutionRepository.oldestRecordedBefore(executionCutoff)).thenReturn(executionCutoff);
        when(agentExecutionRepository.deleteRecordedBefore(executionCutoff, 100)).thenReturn(3);
        when(toolApprovalRepository.countTerminalBefore(executionCutoff)).thenReturn(0L);

        job.purgeExpiredData();

        verify(conversationRepository).deleteSoftDeletedBefore(conversationCutoff, 100);
        verify(messageRepository, never()).deleteCreatedBefore(any(), eq(100));
        verify(agentExecutionRepository).deleteRecordedBefore(executionCutoff, 100);
        assertThat(registry.get("docqa_background_job_items_total")
                .tag("job", "conversation_retention").tag("outcome", "OK").counter().count()).isEqualTo(12);
    }

    @Test
    void disabledRetentionSkipsQueries() {
        properties.setMessageRetention(null);
        properties.setAgentExecutionRetention(Duration.ZERO);
        when(conversationRepository.countSoftDeletedBefore(any())).thenReturn(0L);
        when(toolApprovalRepository.countTerminalBefore(any())).thenReturn(0L);

        job.purgeExpiredData();

        verify(messageRepository, never()).countCreatedBefore(any());
        verify(agentExecutionRepository, never()).countRecordedBefore(any());
    }
}
