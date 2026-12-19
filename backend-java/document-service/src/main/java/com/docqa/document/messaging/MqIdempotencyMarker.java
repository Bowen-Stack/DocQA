package com.docqa.document.messaging;

import com.docqa.document.config.DocumentProperties;
import java.time.Duration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;

@Component
public class MqIdempotencyMarker {

    private static final Logger LOGGER = LoggerFactory.getLogger(MqIdempotencyMarker.class);

    static final String PROCESSING = "processing";
    static final String DONE = "done";

    private final StringRedisTemplate redisTemplate;
    private final Duration doneTtl;
    private final Duration processingTtl;

    public MqIdempotencyMarker(StringRedisTemplate redisTemplate, DocumentProperties properties) {
        this.redisTemplate = redisTemplate;
        this.doneTtl = properties.getMqIdempotencyTtl();
        this.processingTtl = properties.getMqProcessingTtl();
    }

    /**
     * 原子占位：SET NX EX，占位值 {@code processing} 只保留较短时间（默认 3 分钟）。
     * 返回 true 表示已被其它线程占用或已经处理完成（应跳过）；false 表示本次成功占位。
     *
     * <p>处理成功后由 {@link #markProcessed(String, String)} 改写为 {@code done} 并延长
     * TTL；业务失败由消费端调用 {@link #release(String, String)} 删除占位；进程崩溃时
     * 短 TTL 到期后重投可以再次处理，不会像旧的 7 天长占位那样永久跳过。
     */
    public boolean alreadyProcessed(String topic, String messageId) {
        String k = key(topic, messageId);
        try {
            return !Boolean.TRUE.equals(redisTemplate.opsForValue().setIfAbsent(k, PROCESSING, processingTtl));
        } catch (RuntimeException ex) {
            LOGGER.error("MQ idempotency store unavailable; fail-closed: topic={}, messageId={}",
                    topic, messageId, ex);
            throw ex;
        }
    }

    /** 业务失败时释放「处理中」占位，允许消息重投后再次处理；已完成标记不受影响。 */
    public void release(String topic, String messageId) {
        try {
            redisTemplate.delete(key(topic, messageId));
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to release MQ idempotency key: topic={}, messageId={}", topic, messageId, ex);
        }
    }

    /** 处理成功后写入长期「已完成」标记，后续重投直接跳过。 */
    public void markProcessed(String topic, String messageId) {
        try {
            redisTemplate.opsForValue().set(key(topic, messageId), DONE, doneTtl);
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to save MQ idempotency key: topic={}, messageId={}", topic, messageId, ex);
        }
    }

    static String key(String topic, String messageId) {
        return "mq:idem:" + topic + ":" + messageId;
    }
}
