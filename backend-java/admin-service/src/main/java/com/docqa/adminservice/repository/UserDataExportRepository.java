package com.docqa.adminservice.repository;

import com.docqa.adminservice.dto.UserDataExportData;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

/** 管理面用户数据导出的只读查询；全部带 tenant_id 谓词。 */
public interface UserDataExportRepository {

    Optional<UserProfile> findUser(UUID tenantId, UUID userId);

    List<String> findRoles(UUID tenantId, UUID userId);

    Optional<UserDataExportData.QuotaSnapshot> findQuota(UUID tenantId, UUID userId);

    List<UserDataExportData.DocumentSnapshot> findDocuments(UUID tenantId, UUID userId);

    List<UserDataExportData.ConversationSnapshot> findConversations(UUID tenantId, UUID userId);

    record UserProfile(
            UUID userId,
            String username,
            String status,
            Instant createdAt,
            Instant lastLoginAt) {
    }
}
