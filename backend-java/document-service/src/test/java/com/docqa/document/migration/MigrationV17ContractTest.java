package com.docqa.document.migration;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Locale;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.ClassPathResource;

/** V17 对象清理队列的 DDL 必须与存储设计文档逐字一致，且保持纯 DDL。 */
class MigrationV17ContractTest {

    private static final String MIGRATION = "db/migration/V17__object_cleanup_task.sql";

    @Test
    void migrationMatchesStorageDoc() throws IOException {
        String migration = normalize(readClasspath(MIGRATION));
        String storage = normalize(sqlBlock(readRepoFile("docs/02-design/storage.md"), "### 2.21 object_cleanup_task"));

        assertThat(migration)
                .as("V17 迁移必须与存储设计文档的 DDL 逐字一致")
                .isEqualTo(storage);
    }

    @Test
    void migrationOnlyAddsThePlannedTableAndStaysPureDdl() throws IOException {
        String migration = normalize(readClasspath(MIGRATION)).toUpperCase(Locale.ROOT);
        assertThat(migration).contains("CREATE TABLE OBJECT_CLEANUP_TASK");
        assertThat(migration).contains("UNIQUE KEY UK_OBJECT_CLEANUP_SCOPE (TENANT_ID, DOCUMENT_ID, OBJECT_KEY)");
        assertThat(migration).contains("KEY IDX_OBJECT_CLEANUP_PENDING (UPDATED_AT)");
        assertThat(migration).doesNotContain("ALTER TABLE");
        assertThat(Arrays.stream(migration.split("\\R"))
                        .filter(line -> line.startsWith("INSERT ")
                                || line.startsWith("UPDATE ")
                                || line.startsWith("DELETE ")
                                || line.startsWith("REPLACE "))
                        .toList())
                .as("迁移不得含 INSERT/UPDATE/DELETE/REPLACE：迁移账号没有业务表写权限")
                .isEmpty();
    }

    private static String readClasspath(String name) throws IOException {
        return new ClassPathResource(name).getContentAsString(StandardCharsets.UTF_8);
    }

    private static String sqlBlock(String markdown, String headingPrefix) {
        int heading = markdown.indexOf(headingPrefix);
        if (heading < 0) {
            throw new IllegalStateException("文档缺少小节：" + headingPrefix);
        }
        int fence = markdown.indexOf("```sql", heading);
        if (fence < 0) {
            throw new IllegalStateException("小节内缺少 sql 代码块：" + headingPrefix);
        }
        int start = markdown.indexOf('\n', fence) + 1;
        int end = markdown.indexOf("```", start);
        if (end < 0) {
            throw new IllegalStateException("sql 代码块未闭合：" + headingPrefix);
        }
        return markdown.substring(start, end);
    }

    private static String normalize(String sql) {
        return Arrays.stream(sql.split("\\R"))
                .map(String::strip)
                .filter(line -> !line.isEmpty())
                .filter(line -> !line.startsWith("--"))
                .collect(Collectors.joining("\n"));
    }

    private static String readRepoFile(String relativePath) throws IOException {
        Path directory = Path.of("").toAbsolutePath();
        while (directory != null) {
            Path candidate = directory.resolve(relativePath);
            if (Files.isRegularFile(candidate)) {
                return Files.readString(candidate, StandardCharsets.UTF_8);
            }
            directory = directory.getParent();
        }
        throw new IllegalStateException(relativePath + " not found from " + Path.of("").toAbsolutePath());
    }
}
