package com.docqa.agentgateway.dto;

import java.util.UUID;

/** 数据面返回的引用；pageNo/location 为可选扩展字段，当前 Python 侧可能不提供。 */
public record PythonCitation(
        UUID documentId,
        int chunkIndex,
        double score,
        String snippet,
        Integer pageNo,
        String location) {

    public PythonCitation(UUID documentId, int chunkIndex, double score, String snippet) {
        this(documentId, chunkIndex, score, snippet, null, null);
    }
}
