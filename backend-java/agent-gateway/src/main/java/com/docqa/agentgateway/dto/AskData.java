package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

public record AskData(
        UUID conversationId,
        UUID messageId,
        String answer,
        List<Citation> citations,
        double confidence,
        String budgetStatus,
        int tokenUsed,
        int toolCallsMade,
        int roundsUsed,
        boolean cacheHit,
        boolean idempotentReplay,
        Instant createdAt,
        PendingApprovalData pendingApproval,
        boolean refused,
        List<ContentWarningData> contentWarnings) {

    public AskData(
            UUID conversationId,
            UUID messageId,
            String answer,
            List<Citation> citations,
            double confidence,
            String budgetStatus,
            int tokenUsed,
            int toolCallsMade,
            int roundsUsed,
            boolean cacheHit,
            boolean idempotentReplay,
            Instant createdAt,
            PendingApprovalData pendingApproval,
            boolean refused) {
        this(
                conversationId,
                messageId,
                answer,
                citations,
                confidence,
                budgetStatus,
                tokenUsed,
                toolCallsMade,
                roundsUsed,
                cacheHit,
                idempotentReplay,
                createdAt,
                pendingApproval,
                refused,
                List.of());
    }
}
