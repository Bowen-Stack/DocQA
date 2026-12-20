package com.docqa.agentgateway.repository;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.agentgateway.domain.DocumentRecord;
import com.docqa.agentgateway.dto.ConversationListRow;
import com.docqa.agentgateway.dto.StoredMessage;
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
 * agent-gateway 跨租户隔离真库集成测试（不启动完整应用栈）。
 *
 * <p>用项目既有的 MySQL Testcontainers 基础设施，直接执行 document-service 发布的全量
 * Flyway 迁移文件得到与生产同形的 tenant 化 schema，再驱动网关自己的真实 Jdbc 仓储：
 * 文档范围（{@link JdbcDocumentScopeRepository}）、会话与问答历史
 * （{@link JdbcConversationRepository} / {@link JdbcMessageRepository}）、管理面的模型连接、
 * 工具审批与 AI 配额（{@link JdbcModelConnectionRepository} / {@link JdbcToolApprovalRepository} /
 * {@link JdbcAiQuotaRepository}）。验证一个租户既读不到另一个租户的数据，跨租户写操作也全部 0 命中。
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
    private static final String DATABASE = "docqa_gateway_isolation";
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

    private JdbcDocumentScopeRepository documentScopeRepository;
    private JdbcConversationRepository conversationRepository;
    private JdbcMessageRepository messageRepository;
    private JdbcModelConnectionRepository modelConnectionRepository;
    private JdbcToolApprovalRepository toolApprovalRepository;
    private JdbcAiQuotaRepository aiQuotaRepository;

    @BeforeAll
    static void startMysql() throws SQLException, IOException {
        Assumptions.assumeTrue(integrationEnabled(),
                "未检测到可用 Docker/Mysql，跳过网关闭包真库集成测试（显式关闭请设 DOCQA_DB_IT=off）");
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
        ObjectMapper objectMapper = new ObjectMapper().findAndRegisterModules();
        documentScopeRepository = new JdbcDocumentScopeRepository(jdbc);
        conversationRepository = new JdbcConversationRepository(jdbc, objectMapper);
        messageRepository = new JdbcMessageRepository(jdbc);
        modelConnectionRepository = new JdbcModelConnectionRepository(jdbc);
        toolApprovalRepository = new JdbcToolApprovalRepository(jdbc, objectMapper);
        aiQuotaRepository = new JdbcAiQuotaRepository(jdbc);
    }

    @Test
    @DisplayName("文档范围：租户 B 拿不到租户 A 的文档记录")
    void documentScopeIsTenantScoped() {
        UUID docA = UUID.fromString("d0000000-0000-0000-0000-000000000001");
        insertDocument(docA, TENANT_A, USER_A, "a".repeat(32));

        assertThat(documentScopeRepository.findByUserAndIds(TENANT_A, USER_A, List.of(docA)))
                .extracting(DocumentRecord::id)
                .containsExactly(docA);
        assertThat(documentScopeRepository.findByUserAndIds(TENANT_B, USER_A, List.of(docA))).isEmpty();
        assertThat(documentScopeRepository.findByUserAndIds(TENANT_B, USER_B, List.of(docA))).isEmpty();
        assertThat(documentScopeRepository.findByUserAndIds(TENANT_A, USER_B, List.of(docA))).isEmpty();
    }

    @Test
    @DisplayName("会话与问答历史：租户 B 读不到 A 的会话/消息，跨租户删除与软删均为 0 行")
    void conversationAndMessageReadsAreTenantScoped() {
        UUID convA = UUID.fromString("c0000000-0000-0000-0000-000000000001");
        UUID msgA = UUID.fromString("e0000000-0000-0000-0000-000000000001");
        UUID convB = UUID.fromString("c0000000-0000-0000-0000-000000000002");
        UUID msgB = UUID.fromString("e0000000-0000-0000-0000-000000000002");
        assertThat(conversationRepository.createOwned(
                TENANT_A, convA, USER_A, "租户A会话", List.of(), NOW)).isTrue();
        assertThat(conversationRepository.createOwned(
                TENANT_B, convB, USER_B, "租户B会话", List.of(), NOW)).isTrue();
        messageRepository.insert(
                TENANT_A, msgA, convA, "USER", "A 的问题", 4, "req-a", "a".repeat(32), null, NOW);
        messageRepository.insert(
                TENANT_B, msgB, convB, "USER", "B 的问题", 4, "req-b", "b".repeat(32), null, NOW);

        assertThat(conversationRepository.existsById(TENANT_A, convA)).isTrue();
        assertThat(conversationRepository.existsByIdAndUser(TENANT_A, convA, USER_A)).isTrue();
        assertThat(conversationRepository.findUserPage(TENANT_A, USER_A, null, null, false, 20))
                .extracting(ConversationListRow::id)
                .containsExactly(convA);
        assertThat(messageRepository.findRecent(TENANT_A, convA, 10))
                .extracting(StoredMessage::content)
                .containsExactly("A 的问题");
        assertThat(messageRepository.findPage(TENANT_A, convA, null, null, 10))
                .extracting(row -> row.id())
                .containsExactly(msgA);
        assertThat(messageRepository.findUserByClientRequestId(TENANT_A, convA, "req-a")).isPresent();

        assertThat(conversationRepository.existsById(TENANT_B, convA)).isFalse();
        assertThat(conversationRepository.existsByIdAndUser(TENANT_B, convA, USER_A)).isFalse();
        assertThat(conversationRepository.existsByIdAndUser(TENANT_B, convA, USER_B)).isFalse();
        assertThat(conversationRepository.findUserPage(TENANT_B, USER_B, null, null, false, 20))
                .extracting(ConversationListRow::id)
                .containsExactly(convB)
                .doesNotContain(convA);
        assertThat(messageRepository.findRecent(TENANT_B, convA, 10)).isEmpty();
        assertThat(messageRepository.findPage(TENANT_B, convA, null, null, 10)).isEmpty();
        assertThat(messageRepository.findUserByClientRequestId(TENANT_B, convA, "req-a")).isEmpty();
        assertThat(messageRepository.findAssistantByClientRequestId(TENANT_B, convA, "req-a")).isEmpty();

        conversationRepository.touch(TENANT_B, convA, NOW.plusSeconds(60));
        assertThat(conversationRepository.softDelete(TENANT_B, convA, USER_A, NOW)).isZero();
        assertThat(conversationRepository.softDeleteWithMessages(TENANT_B, convA, USER_B, NOW)).isZero();
        assertThat(conversationRepository.deleteAllByUser(TENANT_B, USER_A)).isZero();
        assertThat(messageRepository.deleteById(TENANT_B, convA, msgA)).isZero();
        assertThat(conversationRepository.findUserPage(TENANT_A, USER_A, null, null, false, 20))
                .hasSize(1);
        assertThat(messageRepository.findRecent(TENANT_A, convA, 10)).hasSize(1);
    }

    @Test
    @DisplayName("管理面仓储：模型连接、工具审批、AI 配额的管理操作全部按租户隔离")
    void adminRepositoriesCannotCrossTenants() {
        UUID convA = UUID.fromString("c0000000-0000-0000-0000-000000000011");
        conversationRepository.createOwned(TENANT_A, convA, USER_A, "A", List.of(), NOW);

        UUID connA = UUID.fromString("f0000000-0000-0000-0000-000000000001");
        modelConnectionRepository.upsert(
                TENANT_A, connA, "主连接", "deepseek", "https://api.example.com/v1", "model-a",
                true, ADMIN_A, NOW);
        modelConnectionRepository.markActive(TENANT_A, connA, ADMIN_A, NOW);

        assertThat(modelConnectionRepository.findAll(TENANT_A))
                .extracting(ModelConnectionRow::id)
                .containsExactly(connA);
        assertThat(modelConnectionRepository.findActive(TENANT_A)).isPresent();
        assertThat(modelConnectionRepository.findAll(TENANT_B)).isEmpty();
        assertThat(modelConnectionRepository.findById(TENANT_B, connA)).isEmpty();
        assertThat(modelConnectionRepository.findByName(TENANT_B, "主连接")).isEmpty();
        assertThat(modelConnectionRepository.findActive(TENANT_B)).isEmpty();
        assertThat(modelConnectionRepository.count(TENANT_B)).isZero();

        modelConnectionRepository.deactivate(TENANT_B, connA, ADMIN_B, NOW);
        modelConnectionRepository.clearActive(TENANT_B, ADMIN_B, NOW);
        modelConnectionRepository.updateCredential(
                TENANT_B, connA, new byte[] {1, 2, 3}, "key-00000000", ADMIN_B, NOW);
        modelConnectionRepository.updateProbeStatus(TENANT_B, connA, "FAILED", NOW, NOW);
        modelConnectionRepository.delete(TENANT_B, connA);
        ModelConnectionRow untouched = modelConnectionRepository.findById(TENANT_A, connA).orElseThrow();
        assertThat(untouched.active()).isTrue();
        assertThat(untouched.hasCredential()).isFalse();
        assertThat(untouched.probeStatus()).isEqualTo("UNKNOWN");

        UUID approvalA = UUID.fromString("a0000000-0000-0000-0000-000000000001");
        String questionHash = "9".repeat(64);
        toolApprovalRepository.insert(new ToolApprovalRow(
                approvalA, TENANT_A, convA, USER_A, "c".repeat(32), questionHash, "计算 1+1",
                List.of(), "calculator", "1+1", "PENDING", null, null, NOW, NOW));

        assertThat(toolApprovalRepository.findById(TENANT_A, approvalA)).isPresent();
        assertThat(toolApprovalRepository.findLatestPending(
                TENANT_A, convA, questionHash, USER_A)).isPresent();
        assertThat(toolApprovalRepository.findPage(TENANT_A, "PENDING", 10))
                .extracting(ToolApprovalRow::id)
                .containsExactly(approvalA);

        assertThat(toolApprovalRepository.findById(TENANT_B, approvalA)).isEmpty();
        assertThat(toolApprovalRepository.findLatestPending(
                TENANT_B, convA, questionHash, USER_A)).isEmpty();
        assertThat(toolApprovalRepository.findPage(TENANT_B, "PENDING", 10)).isEmpty();
        assertThat(toolApprovalRepository.decide(TENANT_B, approvalA, ADMIN_B, "APPROVED", NOW)).isZero();
        assertThat(toolApprovalRepository.markConsumed(TENANT_B, approvalA, NOW)).isZero();
        assertThat(toolApprovalRepository.findById(TENANT_A, approvalA)).get()
                .extracting(ToolApprovalRow::status)
                .isEqualTo("PENDING");

        assertThat(toolApprovalRepository.decide(TENANT_A, approvalA, ADMIN_A, "APPROVED", NOW)).isEqualTo(1);
        assertThat(toolApprovalRepository.findApproved(TENANT_A, convA, questionHash, USER_A)).isPresent();
        assertThat(toolApprovalRepository.findApproved(TENANT_B, convA, questionHash, USER_A)).isEmpty();
        assertThat(toolApprovalRepository.markConsumed(TENANT_A, approvalA, NOW)).isEqualTo(1);

        aiQuotaRepository.upsert(TENANT_A, USER_A, 50L, 5000L, ADMIN_A, NOW);
        assertThat(aiQuotaRepository.findUsername(TENANT_A, USER_A)).contains("alice");
        assertThat(aiQuotaRepository.findByUserId(TENANT_A, USER_A)).isPresent();
        assertThat(aiQuotaRepository.findPage(TENANT_A, null, null, 10))
                .extracting(quota -> quota.userId())
                .containsExactly(USER_A);

        assertThat(aiQuotaRepository.findUsername(TENANT_B, USER_A)).isEmpty();
        assertThat(aiQuotaRepository.findByUserId(TENANT_B, USER_A)).isEmpty();
        assertThat(aiQuotaRepository.findPage(TENANT_B, null, null, 10)).isEmpty();
        aiQuotaRepository.delete(TENANT_B, USER_A);
        assertThat(aiQuotaRepository.findByUserId(TENANT_A, USER_A)).isPresent();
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

    private static void insertDocument(UUID documentId, UUID tenantId, UUID userId, String md5) {
        jdbc.update("""
                        INSERT INTO document (tenant_id, id, user_id, file_name, content_type, size_bytes, md5, object_key)
                        VALUES (?, ?, ?, 'a.pdf', 'application/pdf', 1024, ?, ?)
                        """,
                tenantId.toString(), documentId.toString(), userId.toString(), md5,
                "objects/" + documentId);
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