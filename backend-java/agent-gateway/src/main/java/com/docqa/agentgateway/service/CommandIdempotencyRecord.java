package com.docqa.agentgateway.service;

import java.time.Instant;

/** 非问答写操作（删除会话/消息等）的幂等记录。 */
public record CommandIdempotencyRecord(
        IdempotencyStatus status,
        String fingerprint,
        String errorCode,
        Instant updatedAt) {
}
