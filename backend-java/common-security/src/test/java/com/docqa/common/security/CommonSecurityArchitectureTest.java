package com.docqa.common.security;

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;

import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.junit.AnalyzeClasses;
import com.tngtech.archunit.junit.ArchTest;
import com.tngtech.archunit.lang.ArchRule;

@AnalyzeClasses(
        packages = "com.docqa.common.security",
        importOptions = ImportOption.DoNotIncludeTests.class)
class CommonSecurityArchitectureTest {

    @ArchTest
    static final ArchRule common_security_must_not_depend_on_service_modules = noClasses()
            .should()
            .dependOnClassesThat()
            .resideInAnyPackage(
                    "com.docqa.agentgateway..",
                    "com.docqa.document..",
                    "com.docqa.user..",
                    "com.docqa.audit..");

    @ArchTest
    static final ArchRule common_security_must_not_depend_on_infrastructure = noClasses()
            .should()
            .dependOnClassesThat()
            .resideInAnyPackage(
                    "org.springframework.data.redis..",
                    "org.apache.rocketmq..",
                    "io.minio..",
                    "java.net.http..",
                    "java.sql..",
                    "javax.sql..",
                    "org.springframework.security..");
}
