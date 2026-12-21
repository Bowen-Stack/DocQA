package com.docqa.common.config;

import org.springframework.boot.autoconfigure.AutoConfiguration;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.context.annotation.Bean;
import org.springframework.core.env.Environment;

/**
 * Wires {@link ProductionSecretValidator} into every Java service so production deployments fail
 * fast when required secrets are empty or still use the example {@code CHANGE_ME} placeholders.
 * Non-production environments ({@code dev}/{@code local}/{@code test}) are left untouched.
 */
@AutoConfiguration
public class ProductionSecretGuardAutoConfiguration {

    @Bean
    @ConditionalOnMissingBean
    public ProductionSecretValidator productionSecretValidator(Environment environment) {
        ProductionSecretValidator validator = new ProductionSecretValidator(environment);
        validator.validate();
        return validator;
    }
}