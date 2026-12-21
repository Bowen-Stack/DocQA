package com.docqa.common.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.HashMap;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.MapPropertySource;
import org.springframework.core.env.StandardEnvironment;

class ProductionSecretValidatorTest {

    private static StandardEnvironment environment(Map<String, String> properties) {
        StandardEnvironment environment = new StandardEnvironment();
        environment.getPropertySources().remove(StandardEnvironment.SYSTEM_ENVIRONMENT_PROPERTY_SOURCE_NAME);
        environment.getPropertySources().remove(StandardEnvironment.SYSTEM_PROPERTIES_PROPERTY_SOURCE_NAME);
        environment.getPropertySources().addFirst(new MapPropertySource("test", new HashMap<>(properties)));
        return environment;
    }

    private static Map<String, String> validProductionProperties() {
        Map<String, String> properties = new HashMap<>();
        properties.put("DOCQA_ENV", "prod");
        properties.put("DOCQA_JWT_SECRET", "test-jwt-secret-with-at-least-32-bytes-1234567890");
        properties.put("DOCQA_AI_INTERNAL_TOKEN", "test-internal-token-7f3a9c");
        properties.put("DOCQA_CRED_MASTER_KEY", "dGVzdC1jcmVkLW1hc3Rlci1rZXktMzItYnl0ZXM=");
        properties.put("DOCQA_APP_DB_PASSWORD", "test-app-db-password");
        properties.put("DOCQA_REDIS_PASSWORD", "test-redis-password");
        properties.put("DOCQA_MINIO_ACCESS_KEY", "test-minio-access-key");
        properties.put("DOCQA_MINIO_SECRET_KEY", "test-minio-secret-key");
        properties.put("DOCQA_MIGRATOR_DB_PASSWORD", "test-migrator-password");
        return properties;
    }

    @Test
    void productionIsTheDefaultWhenNoEnvironmentSignalsAreSet() {
        ProductionSecretValidator validator = new ProductionSecretValidator(environment(Map.of()));
        assertThat(validator.isProduction()).isTrue();
    }

    @Test
    void explicitNonProductionValuesDisableTheGuard() {
        for (String value : new String[] {"dev", "local", "test", "development", "testing", "ci"}) {
            Map<String, String> properties = validProductionProperties();
            properties.put("DOCQA_ENV", value);
            assertThat(new ProductionSecretValidator(environment(properties)).isProduction())
                    .as("DOCQA_ENV=%s", value)
                    .isFalse();
        }
    }

    @Test
    void activeTestProfileIsNonProduction() {
        StandardEnvironment environment = environment(Map.of("DOCQA_ENV", "prod"));
        environment.setActiveProfiles("test");
        assertThat(new ProductionSecretValidator(environment).isProduction()).isFalse();
    }

    @Test
    void placeholderPrefixIsDetected() {
        assertThat(ProductionSecretValidator.isPlaceholder("CHANGE_ME_JWT_SECRET")).isTrue();
        assertThat(ProductionSecretValidator.isPlaceholder("  CHANGE_ME_SOMETHING")).isTrue();
        assertThat(ProductionSecretValidator.isPlaceholder("test-secret")).isFalse();
        assertThat(ProductionSecretValidator.isPlaceholder("")).isFalse();
        assertThat(ProductionSecretValidator.isPlaceholder(null)).isFalse();
    }

    @Test
    void productionAcceptsNonPlaceholderValues() {
        ProductionSecretValidator validator = new ProductionSecretValidator(environment(validProductionProperties()));
        validator.validate();
    }

    @Test
    void productionRejectsPlaceholderValuesAndNamesEachConfigItem() {
        Map<String, String> properties = validProductionProperties();
        properties.put("DOCQA_JWT_SECRET", "CHANGE_ME_JWT_SECRET");
        properties.put("DOCQA_AI_INTERNAL_TOKEN", "CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET");
        properties.put("DOCQA_CRED_MASTER_KEY", "CHANGE_ME_MASTER_KEY");
        properties.put("DOCQA_APP_DB_PASSWORD", "CHANGE_ME_APP_PASSWORD");
        properties.put("DOCQA_REDIS_PASSWORD", "CHANGE_ME_REDIS_PASSWORD");
        properties.put("DOCQA_MINIO_ACCESS_KEY", "CHANGE_ME_MINIO_ACCESS_KEY");
        properties.put("DOCQA_MINIO_SECRET_KEY", "CHANGE_ME_MINIO_SECRET_KEY");
        properties.put("DOCQA_MIGRATOR_DB_PASSWORD", "CHANGE_ME_MIGRATOR_PASSWORD");

        assertThatThrownBy(() -> new ProductionSecretValidator(environment(properties)).validate())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("DOCQA_JWT_SECRET")
                .hasMessageContaining("DOCQA_AI_INTERNAL_TOKEN")
                .hasMessageContaining("DOCQA_CRED_MASTER_KEY")
                .hasMessageContaining("DOCQA_APP_DB_PASSWORD / DOCQA_DB_PASSWORD")
                .hasMessageContaining("DOCQA_REDIS_PASSWORD")
                .hasMessageContaining("DOCQA_MINIO_ACCESS_KEY")
                .hasMessageContaining("DOCQA_MINIO_SECRET_KEY")
                .hasMessageContaining("DOCQA_MIGRATOR_DB_PASSWORD")
                .hasMessageNotContaining("CHANGE_ME_JWT_SECRET");
    }

    @Test
    void productionRejectsEmptyValues() {
        Map<String, String> properties = validProductionProperties();
        properties.put("DOCQA_JWT_SECRET", "");
        properties.put("spring.datasource.password", "");
        properties.remove("DOCQA_APP_DB_PASSWORD");

        assertThatThrownBy(() -> new ProductionSecretValidator(environment(properties)).validate())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("DOCQA_JWT_SECRET")
                .hasMessageContaining("DOCQA_APP_DB_PASSWORD / DOCQA_DB_PASSWORD");
    }

    @Test
    void productionAcceptsAnHmacOnlyInternalCredential() {
        Map<String, String> properties = validProductionProperties();
        properties.remove("DOCQA_AI_INTERNAL_TOKEN");
        properties.put("DOCQA_AI_INTERNAL_HMAC_SECRET", "test-internal-hmac-secret-4d8e2b");

        new ProductionSecretValidator(environment(properties)).validate();
    }

    @Test
    void productionRejectsEmptyInternalCredentials() {
        Map<String, String> properties = validProductionProperties();
        properties.put("DOCQA_AI_INTERNAL_TOKEN", "");

        assertThatThrownBy(() -> new ProductionSecretValidator(environment(properties)).validate())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("DOCQA_AI_INTERNAL_TOKEN or DOCQA_AI_INTERNAL_HMAC_SECRET");
    }

    @Test
    void nonProductionIgnoresPlaceholders() {
        Map<String, String> properties = validProductionProperties();
        properties.put("DOCQA_ENV", "local");
        properties.put("DOCQA_JWT_SECRET", "CHANGE_ME_JWT_SECRET");
        properties.put("DOCQA_AI_INTERNAL_TOKEN", "CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET");
        properties.put("DOCQA_CRED_MASTER_KEY", "CHANGE_ME_MASTER_KEY");
        properties.put("DOCQA_APP_DB_PASSWORD", "CHANGE_ME_APP_PASSWORD");
        properties.put("DOCQA_REDIS_PASSWORD", "CHANGE_ME_REDIS_PASSWORD");
        properties.put("DOCQA_MINIO_ACCESS_KEY", "CHANGE_ME_MINIO_ACCESS_KEY");
        properties.put("DOCQA_MINIO_SECRET_KEY", "CHANGE_ME_MINIO_SECRET_KEY");

        new ProductionSecretValidator(environment(properties)).validate();
    }

    @Test
    void resolvedPlaceholderPropertiesAreValidatedLikeRawEnvironmentValues() {
        Map<String, String> properties = new HashMap<>();
        properties.put("DOCQA_ENV", "prod");
        properties.put("DOCQA_JWT_SECRET", "CHANGE_ME_JWT_SECRET");
        properties.put("docqa.jwt.secret", "${DOCQA_JWT_SECRET:}");
        properties.put("docqa.ai.internal-token", "${DOCQA_AI_INTERNAL_TOKEN:}");
        properties.put("DOCQA_AI_INTERNAL_TOKEN", "");

        assertThatThrownBy(() -> new ProductionSecretValidator(environment(properties)).validate())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("DOCQA_JWT_SECRET");
    }
}