package com.docqa.agentgateway.service;

import com.docqa.agentgateway.dto.AuditEvent;
import com.docqa.agentgateway.dto.Citation;
import com.docqa.agentgateway.dto.ContentWarningData;
import java.util.List;

public record ValidatedAnswer(
        List<Citation> citations,
        List<AuditEvent> auditEvents,
        String budgetStatus,
        boolean refused,
        List<ContentWarningData> contentWarnings) {

    public ValidatedAnswer(
            List<Citation> citations,
            List<AuditEvent> auditEvents,
            String budgetStatus,
            boolean refused) {
        this(citations, auditEvents, budgetStatus, refused, List.of());
    }
}
