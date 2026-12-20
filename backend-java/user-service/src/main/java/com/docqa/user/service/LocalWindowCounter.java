package com.docqa.user.service;

import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Redis 不可用时的进程内固定窗口降级计数（DQ-12）。
 *
 * <p>只作为限流器的兜底：计数器按「维度 key」保存当前窗口起点与计数，窗口滚动时自动重置。
 * key 由调用方传入的 SHA-256 前缀构成，不保存原始用户名或 IP；多实例下每个实例各有一份
 * 额度，但至少不会在缓存故障期间完全放行暴力破解或批量注册。
 */
final class LocalWindowCounter {

    private static final int PURGE_THRESHOLD = 4096;

    private record Window(long start, AtomicLong count) {
    }

    private final ConcurrentHashMap<String, Window> windows = new ConcurrentHashMap<>();

    long increment(String key, long windowStart) {
        if (windows.size() > PURGE_THRESHOLD) {
            windows.entrySet().removeIf(entry -> entry.getValue().start() != windowStart);
        }
        AtomicLong result = new AtomicLong();
        windows.compute(key, (ignored, existing) -> {
            Window window = existing == null || existing.start() != windowStart
                    ? new Window(windowStart, new AtomicLong())
                    : existing;
            result.set(window.count().incrementAndGet());
            return window;
        });
        return result.get();
    }

    long get(String key, long windowStart) {
        Window window = windows.get(key);
        if (window == null || window.start() != windowStart) {
            return 0L;
        }
        return window.count().get();
    }

    void reset(String key, long windowStart) {
        windows.computeIfPresent(key, (ignored, existing) ->
                existing.start() == windowStart ? null : existing);
    }
}
