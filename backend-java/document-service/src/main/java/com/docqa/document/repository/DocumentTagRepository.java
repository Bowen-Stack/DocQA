package com.docqa.document.repository;

import com.docqa.document.domain.TagName;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;

public interface DocumentTagRepository {

    Map<String, UUID> resolveOrCreate(UUID tenantId, UUID userId, List<TagName> tags, Instant now);

    void replaceLinks(UUID tenantId, UUID documentId, List<UUID> tagIds, Instant now);

    List<String> findNames(UUID tenantId, UUID documentId);

    Map<UUID, List<String>> findNamesByDocuments(UUID tenantId, List<UUID> documentIds);

    /** 账号注销：删除该用户名下文档的全部标签关联与标签词表行。 */
    void deleteAllByUser(UUID tenantId, UUID userId);

    /** 保留期清理：删除超过截止时间且已无任何文档关联的悬挂标签。 */
    int deleteOrphanTagsBefore(Instant cutoff, int limit);

    long countOrphanTagsBefore(Instant cutoff);

    Instant oldestOrphanTagBefore(Instant cutoff);
}
