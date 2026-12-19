package com.docqa.user.repository;

import java.time.Instant;
import java.util.Map;
import java.util.UUID;

/**
 * 管理动作与邀请码使用审计的写入端口。沿用现有管理面直接追加 {@code audit_event} 的方式，
 * 不依赖 MQ；调用方负责不把邀请码明文或摘要放进 payload。
 */
public interface AuditEventRepository {

    void insert(UUID tenantId, UUID userId, String eventType, Map<String, Object> payload, Instant occurredAt);
}