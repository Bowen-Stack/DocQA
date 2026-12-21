package com.docqa.agentgateway.config;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.common.config.ProductionSecretGuardAutoConfiguration;
import com.docqa.common.config.ProductionSecretValidator;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.AutoConfigurations;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

class ProductionSecretGuardAutoConfigurationTest {

    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withConfiguration(AutoConfigurations.of(ProductionSecretGuardAutoConfiguration.class));

    private static String[] placeholderProperties() {
        return new String[] {
            "DOCQA_ENV=prod",
            "DOCQA_JWT_SECRET=CHANGE_ME_JWT_SECRET",
            "DOCQA_AI_INTERNAL_TOKEN=CHANGE_ME_REPLACE_WITH_A_RANDOM_SECRET",
            "DOCQA_CRED_MASTER_KEY=CHANGE_ME_MASTER_KEY",
            "DOCQA_APP_DB_PASSWORD=CHANGE_ME_APP_PASSWORD",
            "DOCQA_REDIS_PASSWORD=CHANGE_ME_REDIS_PASSWORD",
            "DOCQA_MINIO_ACCESS_KEY=CHANGE_ME_MINIO_ACCESS_KEY",
            "DOCQA_MINIO_SECRET_KEY=CHANGE_ME_MINIO_SECRET_KEY",
            "DOCQA_MIGRATOR_DB_PASSWORD=CHANGE_ME_MIGRATOR_PASSWORD"
        };
    }

    private static String[] validProperties(String environmentValue) {
        return new String[] {
            "DOCQA_ENV=" + environmentValue,
            "DOCQA_JWT_SECRET=test-jwt-secret-with-at-least-32-bytes-1234567890",
            "DOCQA_AI_INTERNAL_TOKEN=test-internal-token-7f3a9c",
            "DOCQA_CRED_MASTER_KEY=dGVzdC1jcmVkLW1hc3Rlci1rZXktMzItYnl0ZXM=",
            "DOCQA_APP_DB_PASSWORD=test-app-db-password",
            "DOCQA_REDIS_PASSWORD=test-redis-password",
            "DOCQA_MINIO_ACCESS_KEY=test-minio-access-key",
            "DOCQA_MINIO_SECRET_KEY=test-minio-secret-key",
            "DOCQA_MIGRATOR_DB_PASSWORD=test-migrator-password"
        };
    }

    @Test
    @DisplayName("生产环境 + 占位值：应用上下文启动失败并指出配置项")
    void productionWithPlaceholdersFailsStartup() {
        runner.withPropertyValues(placeholderProperties()).run(context -> {
            assertThat(context).hasFailed();
            Throwable failure = context.getStartupFailure();
            Throwable root = rootCause(failure);
            assertThat(root).isInstanceOf(IllegalStateException.class);
            assertThat(root.getMessage())
                    .contains("DOCQA_JWT_SECRET")
                    .contains("DOCQA_AI_INTERNAL_TOKEN")
                    .contains("DOCQA_CRED_MASTER_KEY")
                    .contains("DOCQA_APP_DB_PASSWORD / DOCQA_DB_PASSWORD")
                    .contains("DOCQA_REDIS_PASSWORD")
                    .doesNotContain("CHANGE_ME_JWT_SECRET");
        });
    }

    @Test
    @DisplayName("生产环境 + 正常值：启动通过")
    void productionWithValidSecretsStarts() {
        runner.withPropertyValues(validProperties("prod")).run(context -> {
            assertThat(context).hasNotFailed();
            assertThat(context).hasSingleBean(ProductionSecretValidator.class);
        });
    }

    @Test
    @DisplayName("非生产环境 + 占位值：保持原行为直接通过")
    void nonProductionWithPlaceholdersStarts() {
        String[] properties = placeholderProperties();
        properties[0] = "DOCQA_ENV=local";
        runner.withPropertyValues(properties).run(context -> {
            assertThat(context).hasNotFailed();
            assertThat(context).hasSingleBean(ProductionSecretValidator.class);
        });
    }

    @Test
    @DisplayName("未声明环境信号时默认按生产处理，占位值同样拒绝启动")
    void defaultStrictModeRejectsPlaceholders() {
        String[] properties = placeholderProperties();
        properties[0] = "DOCQA_ENV=prod";
        runner.withPropertyValues(properties[1], properties[2], properties[3], properties[4], properties[5])
                .run(context -> {
                    assertThat(context).hasFailed();
                    assertThat(rootCause(context.getStartupFailure()))
                            .isInstanceOf(IllegalStateException.class);
                });
    }

    @Test
    @DisplayName("生产环境 + 空值：启动失败")
    void productionWithEmptySecretFailsStartup() {
        String[] properties = validProperties("prod");
        properties[1] = "DOCQA_JWT_SECRET=";
        runner.withPropertyValues(properties).run(context -> {
            assertThat(context).hasFailed();
            Throwable root = rootCause(context.getStartupFailure());
            assertThat(root).isInstanceOf(IllegalStateException.class);
            assertThat(root.getMessage()).contains("DOCQA_JWT_SECRET is not configured in production");
        });
    }

    private static Throwable rootCause(Throwable failure) {
        Throwable current = failure;
        while (current.getCause() != null && current.getCause() != current) {
            current = current.getCause();
        }
        return current;
    }
}
