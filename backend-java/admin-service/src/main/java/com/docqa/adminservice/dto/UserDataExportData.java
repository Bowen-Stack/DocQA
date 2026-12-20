package com.docqa.adminservice.dto;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/**
 * 管理员导出某个用户数据的结果（用于用户数据导出请求）。
 * 不包含口令哈希、刷新令牌摘要等凭据材料；消息正文与文档元数据按原始存储内容导出。
 */
public record UserDataExportData(
        Instant exportedAt,
        UUID tenantId,
        UUID userId,
        String username,
        String status,
        List<String> roles,
        Instant createdAt,
        Instant lastLoginAt,
        QuotaSnapshot quota,
        UsageTotals usage,
        List<DocumentSnapshot> documents,
        List<ConversationSnapshot> conversations,
        List<MemorySnapshot> memories,
        List<String> warnings) {

    public UserDataExportData {
        roles = roles == null ? List.of() : List.copyOf(roles);
        documents = documents == null ? List.of() : List.copyOf(documents);
        conversations = conversations == null ? List.of() : List.copyOf(conversations);
        memories = memories == null ? List.of() : List.copyOf(memories);
        warnings = warnings == null ? List.of() : List.copyOf(warnings);
    }

    public record QuotaSnapshot(Long dailyQuestionLimit, Long dailyTokenLimit, Instant updatedAt) {
    }

    public record DocumentSnapshot(
            UUID documentId,
            String fileName,
            String title,
            String contentType,
            long sizeBytes,
            String status,
            List<String> tags,
            Instant createdAt,
            Instant deletedAt) {

        public DocumentSnapshot {
            tags = tags == null ? List.of() : List.copyOf(tags);
        }
    }

    public record MessageSnapshot(
            UUID messageId,
            String role,
            String content,
            int tokenCount,
            Instant createdAt) {
    }

    public record ConversationSnapshot(
            UUID conversationId,
            String title,
            Instant createdAt,
            Instant lastMessageAt,
            Instant deletedAt,
            List<MessageSnapshot> messages) {

        public ConversationSnapshot {
            messages = messages == null ? List.of() : List.copyOf(messages);
        }
    }

    public record MemorySnapshot(UUID key, String text, Instant createdAt) {
    }
}
