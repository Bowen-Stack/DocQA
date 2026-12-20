package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.MessageRepository;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class ConversationMessageServiceTest {

    private static final UUID TENANT_ID = TenantContext.DEFAULT_TENANT_ID;
    private static final UUID USER_ID = UUID.randomUUID();
    private static final UUID CONVERSATION_ID = UUID.randomUUID();
    private static final UUID MESSAGE_ID = UUID.randomUUID();
    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");
    private static final String KEY = "delete-msg-key-01";

    @Mock
    private ConversationRepository conversationRepository;
    @Mock
    private MessageRepository messageRepository;
    @Mock
    private CommandIdempotencyStore store;
    @Mock
    private QaCacheService qaCacheService;

    private ConversationMessageService service;

    @BeforeEach
    void setUp() {
        TenantContext.set(TENANT_ID);
        service = new ConversationMessageService(
                conversationRepository, messageRepository, store, qaCacheService,
                Clock.fixed(NOW, ZoneOffset.UTC));
    }

    @AfterEach
    void tearDown() {
        TenantContext.clear();
    }

    @Test
    void deletesOwnedMessageEvictsCacheAndCompletesIdempotency() {
        when(store.find(USER_ID, "MESSAGE_DELETE", KEY)).thenReturn(Optional.empty());
        when(store.tryStart(eq(USER_ID), eq("MESSAGE_DELETE"), eq(KEY), any(), eq(NOW))).thenReturn(true);
        when(conversationRepository.existsByIdAndUser(TENANT_ID, CONVERSATION_ID, USER_ID)).thenReturn(true);
        when(messageRepository.deleteById(TENANT_ID, CONVERSATION_ID, MESSAGE_ID)).thenReturn(1);

        service.delete(USER_ID, CONVERSATION_ID, MESSAGE_ID, KEY);

        verify(messageRepository).deleteById(TENANT_ID, CONVERSATION_ID, MESSAGE_ID);
        verify(qaCacheService).evictUser(TENANT_ID, USER_ID);
        verify(store).complete(eq(USER_ID), eq("MESSAGE_DELETE"), eq(KEY), any(), eq(NOW));
    }

    @Test
    void missingConversationOrMessageReturnsNotFoundInBothCases() {
        when(store.find(USER_ID, "MESSAGE_DELETE", KEY)).thenReturn(Optional.empty());
        when(store.tryStart(eq(USER_ID), eq("MESSAGE_DELETE"), eq(KEY), any(), eq(NOW))).thenReturn(true);
        when(conversationRepository.existsByIdAndUser(TENANT_ID, CONVERSATION_ID, USER_ID)).thenReturn(true);
        when(messageRepository.deleteById(TENANT_ID, CONVERSATION_ID, MESSAGE_ID)).thenReturn(0);

        assertThatThrownBy(() -> service.delete(USER_ID, CONVERSATION_ID, MESSAGE_ID, KEY))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.AGT_NOT_FOUND_001));
        verify(qaCacheService, never()).evictUser(any(), any());
    }

    @Test
    void completedReplayWithSameKeyDoesNotDeleteAgain() {
        String fingerprint = Hashing.sha256("message-delete\n" + CONVERSATION_ID + "\n" + MESSAGE_ID);
        when(store.find(USER_ID, "MESSAGE_DELETE", KEY)).thenReturn(Optional.of(
                new CommandIdempotencyRecord(IdempotencyStatus.COMPLETED, fingerprint, null, NOW)));

        service.delete(USER_ID, CONVERSATION_ID, MESSAGE_ID, KEY);

        verify(messageRepository, never()).deleteById(any(), any(), any());
    }
}
