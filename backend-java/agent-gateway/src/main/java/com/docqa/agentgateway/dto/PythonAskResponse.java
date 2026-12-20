package com.docqa.agentgateway.dto;

import java.time.Instant;
import java.util.List;

public record PythonAskResponse(
        String protocolVersion,
        String traceId,
        String answer,
        List<PythonCitation> citations,
        double confidence,
        String budgetStatus,
        int tokenUsed,
        int toolCallsMade,
        int roundsUsed,
        List<PythonAuditEvent> auditEvents,
        Instant finishedAt,
        PythonPendingApproval pendingApproval,
        boolean refused,
        List<PythonContentWarning> contentWarnings,
        int rerankTokens) {

    public PythonAskResponse(
            String protocolVersion,
            String traceId,
            String answer,
            List<PythonCitation> citations,
            double confidence,
            String budgetStatus,
            int tokenUsed,
            int toolCallsMade,
            int roundsUsed,
            List<PythonAuditEvent> auditEvents,
            Instant finishedAt,
            PythonPendingApproval pendingApproval,
            boolean refused,
            List<PythonContentWarning> contentWarnings) {
        this(
                protocolVersion,
                traceId,
                answer,
                citations,
                confidence,
                budgetStatus,
                tokenUsed,
                toolCallsMade,
                roundsUsed,
                auditEvents,
                finishedAt,
                pendingApproval,
                refused,
                contentWarnings,
                0);
    }

    public PythonAskResponse(
            String protocolVersion,
            String traceId,
            String answer,
            List<PythonCitation> citations,
            double confidence,
            String budgetStatus,
            int tokenUsed,
            int toolCallsMade,
            int roundsUsed,
            List<PythonAuditEvent> auditEvents,
            Instant finishedAt,
            PythonPendingApproval pendingApproval,
            boolean refused) {
        this(
                protocolVersion,
                traceId,
                answer,
                citations,
                confidence,
                budgetStatus,
                tokenUsed,
                toolCallsMade,
                roundsUsed,
                auditEvents,
                finishedAt,
                pendingApproval,
                refused,
                null,
                0);
    }
}
