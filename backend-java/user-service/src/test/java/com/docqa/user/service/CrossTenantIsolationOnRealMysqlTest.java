package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.user.domain.AppUserRow;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import com.docqa.user.repository.JdbcInviteCodeRepository;
import com.docqa.user.repository.JdbcRoleRepository;
import com.docqa.user.repository.JdbcUserRepository;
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
 * 用户域跨租户隔离的真库集成测试（不启动完整应用栈）。
 *
 * <p>复用 user-service 既有的 Testcontainers MySQL 基础设施，但不再手抄单表 DDL：
 * 直接执行 document-service 发布的全量 Flyway 迁移文件，得到与生产同形的 tenant 化 schema，
 * 再驱动 {@link JdbcUserRepository} / {@link JdbcRoleRepository} / {@link JdbcInviteCodeRepository}
 * 验证用户、角色、邀请码在真实 MySQL 上的租户谓词与唯一键作用域（同 username 可在不同租户各有一行，
 * 但任一租户不能读到/改动/吊销另一租户的数据）。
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
    private static final String DATABASE = "docqa_user_isolation";
    private static final String USER = "tester";
    private static final String PASSWORD = "test-password";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private static final UUID TENANT_A = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID TENANT_B = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final UUID USER_A = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
    private static final UUID USER_B = UUID.fromString("bbbbbbbb-0000-0000-0000-000000000001");
    private static final UUID ADMIN_A = UUID.fromString("aaaaaaaa-0000-0000-0000-0000000000a1");
    private static final UUID ADMIN_B = UUID.fromString("bbbbbbbb-0000-0000-0000-0000000000a1");
    private static final UUID INVITE_A = UUID.fromString("f0000000-0000-0000-0000-000000000001");
    private static final String INVITE_HASH = "a".repeat(64);

    private static MySQLContainer<?> mysql;
    private static JdbcTemplate jdbc;

    private JdbcUserRepository userRepository;
    private JdbcRoleRepository roleRepository;
    private JdbcInviteCodeRepository inviteCodeRepository;

    @BeforeAll
    static void startMysql() throws SQLException, IOException {
        Assumptions.assumeTrue(integrationEnabled(),
                "未检测到可用 Docker/Mysql，跳过用户域跨租户真库集成测试（显式关闭请设 DOCQA_DB_IT=off）");
        mysql = new MySQLContainer<>(MYSQL_IMAGE)
                .withDatabaseName(DATABASE)
                .withUsername(USER)
                .withPassword(PASSWORD)
                .withEnv("MYSQL_ROOT_HOST", "%");
        mysql.start();
        String url = jdbcUrl();
        applyMigrations(url);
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
        // 两个租户故意使用相同用户名：username 唯一键已租户化，不能串到另一个租户。
        insertUser(TENANT_A, USER_A, "alice");
        insertUser(TENANT_B, USER_B, "alice");
        insertUser(TENANT_A, ADMIN_A, "admin-a");
        insertUser(TENANT_B, ADMIN_B, "admin-b");
        insertRole(TENANT_A, USER_A, "USER");
        insertRole(TENANT_B, USER_B, "USER");
        insertRole(TENANT_A, ADMIN_A, "ADMIN");
        insertRole(TENANT_B, ADMIN_B, "ADMIN");

        userRepository = new JdbcUserRepository(jdbc);
        roleRepository = new JdbcRoleRepository(jdbc);
        inviteCodeRepository = new JdbcInviteCodeRepository(jdbc);
    }

    @Test
    @DisplayName("用户仓储：租户 B 看不到也改不动 A 的用户，同名用户按租户各自解析")
    void userRepositoryIsolatesTenantsOnRealMysql() {
        List<AppUserRow> pageA = userRepository.findPage(TENANT_A, null, null, null, null, 20);
        assertThat(pageA).extracting(AppUserRow::id).contains(USER_A, ADMIN_A).doesNotContain(USER_B, ADMIN_B);
        List<AppUserRow> pageB = userRepository.findPage(TENANT_B, null, null, null, null, 20);
        assertThat(pageB).extracting(AppUserRow::id).contains(USER_B, ADMIN_B).doesNotContain(USER_A, ADMIN_A);

        assertThat(userRepository.findById(TENANT_A, USER_A)).isPresent();
        assertThat(userRepository.findById(TENANT_B, USER_A)).isEmpty();
        assertThat(userRepository.findCredentialsByUsername(TENANT_B, "alice"))
                .get().extracting(credentials -> credentials.id()).isEqualTo(USER_B);
        assertThat(userRepository.findCredentialsByUsername(TENANT_A, "alice"))
                .get().extracting(credentials -> credentials.id()).isEqualTo(USER_A);
        assertThat(userRepository.findCredentialsById(TENANT_B, USER_A)).isEmpty();
        assertThat(userRepository.existsByUsername(TENANT_B, "admin-a")).isFalse();

        assertThat(userRepository.updateStatus(TENANT_B, USER_A, UserStatus.DISABLED, NOW)).isZero();
        assertThat(userRepository.updatePasswordHash(TENANT_B, USER_A, "$2a$10$" + "x".repeat(53), NOW)).isZero();
        assertThat(userRepository.touchLastLogin(TENANT_B, USER_A, NOW)).isZero();
        assertThat(userRepository.deleteById(TENANT_B, USER_A)).isZero();
        assertThat(userRepository.findById(TENANT_A, USER_A)).isPresent();
        assertThat(userRepository.findById(TENANT_A, USER_A)).get()
                .extracting(AppUserRow::status)
                .isEqualTo(UserStatus.ACTIVE);

        // 统计同租户其它管理员：B 只有一个管理员，A 的 admin-a 不应被算进来。
        assertThat(userRepository.countOtherActiveAdmins(TENANT_B, ADMIN_B)).isZero();
        assertThat(userRepository.countOtherActiveAdmins(TENANT_A, ADMIN_A)).isZero();
        assertThat(userRepository.countOtherActiveAdmins(TENANT_B, USER_A)).isEqualTo(1);
    }

    @Test
    @DisplayName("角色仓储：跨租户读取角色为空，租户内角色完整可见")
    void roleRepositoryIsolatesTenantsOnRealMysql() {
        assertThat(roleRepository.findRoles(TENANT_A, USER_A)).containsExactly(UserRole.USER);
        assertThat(roleRepository.findRoles(TENANT_B, USER_A)).isEmpty();
        assertThat(roleRepository.findRoles(TENANT_B, USER_B)).containsExactly(UserRole.USER);
        assertThat(roleRepository.findRolesByUserIds(TENANT_B, List.of(USER_A, USER_B)))
                .containsOnlyKeys(USER_B);
        assertThat(roleRepository.findRolesByUserIds(TENANT_A, List.of(USER_A, USER_B)))
                .containsOnlyKeys(USER_A);
    }

    @Test
    @DisplayName("邀请码仓储：B 不能查询、消费或吊销 A 的邀请码，A 自身操作照常生效")
    void inviteCodeRepositoryIsolatesTenantsOnRealMysql() {
        inviteCodeRepository.insert(TENANT_A, new InviteCodeRow(
                INVITE_A, TENANT_A, INVITE_HASH, "INV-aaaaaaaa", UserRole.USER, 1, 0,
                NOW.plusSeconds(3600), ADMIN_A, false, null, null, NOW));

        assertThat(inviteCodeRepository.findById(TENANT_A, INVITE_A)).isPresent();
        assertThat(inviteCodeRepository.findById(TENANT_B, INVITE_A)).isEmpty();
        assertThat(inviteCodeRepository.findPage(TENANT_B, null, null, 10)).isEmpty();
        assertThat(inviteCodeRepository.findPage(TENANT_A, null, null, 10))
                .extracting(InviteCodeRow::id)
                .containsExactly(INVITE_A);

        // 控制面按摘要定位是注册路径的有意行为：摘要本身就是凭证作用域，返回真实归属租户。
        assertThat(inviteCodeRepository.findByHash(INVITE_HASH))
                .get().extracting(InviteCodeRow::tenantId).isEqualTo(TENANT_A);

        assertThat(inviteCodeRepository.consume(TENANT_B, INVITE_HASH, NOW)).isZero();
        assertThat(inviteCodeRepository.revoke(TENANT_B, INVITE_A, ADMIN_B, NOW)).isZero();
        assertThat(inviteCodeRepository.findById(TENANT_A, INVITE_A)).get()
                .extracting(InviteCodeRow::usedCount, InviteCodeRow::revoked)
                .containsExactly(0, false);

        assertThat(inviteCodeRepository.consume(TENANT_A, INVITE_HASH, NOW)).isEqualTo(1);
        assertThat(inviteCodeRepository.revoke(TENANT_A, INVITE_A, ADMIN_A, NOW)).isEqualTo(1);
        assertThat(inviteCodeRepository.findById(TENANT_A, INVITE_A)).get()
                .extracting(InviteCodeRow::usedCount, InviteCodeRow::revoked)
                .containsExactly(1, true);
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
                        INSERT INTO app_user (tenant_id, id, username, password_hash, status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?)
                        """,
                tenantId.toString(), userId.toString(), username, hash, java.sql.Timestamp.from(NOW),
                java.sql.Timestamp.from(NOW));
    }

    private static void insertRole(UUID tenantId, UUID userId, String role) {
        jdbc.update(
                "INSERT INTO app_user_role (tenant_id, user_id, role, created_at) VALUES (?, ?, ?, ?)",
                tenantId.toString(), userId.toString(), role, java.sql.Timestamp.from(NOW));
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