package com.docqa.common.trace;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

class TracePropagationTest {

    private static final String TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";
    private static final String SPAN_ID = "00f067aa0ba902b7";

    @Test
    void formatsValidW3cTraceparentForValidTraceId() {
        String traceparent = TracePropagation.traceparent(TRACE_ID, SPAN_ID);

        assertThat(traceparent).isEqualTo("00-" + TRACE_ID + "-" + SPAN_ID + "-01");
        assertThat(TracePropagation.extractTraceId(traceparent)).isEqualTo(TRACE_ID);
    }

    @Test
    void generatedTraceparentCarriesTheSameTraceId() {
        String traceparent = TracePropagation.traceparent(TRACE_ID);

        assertThat(traceparent).matches("^00-" + TRACE_ID + "-[0-9a-f]{16}-01$");
        assertThat(TracePropagation.extractTraceId(traceparent)).isEqualTo(TRACE_ID);
    }

    @Test
    void rejectsMissingInvalidOrZeroContexts() {
        assertThat(TracePropagation.traceparent(null)).isNull();
        assertThat(TracePropagation.traceparent("not-a-trace")).isNull();
        assertThat(TracePropagation.traceparent("0".repeat(32))).isNull();
        assertThat(TracePropagation.traceparent(TRACE_ID, "0".repeat(16))).isNull();
        assertThat(TracePropagation.extractTraceId(null)).isNull();
        assertThat(TracePropagation.extractTraceId("")).isNull();
        assertThat(TracePropagation.extractTraceId("bogus")).isNull();
        assertThat(TracePropagation.extractTraceId("00-" + "0".repeat(32) + "-" + SPAN_ID + "-01")).isNull();
        assertThat(TracePropagation.extractTraceId("00-" + TRACE_ID + "-" + "0".repeat(16) + "-01")).isNull();
    }
}