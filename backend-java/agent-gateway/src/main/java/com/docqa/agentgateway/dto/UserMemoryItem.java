package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.UUID;

/** 用户自己的一条长期记忆；文本已由数据面掩码。 */
public record UserMemoryItem(UUID key, String text, Instant createdAt) {
}
