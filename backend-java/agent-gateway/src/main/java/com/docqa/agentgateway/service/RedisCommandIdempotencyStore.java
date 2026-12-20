package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.AgentProperties;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.Optional;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

/** Redis 实现的通用写操作幂等记录，key 形如 {@code idem:{userId}:{operation}:{key}}。 */
@Component
public class RedisCommandIdempotencyStore implements CommandIdempotencyStore {

    private static final Logger LOGGER = LoggerFactory.getLogger(RedisCommandIdempotencyStore.class);

    private final StringRedisTemplate redisTemplate;
    private final ObjectMapper objectMapper;
    private final AgentProperties properties;

    public RedisCommandIdempotencyStore(
            StringRedisTemplate redisTemplate, ObjectMapper objectMapper, AgentProperties properties) {
        this.redisTemplate = redisTemplate;
        this.objectMapper = objectMapper;
        this.properties = properties;
    }

    @Override
    public Optional<CommandIdempotencyRecord> find(UUID userId, String operation, String key) {
        String value = redisTemplate.opsForValue().get(redisKey(userId, operation, key));
        if (value == null) {
            return Optional.empty();
        }
        try {
            return Optional.of(objectMapper.readValue(value, CommandIdempotencyRecord.class));
        } catch (JsonProcessingException ex) {
            LOGGER.warn("Discarding malformed command idempotency record");
            clear(userId, operation, key);
            return Optional.empty();
        }
    }

    @Override
    public boolean tryStart(UUID userId, String operation, String key, String fingerprint, Instant now) {
        CommandIdempotencyRecord record = new CommandIdempotencyRecord(
                IdempotencyStatus.IN_PROGRESS, fingerprint, null, now);
        Boolean created = redisTemplate.opsForValue().setIfAbsent(
                redisKey(userId, operation, key),
                serialize(record),
                properties.getIdempotencyInProgressTtl());
        return Boolean.TRUE.equals(created);
    }

    @Override
    public void complete(UUID userId, String operation, String key, String fingerprint, Instant now) {
        CommandIdempotencyRecord record = new CommandIdempotencyRecord(
                IdempotencyStatus.COMPLETED, fingerprint, null, now);
        redisTemplate.opsForValue().set(
                redisKey(userId, operation, key),
                serialize(record),
                properties.getIdempotencyResultTtl());
    }

    @Override
    public void fail(
            UUID userId, String operation, String key, String fingerprint, String errorCode, Instant now) {
        CommandIdempotencyRecord record = new CommandIdempotencyRecord(
                IdempotencyStatus.FAILED, fingerprint, errorCode, now);
        redisTemplate.opsForValue().set(
                redisKey(userId, operation, key),
                serialize(record),
                properties.getIdempotencyResultTtl());
    }

    @Override
    public void clear(UUID userId, String operation, String key) {
        redisTemplate.delete(redisKey(userId, operation, key));
    }

    private String redisKey(UUID userId, String operation, String key) {
        return "idem:" + userId + ":" + operation + ":" + key;
    }

    private String serialize(CommandIdempotencyRecord record) {
        try {
            return objectMapper.writeValueAsString(record);
        } catch (JsonProcessingException ex) {
            throw new IllegalStateException("Unable to serialize command idempotency record", ex);
        }
    }
}
