package com.docqa.agentgateway.dto;

import java.util.List;

public record ContentWarningData(
        String level,
        List<Integer> citationIndexes,
        List<String> categories,
        String message) {
}