package com.docqa.agentgateway.service;

import com.docqa.agentgateway.dto.ContentWarningData;
import com.docqa.agentgateway.dto.PythonContentWarning;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/**
 * Validates the optional prompt-injection warning list returned by the Python data plane and maps
 * it to the gateway DTO. Only category labels and citation positions cross the boundary; document
 * text never travels in this field.
 */
public class ContentWarningValidator {

    static final int MAX_WARNINGS = 10;
    static final int MAX_CITATION_INDEXES = 20;
    static final int MAX_CATEGORIES = 4;
    static final int MAX_MESSAGE_LENGTH = 500;
    private static final Set<String> LEVELS = Set.of("WARN", "STRONG");
    private static final Set<String> CATEGORIES =
            Set.of("rule_override", "role_change", "fixed_output", "system_spoof");

    public List<ContentWarningData> validate(List<PythonContentWarning> warnings, int citationCount) {
        if (warnings == null) {
            return List.of();
        }
        if (warnings.size() > MAX_WARNINGS) {
            throw violation("contentWarnings exceed the maximum count");
        }
        List<ContentWarningData> converted = new ArrayList<>();
        for (PythonContentWarning warning : warnings) {
            if (warning == null) {
                throw violation("contentWarning entry is missing");
            }
            if (warning.level() == null || !LEVELS.contains(warning.level())) {
                throw violation("contentWarning level is invalid");
            }
            if (warning.message() == null
                    || warning.message().isBlank()
                    || warning.message().length() > MAX_MESSAGE_LENGTH) {
                throw violation("contentWarning message is missing or too long");
            }
            List<Integer> indexes = validateCitationIndexes(warning.citationIndexes(), citationCount);
            List<String> categories = validateCategories(warning.categories());
            converted.add(new ContentWarningData(warning.level(), indexes, categories, warning.message()));
        }
        return List.copyOf(converted);
    }

    private List<Integer> validateCitationIndexes(List<Integer> indexes, int citationCount) {
        if (indexes == null || indexes.isEmpty() || indexes.size() > MAX_CITATION_INDEXES) {
            throw violation("contentWarning citationIndexes count is invalid");
        }
        List<Integer> clean = new ArrayList<>();
        for (Integer index : indexes) {
            if (index == null || index < 1 || index > citationCount) {
                throw violation("contentWarning citationIndex is outside the citation range");
            }
            clean.add(index);
        }
        return List.copyOf(clean);
    }

    private List<String> validateCategories(List<String> categories) {
        if (categories == null || categories.isEmpty() || categories.size() > MAX_CATEGORIES) {
            throw violation("contentWarning categories count is invalid");
        }
        List<String> clean = new ArrayList<>();
        for (String category : categories) {
            if (category == null || !CATEGORIES.contains(category)) {
                throw violation("contentWarning category is invalid");
            }
            if (!clean.contains(category)) {
                clean.add(category);
            }
        }
        return List.copyOf(clean);
    }

    private BusinessException violation(String detail) {
        return new BusinessException(ErrorCode.AGT_UPSTREAM_004, detail);
    }
}