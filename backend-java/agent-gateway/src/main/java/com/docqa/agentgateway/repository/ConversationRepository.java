package com.docqa.agentgateway.repository;

import com.docqa.agentgateway.dto.ConversationListRow;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

public interface ConversationRepository {

    boolean existsById(UUID tenantId, UUID id);

    boolean existsByIdAndUser(UUID tenantId, UUID id, UUID userId);

    boolean createOwned(UUID tenantId, UUID id, UUID userId, String title, List<UUID> documentScopeIds, Instant now);

    void touch(UUID tenantId, UUID id, Instant now);

    List<ConversationListRow> findUserPage(UUID tenantId, UUID userId, Instant beforeLastMessageAt, UUID beforeId,
            boolean beforeNullGroup, int limit);

    /** 用户删除自己的会话：软删后列表与历史立即不可见，保留期结束后物理删除。 */
    int softDelete(UUID tenantId, UUID id, UUID userId, Instant now);

    /** 删除会话与全部消息（同一事务）：软删会话并立即删除消息行。 */
    int softDeleteWithMessages(UUID tenantId, UUID id, UUID userId, Instant now);

    /** 物理删除该用户的所有会话（含已软删），消息由外键级联删除；用于账号注销。 */
    int deleteAllByUser(UUID tenantId, UUID userId);

    /** 保留期清理：跨租户按 deleted_at 删除已软删会话，返回删除行数（单批上限 limit）。 */
    int deleteSoftDeletedBefore(Instant cutoff, int limit);

    /** 保留期清理扫描用：最早的待清理软删时间；无记录返回 null。 */
    Instant oldestSoftDeletedBefore(Instant cutoff);

    long countSoftDeletedBefore(Instant cutoff);
}
