package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.UUID;

public record StoredMessage(UUID id, String role, String content, Instant createdAt, String metadataJson) {

    /** 历史调用点只读消息正文；缺少 metadata 时由幂等恢复走保守降级。 */
    public StoredMessage(UUID id, String role, String content, Instant createdAt) {
        this(id, role, content, createdAt, null);
    }
}
