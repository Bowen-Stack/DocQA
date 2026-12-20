package com.docqa.agentgateway.service;

import com.docqa.agentgateway.dto.Citation;
import com.docqa.agentgateway.dto.ContentWarningData;
import java.util.List;

public record CachedAnswer(
        String answer,
        List<Citation> citations,
        double confidence,
        List<ContentWarningData> contentWarnings) {

    public CachedAnswer(String answer, List<Citation> citations, double confidence) {
        this(answer, citations, confidence, List.of());
    }
}
