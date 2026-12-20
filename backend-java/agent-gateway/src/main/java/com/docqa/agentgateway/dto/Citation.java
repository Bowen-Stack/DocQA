package com.docqa.agentgateway.dto;

import java.util.UUID;

public record Citation(
        UUID documentId,
        int chunkIndex,
        double score,
        String snippet,
        Integer pageNo,
        String location) {

    public Citation(UUID documentId, int chunkIndex, double score, String snippet) {
        this(documentId, chunkIndex, score, snippet, null, null);
    }
}
