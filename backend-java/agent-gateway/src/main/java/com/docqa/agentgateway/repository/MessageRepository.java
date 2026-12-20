package com.docqa.agentgateway.repository;

import com.docqa.agentgateway.dto.MessageHistoryRow;
import com.docqa.agentgateway.dto.StoredMessage;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

public interface MessageRepository {

    void insert(
            UUID tenantId,
            UUID id,
            UUID conversationId,
            String role,
            String content,
            int tokenCount,
            String clientRequestId,
            String traceId,
            String metadataJson,
            Instant createdAt);

    List<StoredMessage> findRecent(UUID tenantId, UUID conversationId, int limit);

    List<MessageHistoryRow> findPage(UUID tenantId, UUID conversationId, Instant beforeCreatedAt, UUID beforeId,
            int limit);

    /** 按幂等键查询 assistant message——Redis 记录丢失时从 DB 兜底恢复。
     * 实现逻辑：先按 client_request_id 找 user message，再找同 conversation 中其后的最新 ASSISTANT。 */
    java.util.Optional<StoredMessage> findAssistantByClientRequestId(
            UUID tenantId, UUID conversationId, String clientRequestId);

    /** 按幂等键查询已落库的 USER 消息：失败重试时复用该行，避免唯一键冲突。 */
    java.util.Optional<StoredMessage> findUserByClientRequestId(
            UUID tenantId, UUID conversationId, String clientRequestId);

    /** 删除会话内单条消息；不存在或不属于该会话返回 0。 */
    int deleteById(UUID tenantId, UUID conversationId, UUID id);

    /** 保留期清理：跨租户删除在截止时间之前落库的消息（问答原文与回答），单批上限 limit。 */
    int deleteCreatedBefore(Instant cutoff, int limit);

    /** 最早的待清理消息时间；无记录返回 null。 */
    Instant oldestCreatedBefore(Instant cutoff);

    long countCreatedBefore(Instant cutoff);
}
