package com.docqa.agentgateway.service;

import java.time.Instant;
import java.util.Optional;
import java.util.UUID;

public interface CommandIdempotencyStore {

    Optional<CommandIdempotencyRecord> find(UUID userId, String operation, String key);

    boolean tryStart(UUID userId, String operation, String key, String fingerprint, Instant now);

    void complete(UUID userId, String operation, String key, String fingerprint, Instant now);

    void fail(UUID userId, String operation, String key, String fingerprint, String errorCode, Instant now);

    void clear(UUID userId, String operation, String key);
}
