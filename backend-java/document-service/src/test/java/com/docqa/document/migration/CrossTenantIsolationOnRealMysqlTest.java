package com.docqa.document.migration;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.document.domain.DocumentRow;
import com.docqa.document.domain.DocumentStatus;
import com.docqa.document.domain.TagName;
import com.docqa.document.repository.JdbcDocumentRepository;
import com.docqa.document.repository.JdbcDocumentTagRepository;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.MySQLContainer;

/**
 * 文档域跨租户隔离的真库集成测试（不启动完整应用栈）。
 *
 * <p>在项目既有的 MySQL Testcontainers + Flyway 全量迁移基础设施上构造两个租户的数据，
 * 驱动真实 {@link JdbcDocumentRepository} / {@link JdbcDocumentTagRepository}，验证租户 B
 * 读不到租户 A 的文档、列表、标签与文档范围，且跨租户的改名/软删/解析写入都不命中任何行。
 *
 * <p>网关侧会话、问答历史、模型连接、工具审批、配额以及 admin-service 的审计/用量/导出隔离
 * 由各自模块的真库测试覆盖；user-service 用户/角色/邀请码隔离由该模块的真库测试覆盖；
 * 记忆隔离由 Python 侧测试覆盖。完整 HTTP 链路（JWT → 网关 → 下游 → Python）仍需启动
 * 完整环境验证。
 */
class CrossTenantIsolationOnRealMysqlTest {

    static {
        if (System.getProperty("api.version") == null && System.getenv("API_VERSION") == null) {
            System.setProperty("api.version", "1.44");
        }
    }

    private static final String MYSQL_IMAGE = "mysql:8.4";
    private static final String DATABASE = "docqa_document_isolation";
    private static final String USER = "tester";
    private static final String PASSWORD = "test-password";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private static final UUID TENANT_A = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID TENANT_B = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final UUID USER_A = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
    private static final UUID USER_B = UUID.fromString("bbbbbbbb-0000-0000-0000-000000000001");

    private static MySQLContainer<?> mysql;
    private static JdbcTemplate jdbc;

    private JdbcDocumentRepository documentRepository;
    private JdbcDocumentTagRepository tagRepository;

    @BeforeAll
    static void startMysql() {
        Assumptions.assumeTrue(integrationEnabled(),
                "未检测到可用 Docker/Mysql，跳过文档域跨租户真库集成测试（显式关闭请设 DOCQA_DB_IT=off）");
        mysql = new MySQLContainer<>(MYSQL_IMAGE)
                .withDatabaseName(DATABASE)
                .withUsername(USER)
                .withPassword(PASSWORD)
                .withEnv("MYSQL_ROOT_HOST", "%");
        mysql.start();
        String url = "jdbc:mysql://" + mysql.getHost() + ":" + mysql.getMappedPort(3306)
                + "/" + DATABASE + "?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC";
        Flyway.configure()
                .dataSource(url, USER, PASSWORD)
                .locations("classpath:db/migration")
                .load()
                .migrate();
        DriverManagerDataSource dataSource = new DriverManagerDataSource();
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUrl(url);
        dataSource.setUsername(USER);
        dataSource.setPassword(PASSWORD);
        jdbc = new JdbcTemplate(dataSource);
    }

    @AfterAll
    static void stopMysql() {
        if (mysql != null) {
            mysql.stop();
        }
    }

    @BeforeEach
    void setUp() {
        cleanAllTables();
        insertTenant(TENANT_A, "tenant-a");
        insertTenant(TENANT_B, "tenant-b");
        insertUser(TENANT_A, USER_A, "alice");
        insertUser(TENANT_B, USER_B, "bob");
        documentRepository = new JdbcDocumentRepository(jdbc);
        tagRepository = new JdbcDocumentTagRepository(jdbc);
    }

    @Test
    @DisplayName("文档仓储与标签：租户 B 读不到租户 A 的文档/列表/标签，跨租户写操作均为 0 行")
    void documentReadsAndWritesAreTenantScopedOnRealMysql() {
        UUID docA = UUID.fromString("d0000000-0000-0000-0000-000000000001");
        UUID docB = UUID.fromString("d0000000-0000-0000-0000-000000000002");
        documentRepository.insert(TENANT_A, document(docA, USER_A));
        documentRepository.insert(TENANT_B, document(docB, USER_B));
        UUID tagA = tagRepository.resolveOrCreate(
                TENANT_A, USER_A, List.of(new TagName("重点", "重点")), NOW).get("重点");
        tagRepository.replaceLinks(TENANT_A, docA, List.of(tagA), NOW);

        // 正确租户可见。
        assertThat(documentRepository.findById(TENANT_A, docA)).isPresent();
        assertThat(documentRepository.findByIdAndUser(TENANT_A, docA, USER_A)).isPresent();
        assertThat(documentRepository.findUserPage(
                TENANT_A, USER_A, null, null, null, null, null, 20))
                .extracting(DocumentRow::id)
                .contains(docA);
        assertThat(documentRepository.findByUser(TENANT_A, USER_A))
                .extracting(DocumentRow::id)
                .containsExactly(docA);
        assertThat(tagRepository.findNames(TENANT_A, docA)).containsExactly("重点");

        // 跨租户读取一律空。
        assertThat(documentRepository.findById(TENANT_B, docA)).isEmpty();
        assertThat(documentRepository.findByIdAndUser(TENANT_B, docA, USER_A)).isEmpty();
        assertThat(documentRepository.findByIdAndUser(TENANT_B, docA, USER_B)).isEmpty();
        assertThat(documentRepository.findUserPage(
                TENANT_B, USER_B, null, null, null, null, null, 20))
                .extracting(DocumentRow::id)
                .containsExactly(docB);
        assertThat(documentRepository.findByUser(TENANT_B, USER_A)).isEmpty();
        assertThat(tagRepository.findNames(TENANT_B, docA)).isEmpty();
        assertThat(tagRepository.findNamesByDocuments(TENANT_B, List.of(docA))).isEmpty();

        // 跨租户写操作不命中（0 行），A 自己的数据保持原状。
        assertThat(documentRepository.updateTitle(TENANT_B, docA, USER_B, "篡改")).isZero();
        assertThat(documentRepository.softDelete(TENANT_B, docA, USER_A, NOW)).isZero();
        assertThat(documentRepository.markParsing(TENANT_B, docA, USER_A, NOW)).isZero();
        DocumentRow untouched = documentRepository.findById(TENANT_A, docA).orElseThrow();
        assertThat(untouched.title()).isNull();
        assertThat(untouched.deletedAt()).isNull();
        assertThat(untouched.status()).isEqualTo(DocumentStatus.UPLOADED);
    }

    private static void insertTenant(UUID tenantId, String slug) {
        jdbc.update("""
                        INSERT INTO tenant (id, slug, name, tier, isolation, status)
                        VALUES (?, ?, ?, 'PRO', 'SHARED', 'ACTIVE')
                        """,
                tenantId.toString(), slug, slug);
    }

    private static void insertUser(UUID tenantId, UUID userId, String username) {
        String prefix = "$2a$10$" + Math.abs(username.hashCode());
        String hash = (prefix + "x".repeat(60)).substring(0, 60);
        jdbc.update("""
                        INSERT INTO app_user (tenant_id, id, username, password_hash, status)
                        VALUES (?, ?, ?, ?, 'ACTIVE')
                        """,
                tenantId.toString(), userId.toString(), username, hash);
    }

    private static DocumentRow document(UUID documentId, UUID userId) {
        String hexId = documentId.toString().replace("-", "");
        return new DocumentRow(
                documentId,
                userId,
                "file.pdf",
                null,
                "application/pdf",
                1024L,
                hexId,
                "objects/" + documentId,
                DocumentStatus.UPLOADED,
                0,
                3,
                null,
                null,
                "v1",
                null,
                null,
                null,
                null,
                null,
                null,
                NOW,
                NOW);
    }

    private static void cleanAllTables() {
        for (String table : List.of(
                "document_tag_link",
                "document_tag",
                "chunk",
                "document",
                "app_user_role",
                "app_user",
                "tenant")) {
            jdbc.update("DELETE FROM `" + table + "`");
        }
    }

    private static boolean integrationEnabled() {
        String mode = System.getenv("DOCQA_DB_IT");
        if ("off".equalsIgnoreCase(mode) || "false".equalsIgnoreCase(mode)) {
            return false;
        }
        try {
            return DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException ex) {
            return false;
        }
    }
}