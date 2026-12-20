package com.docqa.adminservice.repository;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.adminservice.dto.AuditEventItem;
import com.docqa.adminservice.dto.UserDataExportData;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Instant;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.FileSystemResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.MySQLContainer;

/**
 * admin-service 跨租户隔离真库集成测试（不启动完整应用栈）。
 *
 * <p>用项目既有的 MySQL Testcontainers 基础设施，执行 document-service 发布的全量 Flyway
 * 迁移文件得到生产同形 schema，构造两个租户的审计事件、问答执行、文档/会话/消息与配额数据，
 * 再驱动 admin-service 的真实只读仓储验证：审计查询（{@link JdbcAdminAuditQueryRepository}）、
 * 用量聚合（{@link JdbcAiUsageRepository}）与用户数据导出（{@link JdbcUserDataExportRepository}）
 * 均不能读取另一个租户的数据——即使管理员传入另一个租户的 userId 也只能得到空结果或 0 计数。
 *
 * <p>没有 Docker 时整类跳过；显式关闭设 {@code DOCQA_DB_IT=off}。
 */
class CrossTenantIsolationOnRealMysqlTest {

    static {
        if (System.getProperty("api.version") == null && System.getenv("API_VERSION") == null) {
            System.setProperty("api.version", "1.44");
        }
    }

    private static final String MYSQL_IMAGE = "mysql:8.4";
    private static final String DATABASE = "docqa_admin_isolation";
    private static final String USER = "tester";
    private static final String PASSWORD = "test-password";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private static final UUID TENANT_A = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID TENANT_B = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final UUID USER_A = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
    private static final UUID USER_B = UUID.fromString("bbbbbbbb-0000-0000-0000-000000000001");
    private static final UUID ADMIN_A = UUID.fromString("aaaaaaaa-0000-0000-0000-0000000000a1");
    private static final UUID ADMIN_B = UUID.fromString("bbbbbbbb-0000-0000-0000-0000000000a1");

    private static MySQLContainer<?> mysql;
    private static JdbcTemplate jdbc;

    private JdbcAdminAuditQueryRepository auditQueryRepository;
    private JdbcAiUsageRepository aiUsageRepository;
    private JdbcUserDataExportRepository userDataExportRepository;

    @BeforeAll
    static void startMysql() throws SQLException, IOException {
        Assumptions.assumeTrue(integrationEnabled(),
                "未检测到可用 Docker/Mysql，跳过管理面跨租户真库集成测试（显式关闭请设 DOCQA_DB_IT=off）");
        mysql = new MySQLContainer<>(MYSQL_IMAGE)
                .withDatabaseName(DATABASE)
                .withUsername(USER)
                .withPassword(PASSWORD)
                .withEnv("MYSQL_ROOT_HOST", "%");
        mysql.start();
        applyMigrations(jdbcUrl());
        DriverManagerDataSource dataSource = new DriverManagerDataSource();
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUrl(jdbcUrl());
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
        insertUser(TENANT_A, ADMIN_A, "admin-a");
        insertUser(TENANT_B, ADMIN_B, "admin-b");
        insertRole(TENANT_A, USER_A, "USER");
        insertRole(TENANT_B, USER_B, "USER");
        insertRole(TENANT_A, ADMIN_A, "ADMIN");
        insertRole(TENANT_B, ADMIN_B, "ADMIN");
        auditQueryRepository = new JdbcAdminAuditQueryRepository(jdbc, new ObjectMapper().findAndRegisterModules());
        aiUsageRepository = new JdbcAiUsageRepository(jdbc);
        userDataExportRepository = new JdbcUserDataExportRepository(jdbc);
    }

    @Test
    @DisplayName("审计、用量与用户数据导出：管理查询只看到本租户，跨租户传 userId 也拿不到数据")
    void adminQueriesCannotCrossTenantsOnRealMysql() {
        UUID docA = UUID.fromString("d1111111-0000-0000-0000-000000000001");
        UUID docB = UUID.fromString("d2222222-0000-0000-0000-000000000001");
        insertDocument(docA, TENANT_A, USER_A, "a".repeat(32));
        insertDocument(docB, TENANT_B, USER_B, "b".repeat(32));
        UUID tagA = UUID.fromString("70000000-0000-0000-0000-000000000001");
        insertTag(tagA, TENANT_A, USER_A, "重点");
        insertTagLink(TENANT_A, docA, tagA);

        UUID convA = UUID.fromString("c1111111-0000-0000-0000-000000000001");
        UUID convB = UUID.fromString("c2222222-0000-0000-0000-000000000001");
        insertConversation(convA, TENANT_A, USER_A, "A 会话");
        insertConversation(convB, TENANT_B, USER_B, "B 会话");
        insertMessage(UUID.randomUUID(), TENANT_A, convA, "A 的提问", "req-a");
        insertMessage(UUID.randomUUID(), TENANT_B, convB, "B 的提问", "req-b");

        insertQuota(TENANT_A, USER_A, 80L, 8000L, ADMIN_A);
        insertQuota(TENANT_B, USER_B, 20L, 2000L, ADMIN_B);

        insertExecution(TENANT_A, USER_A, convA, "SUCCESS", 100, NOW);
        insertExecution(TENANT_B, USER_B, convB, "FAILED", 200, NOW.plusSeconds(10));
        insertAudit(TENANT_A, USER_A, "a".repeat(32), "ASK_COMPLETED", NOW);
        insertAudit(TENANT_B, USER_B, "b".repeat(32), "ASK_FAILED", NOW.plusSeconds(10));

        // 用户数据导出：本租户完整可见，跨租户传入 A 的 userId 全部为空。
        assertThat(userDataExportRepository.findUser(TENANT_A, USER_A))
                .get().extracting(UserDataExportRepository.UserProfile::username)
                .isEqualTo("alice");
        assertThat(userDataExportRepository.findRoles(TENANT_A, USER_A)).containsExactly("USER");
        assertThat(userDataExportRepository.findQuota(TENANT_A, USER_A)).isPresent();
        assertThat(userDataExportRepository.findDocuments(TENANT_A, USER_A))
                .extracting(UserDataExportData.DocumentSnapshot::documentId)
                .containsExactly(docA);
        assertThat(userDataExportRepository.findDocuments(TENANT_A, USER_A).get(0).tags())
                .containsExactly("重点");
        assertThat(userDataExportRepository.findConversations(TENANT_A, USER_A))
                .extracting(UserDataExportData.ConversationSnapshot::conversationId)
                .containsExactly(convA);
        assertThat(userDataExportRepository.findConversations(TENANT_A, USER_A).get(0).messages())
                .extracting(UserDataExportData.MessageSnapshot::content)
                .containsExactly("A 的提问");

        assertThat(userDataExportRepository.findUser(TENANT_B, USER_A)).isEmpty();
        assertThat(userDataExportRepository.findRoles(TENANT_B, USER_A)).isEmpty();
        assertThat(userDataExportRepository.findQuota(TENANT_B, USER_A)).isEmpty();
        assertThat(userDataExportRepository.findDocuments(TENANT_B, USER_A)).isEmpty();
        assertThat(userDataExportRepository.findConversations(TENANT_B, USER_A)).isEmpty();

        // 用量聚合：各租户独立计数；B 查 A 的 userId 得 0。
        assertThat(aiUsageRepository.totals(TENANT_A, NOW.minusSeconds(60), NOW.plusSeconds(60)))
                .extracting(total -> total.questions(), total -> total.tokens())
                .containsExactly(1L, 100L);
        assertThat(aiUsageRepository.totals(TENANT_B, NOW.minusSeconds(60), NOW.plusSeconds(60)))
                .extracting(total -> total.questions(), total -> total.tokens())
                .containsExactly(1L, 200L);
        assertThat(aiUsageRepository.topUsers(TENANT_A, NOW.minusSeconds(60), NOW.plusSeconds(60), 10))
                .extracting(user -> user.username())
                .containsExactly("alice");
        assertThat(aiUsageRepository.topUsers(TENANT_B, NOW.minusSeconds(60), NOW.plusSeconds(60), 10))
                .extracting(user -> user.username())
                .containsExactly("bob");
        assertThat(aiUsageRepository.totalsForUser(
                TENANT_B, USER_A, NOW.minusSeconds(60), NOW.plusSeconds(60)).questions()).isZero();

        // 审计查询：租户谓词先于 userId/eventType 过滤。
        List<AuditEventItem> auditA = auditQueryRepository.findPage(
                TENANT_A, new AuditQueryFilter(null, null, null, null, null), null, null, 10);
        assertThat(auditA).extracting(AuditEventItem::eventType).containsExactly("ASK_COMPLETED");
        List<AuditEventItem> auditB = auditQueryRepository.findPage(
                TENANT_B, new AuditQueryFilter(null, null, null, null, null), null, null, 10);
        assertThat(auditB).extracting(AuditEventItem::eventType).containsExactly("ASK_FAILED");
        assertThat(auditQueryRepository.findPage(
                TENANT_B, new AuditQueryFilter(null, USER_A, "ASK_COMPLETED", null, null), null, null, 10))
                .isEmpty();
    }

    private static void applyMigrations(String url) throws SQLException, IOException {
        Path repoRoot = findRepoRoot();
        Path migrationDir = repoRoot.resolve("backend-java/document-service/src/main/resources/db/migration");
        List<Path> scripts;
        try (var stream = Files.list(migrationDir)) {
            scripts = stream
                    .filter(path -> path.getFileName().toString().matches("V\\d+__.*\\.sql"))
                    .sorted(Comparator.comparingInt(CrossTenantIsolationOnRealMysqlTest::versionOf))
                    .toList();
        }
        assertThat(scripts).as("必须找到全量 Flyway 迁移脚本").hasSizeGreaterThanOrEqualTo(18);
        try (Connection connection = DriverManager.getConnection(url, USER, PASSWORD)) {
            for (Path script : scripts) {
                ScriptUtils.executeSqlScript(connection, new FileSystemResource(script));
            }
        }
    }

    private static int versionOf(Path path) {
        Matcher matcher = Pattern.compile("^V(\\d+)__").matcher(path.getFileName().toString());
        if (!matcher.find()) {
            throw new IllegalArgumentException("unexpected migration name: " + path);
        }
        return Integer.parseInt(matcher.group(1));
    }

    private static Path findRepoRoot() {
        Path directory = Path.of("").toAbsolutePath();
        while (directory != null) {
            if (Files.isRegularFile(directory.resolve("docs/02-design/storage.md"))) {
                return directory;
            }
            directory = directory.getParent();
        }
        throw new IllegalStateException("DocQA repo root not found");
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

    private static void insertRole(UUID tenantId, UUID userId, String role) {
        jdbc.update(
                "INSERT INTO app_user_role (tenant_id, user_id, role) VALUES (?, ?, ?)",
                tenantId.toString(), userId.toString(), role);
    }

    private static void insertDocument(UUID documentId, UUID tenantId, UUID userId, String md5) {
        jdbc.update("""
                        INSERT INTO document (tenant_id, id, user_id, file_name, content_type, size_bytes, md5, object_key)
                        VALUES (?, ?, ?, 'file.pdf', 'application/pdf', 1024, ?, ?)
                        """,
                tenantId.toString(), documentId.toString(), userId.toString(), md5,
                "objects/" + documentId);
    }

    private static void insertTag(UUID tagId, UUID tenantId, UUID userId, String name) {
        jdbc.update("""
                        INSERT INTO document_tag (tenant_id, id, user_id, name, normalized_name)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                tenantId.toString(), tagId.toString(), userId.toString(), name, name);
    }

    private static void insertTagLink(UUID tenantId, UUID documentId, UUID tagId) {
        jdbc.update(
                "INSERT INTO document_tag_link (tenant_id, document_id, tag_id) VALUES (?, ?, ?)",
                tenantId.toString(), documentId.toString(), tagId.toString());
    }

    private static void insertConversation(UUID conversationId, UUID tenantId, UUID userId, String title) {
        jdbc.update("""
                        INSERT INTO conversation (tenant_id, id, user_id, title, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                tenantId.toString(), conversationId.toString(), userId.toString(), title,
                java.sql.Timestamp.from(NOW), java.sql.Timestamp.from(NOW));
    }

    private static void insertMessage(
            UUID messageId, UUID tenantId, UUID conversationId, String content, String requestId) {
        jdbc.update("""
                        INSERT INTO message (
                            tenant_id, id, conversation_id, role, content, token_count,
                            client_request_id, created_at
                        ) VALUES (?, ?, ?, 'USER', ?, 3, ?, ?)
                        """,
                tenantId.toString(), messageId.toString(), conversationId.toString(), content, requestId,
                java.sql.Timestamp.from(NOW));
    }

    private static void insertQuota(
            UUID tenantId, UUID userId, long questionLimit, long tokenLimit, UUID updatedBy) {
        jdbc.update("""
                        INSERT INTO ai_quota (
                            tenant_id, user_id, daily_question_limit, daily_token_limit, updated_at, updated_by
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                tenantId.toString(), userId.toString(), questionLimit, tokenLimit,
                java.sql.Timestamp.from(NOW), updatedBy.toString());
    }

    private static void insertExecution(
            UUID tenantId, UUID userId, UUID conversationId, String status, int tokens, Instant startedAt) {
        jdbc.update("""
                        INSERT INTO agent_execution (
                            tenant_id, id, trace_id, user_id, conversation_id, status, budget_status,
                            token_budget, token_used, tool_calls_made, rounds_used, cache_hit,
                            latency_ms, audit_outbox, started_at, finished_at, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'OK', 8000, ?, 0, 1, FALSE, 50, '[]', ?, ?, ?)
                        """,
                tenantId.toString(),
                UUID.randomUUID().toString(),
                UUID.randomUUID().toString().replace("-", ""),
                userId.toString(),
                conversationId.toString(),
                status,
                tokens,
                java.sql.Timestamp.from(startedAt),
                java.sql.Timestamp.from(startedAt.plusSeconds(1)),
                java.sql.Timestamp.from(startedAt));
    }

    private static void insertAudit(
            UUID tenantId, UUID userId, String traceId, String eventType, Instant occurredAt) {
        jdbc.update("""
                        INSERT INTO audit_event (
                            tenant_id, id, trace_id, user_id, event_type, agent_name, source, severity,
                            payload_redacted, occurred_at, ingested_at
                        ) VALUES (?, ?, ?, ?, ?, 'agent-gateway', 'JAVA', 'INFO', '{}', ?, ?)
                        """,
                tenantId.toString(),
                UUID.randomUUID().toString(),
                traceId,
                userId.toString(),
                eventType,
                java.sql.Timestamp.from(occurredAt),
                java.sql.Timestamp.from(occurredAt));
    }

    private static void cleanAllTables() {
        for (String table : List.of(
                "message",
                "conversation",
                "tool_approval",
                "agent_execution",
                "audit_event",
                "ai_quota",
                "model_connection",
                "document_tag_link",
                "document_tag",
                "chunk",
                "document",
                "invite_code",
                "refresh_token",
                "app_user_role",
                "app_user",
                "tenant")) {
            jdbc.update("DELETE FROM `" + table + "`");
        }
    }

    private static String jdbcUrl() {
        return "jdbc:mysql://" + mysql.getHost() + ":" + mysql.getMappedPort(3306)
                + "/" + DATABASE + "?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC";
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