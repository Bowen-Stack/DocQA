package com.docqa.agentgateway.service;

import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.MessageRepository;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import java.time.Clock;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Service;

/** 删除会话内单条问答消息（用户问题或助手回答），要求 Idempotency-Key。 */
@Service
public class ConversationMessageService {

    private final ConversationRepository conversationRepository;
    private final MessageRepository messageRepository;
    private final CommandIdempotencyStore commandIdempotencyStore;
    private final QaCacheService qaCacheService;
    private final Clock clock;

    public ConversationMessageService(
            ConversationRepository conversationRepository,
            MessageRepository messageRepository,
            CommandIdempotencyStore commandIdempotencyStore,
            QaCacheService qaCacheService,
            Clock clock) {
        this.conversationRepository = conversationRepository;
        this.messageRepository = messageRepository;
        this.commandIdempotencyStore = commandIdempotencyStore;
        this.qaCacheService = qaCacheService;
        this.clock = clock;
    }

    public void delete(UUID userId, UUID conversationId, UUID messageId, String idempotencyKey) {
        UUID tenantId = TenantContext.require();
        String key = IdempotencyKeys.validate(idempotencyKey);
        String operation = "MESSAGE_DELETE";
        String fingerprint = Hashing.sha256("message-delete\n" + conversationId + "\n" + messageId);
        Optional<CommandIdempotencyRecord> existing = commandIdempotencyStore.find(userId, operation, key);
        if (existing.isPresent()) {
            if (existing.get().status() == IdempotencyStatus.COMPLETED
                    && fingerprint.equals(existing.get().fingerprint())) {
                return;
            }
            if (existing.get().status() == IdempotencyStatus.FAILED
                    && fingerprint.equals(existing.get().fingerprint())) {
                commandIdempotencyStore.clear(userId, operation, key);
            } else {
                throw new BusinessException(ErrorCode.AGT_CONFLICT_001,
                        "The same Idempotency-Key was used with a different request");
            }
        }
        if (!commandIdempotencyStore.tryStart(userId, operation, key, fingerprint, clock.instant())) {
            throw new BusinessException(ErrorCode.AGT_CONFLICT_001,
                    "The same Idempotency-Key is still in progress");
        }
        try {
            if (!conversationRepository.existsByIdAndUser(tenantId, conversationId, userId)) {
                throw new BusinessException(ErrorCode.AGT_NOT_FOUND_001);
            }
            if (messageRepository.deleteById(tenantId, conversationId, messageId) == 0) {
                throw new BusinessException(ErrorCode.AGT_NOT_FOUND_001);
            }
            qaCacheService.evictUser(tenantId, userId);
            commandIdempotencyStore.complete(userId, operation, key, fingerprint, clock.instant());
        } catch (BusinessException ex) {
            commandIdempotencyStore.fail(
                    userId, operation, key, fingerprint, ex.getErrorCode().code(), clock.instant());
            throw ex;
        } catch (RuntimeException ex) {
            commandIdempotencyStore.fail(userId, operation, key, fingerprint,
                    ErrorCode.AGT_INTERNAL_001.code(), clock.instant());
            throw ex;
        }
    }
}
