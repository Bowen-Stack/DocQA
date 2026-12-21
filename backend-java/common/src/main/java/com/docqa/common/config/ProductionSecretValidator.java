package com.docqa.common.config;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import org.springframework.core.env.Environment;

/**
 * Production startup guard for secret-valued configuration.
 *
 * <p>Mirrors the Python data plane guard (`docqa_ai.api.main._startup_guard_error`): production is
 * the default unless one of {@code DOCQA_ENV}, {@code APP_ENV}, {@code SPRING_PROFILES_ACTIVE} or
 * {@code DOCQA_AI_ENVIRONMENT} explicitly carries a non-production value ({@code dev}, {@code local},
 * {@code test}, {@code development}, {@code testing}, {@code ci}). In production, required secrets
 * that are empty or still use the example placeholder prefix {@code CHANGE_ME} fail startup with a
 * message naming the configuration item. The check is deliberately limited to empty values and the
 * placeholder prefix; it never scores secret strength and never echoes secret values.</p>
 *
 * <p>Only properties exposed to the current service are checked: when a property has not been
 * bound or supplied in the environment, it is skipped. Services that declare the property in
 * {@code application.yml} always resolve a value (possibly empty), so empty values are caught.</p>
 */
public final class ProductionSecretValidator {

    /** Prefix shared by every placeholder in {@code ops/env/*.env.example}. */
    public static final String PLACEHOLDER_PREFIX = "CHANGE_ME";

    static final Set<String> NON_PRODUCTION_VALUES =
            Set.of("dev", "local", "test", "development", "testing", "ci");

    private static final List<String> PRODUCTION_ENV_NAMES = List.of(
            "DOCQA_ENV", "APP_ENV", "SPRING_PROFILES_ACTIVE", "DOCQA_AI_ENVIRONMENT");

    private final Environment environment;

    public ProductionSecretValidator(Environment environment) {
        this.environment = environment;
    }

    public boolean isProduction() {
        List<String> signals = new ArrayList<>();
        for (String name : PRODUCTION_ENV_NAMES) {
            String value = environment.getProperty(name);
            if (value != null) {
                signals.add(value);
            }
        }
        String active = environment.getProperty("spring.profiles.active");
        if (active != null) {
            signals.add(active);
        }
        for (String profile : environment.getActiveProfiles()) {
            signals.add(profile);
        }
        for (String raw : signals) {
            for (String part : raw.split(",")) {
                if (NON_PRODUCTION_VALUES.contains(part.trim().toLowerCase(Locale.ROOT))) {
                    return false;
                }
            }
        }
        return true;
    }

    public static boolean isPlaceholder(String value) {
        return value != null && value.trim().startsWith(PLACEHOLDER_PREFIX);
    }

    public void validate() {
        if (!isProduction()) {
            return;
        }
        List<String> problems = new ArrayList<>();
        checkInternalCredential(problems);
        checkRequired(problems, "DOCQA_JWT_SECRET", "DOCQA_JWT_SECRET", "docqa.jwt.secret");
        checkRequired(
                problems,
                "DOCQA_CRED_MASTER_KEY",
                "DOCQA_CRED_MASTER_KEY",
                "docqa.ai.model-connection.master-key");
        checkPreviousKeys(problems);
        checkRequired(
                problems,
                "DOCQA_APP_DB_PASSWORD / DOCQA_DB_PASSWORD",
                "DOCQA_APP_DB_PASSWORD",
                "DOCQA_DB_PASSWORD",
                "spring.datasource.password");
        checkRequired(
                problems,
                "DOCQA_MIGRATOR_DB_PASSWORD",
                "DOCQA_MIGRATOR_DB_PASSWORD",
                "spring.flyway.password");
        checkRequired(problems, "DOCQA_REDIS_PASSWORD", "DOCQA_REDIS_PASSWORD", "spring.data.redis.password");
        checkRequired(
                problems,
                "DOCQA_MINIO_ACCESS_KEY",
                "DOCQA_MINIO_ACCESS_KEY",
                "docqa.minio.access-key");
        checkRequired(
                problems,
                "DOCQA_MINIO_SECRET_KEY",
                "DOCQA_MINIO_SECRET_KEY",
                "docqa.minio.secret-key");
        if (!problems.isEmpty()) {
            throw new IllegalStateException(
                    "production secret guard rejected the configuration: "
                            + String.join("; ", problems)
                            + ". Replace empty or placeholder secrets with high-entropy values, "
                            + "or set DOCQA_ENV=dev/local for non-production.");
        }
    }

    private void checkInternalCredential(List<String> problems) {
        String token = lookup(
                "DOCQA_AI_INTERNAL_TOKEN",
                "docqa.ai.internal-token",
                "docqa.services.internal-token",
                "docqa.auth.internal-token");
        String hmac = lookup(
                "DOCQA_AI_INTERNAL_HMAC_SECRET",
                "docqa.python.internal-hmac-secret",
                "docqa.ai.internal-hmac-secret");
        if (token == null && hmac == null) {
            // This service does not expose an internal credential; nothing to validate.
            return;
        }
        if (isBlank(token) && isBlank(hmac)) {
            problems.add(
                    "DOCQA_AI_INTERNAL_TOKEN or DOCQA_AI_INTERNAL_HMAC_SECRET is not configured in production; "
                            + "set at least one to a high-entropy secret");
            return;
        }
        addPlaceholderProblem(problems, "DOCQA_AI_INTERNAL_TOKEN", token);
        addPlaceholderProblem(problems, "DOCQA_AI_INTERNAL_HMAC_SECRET", hmac);
    }

    private void checkPreviousKeys(List<String> problems) {
        String raw = lookup("DOCQA_CRED_MASTER_KEY_PREVIOUS", "docqa.ai.model-connection.previous-keys");
        if (raw == null || raw.isBlank()) {
            return;
        }
        for (String entry : raw.split(",")) {
            if (isPlaceholder(entry)) {
                problems.add(
                        "DOCQA_CRED_MASTER_KEY_PREVIOUS still uses the example placeholder value (CHANGE_ME*); "
                                + "replace it with a high-entropy secret");
                return;
            }
        }
    }

    private void checkRequired(List<String> problems, String displayName, String... keys) {
        String value = lookup(keys);
        if (value == null) {
            // Property is neither bound by this service nor present in the environment.
            return;
        }
        if (value.isBlank()) {
            problems.add(displayName + " is not configured in production; set it to a high-entropy secret");
            return;
        }
        if (isPlaceholder(value)) {
            problems.add(
                    displayName
                            + " still uses the example placeholder value (CHANGE_ME*); "
                            + "replace it with a high-entropy secret");
        }
    }

    private static void addPlaceholderProblem(List<String> problems, String name, String value) {
        if (value != null && !value.isBlank() && isPlaceholder(value)) {
            problems.add(
                    name
                            + " still uses the example placeholder value (CHANGE_ME*); "
                            + "replace it with a high-entropy secret");
        }
    }

    private String lookup(String... keys) {
        for (String key : keys) {
            String value = environment.getProperty(key);
            if (value != null) {
                return value;
            }
        }
        return null;
    }

    private static boolean isBlank(String value) {
        return value == null || value.isBlank();
    }
}