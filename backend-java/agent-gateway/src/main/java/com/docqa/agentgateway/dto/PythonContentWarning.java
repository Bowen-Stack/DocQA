package com.docqa.agentgateway.dto;

import java.util.List;

public record PythonContentWarning(
        String level,
        List<Integer> citationIndexes,
        List<String> categories,
        String message) {
}