package com.docqa.document.migration;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Locale;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.ClassPathResource;

/** V15 的唯一键语义不能只靠服务层先查再改，必须由真库约束兜底。 */
class MigrationV15ContractTest {

    private static final String MIGRATION = "db/migration/V15__reupload_after_soft_delete.sql";

    @Test
    void generatedActiveMd5ReplacesTheAllRowsUniqueKey() throws IOException {
        String migration = migration().toUpperCase(Locale.ROOT);

        assertThat(migration)
                .containsPattern("ACTIVE_MD5\\s+CHAR\\(32\\)")
                .contains("GENERATED ALWAYS AS (IF(DELETED_AT IS NULL, MD5, NULL)) VIRTUAL")
                .contains("DROP INDEX UK_DOCUMENT_TENANT_USER_MD5")
                .contains("UNIQUE KEY UK_DOCUMENT_TENANT_USER_ACTIVE_MD5 "
                        + "(TENANT_ID, USER_ID, ACTIVE_MD5)")
                .doesNotContain("UNIQUE KEY UK_DOCUMENT_TENANT_USER_ACTIVE_MD5 "
                        + "(TENANT_ID, USER_ID, MD5, DELETED_AT)");
    }

    @Test
    void migrationStaysPureDdl() throws IOException {
        assertThat(Arrays.stream(migration().split("\\R"))
                        .filter(line -> line.startsWith("INSERT ")
                                || line.startsWith("UPDATE ")
                                || line.startsWith("DELETE ")
                                || line.startsWith("REPLACE "))
                        .toList())
                .isEmpty();
    }

    private static String migration() throws IOException {
        String source = new ClassPathResource(MIGRATION).getContentAsString(StandardCharsets.UTF_8);
        return Arrays.stream(source.split("\\R"))
                .map(String::strip)
                .filter(line -> !line.isEmpty() && !line.startsWith("--"))
                .collect(Collectors.joining("\n"));
    }
}
