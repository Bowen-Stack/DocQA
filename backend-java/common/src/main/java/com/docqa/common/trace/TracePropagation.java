package com.docqa.common.trace;

import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * W3C Trace Context {@code traceparent} 编解码：MQ 消息头与跨服务调用共用的传播格式。
 *
 * <p>Java 侧没有引入 OpenTelemetry SDK，链路标识统一落在 {@link TraceIdContext}；
 * 这里负责把 32 位 traceId 包装成 {@code 00-<traceId>-<spanId>-01}，以及从入站
 * {@code traceparent} 中恢复 traceId。格式与 Python 侧 {@code docqa_ai.tracing}
 * 和 {@code TraceIdFilter} 保持一致。
 */
public final class TracePropagation {

    public static final String TRACEPARENT_HEADER = "traceparent";

    private static final String ZERO_SPAN_ID = "0000000000000000";
    private static final Pattern TRACEPARENT_PATTERN =
            Pattern.compile("^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$");

    private TracePropagation() {
    }

    /** 为给定 traceId 生成带随机 spanId 的 traceparent；traceId 非法时返回 null（不写无效头）。 */
    public static String traceparent(String traceId) {
        if (!TraceIdContext.isValid(traceId)) {
            return null;
        }
        return traceparent(traceId, newSpanId());
    }

    /** 生成指定 spanId 的 traceparent，便于测试与重放同一上下文。 */
    public static String traceparent(String traceId, String spanId) {
        if (!TraceIdContext.isValid(traceId) || spanId == null
                || !spanId.matches("^[0-9a-f]{16}$") || ZERO_SPAN_ID.equals(spanId)) {
            return null;
        }
        return "00-" + traceId + "-" + spanId + "-01";
    }

    /** 从入站 traceparent 提取 traceId；缺失或格式非法返回 null。 */
    public static String extractTraceId(String traceparent) {
        if (traceparent == null || traceparent.isBlank()) {
            return null;
        }
        Matcher matcher = TRACEPARENT_PATTERN.matcher(traceparent.trim());
        if (!matcher.matches()) {
            return null;
        }
        String traceId = matcher.group(1);
        String spanId = matcher.group(2);
        if (!TraceIdContext.isValid(traceId) || ZERO_SPAN_ID.equals(spanId)) {
            return null;
        }
        return traceId;
    }

    public static String newSpanId() {
        return UUID.randomUUID().toString().replace("-", "").substring(0, 16);
    }
}