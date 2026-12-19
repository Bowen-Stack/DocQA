package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import com.docqa.user.config.AuthProperties;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.InviteGrant;
import com.docqa.user.domain.NewUser;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import com.docqa.user.repository.JdbcAuditEventRepository;
import com.docqa.user.repository.JdbcInviteCodeRepository;
import com.docqa.user.repository.JdbcTenantRepository;
import com.docqa.user.repository.JdbcUserRepository;
import com.docqa.user.support.Fingerprints;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.transaction.support.TransactionTemplate;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.MySQLContainer;

/**
 * 邀请码注册的事务性必须在真实 MySQL 上验证：内存仓储绕过事务代理，
 * 发现不了「名额已扣减、建号却失败但扣减没有回滚」这一类缺陷。
 */
class InviteRegistrationOnRealMysqlTest {

    static {
        if (System.getProperty("api.version") == null && System.getenv("API_VERSION") == null) {
            System.setProperty("api.version", "1.44");
        }
    }

    private static final String MYSQL_IMAGE = "mysql:8.4";
    private static final String DATABASE = "docqa_invite";
    private static final String USER = "tester";
    private static final String PASSWORD = "test-password";
    private static final UUID TENANT_ID = TenantContext.DEFAULT_TENANT_ID;
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID INVITE_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f1");
    private static final String RAW_CODE = "INV-abcdefghijklmnopqrstuvwxyz012345";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private static MySQLContainer<?> mysql;
    private static JdbcTemplate jdbc;
    private static JdbcInviteCodeRepository inviteCodeRepository;
    private static JdbcUserRepository userRepository;
    private static JdbcAuditEventRepository auditEventRepository;
    private static InviteRegistrationService service;

    @BeforeAll
    static void startMysql() throws SQLException {
        Assumptions.assumeTrue(integrationEnabled(), "未检测到可用 Docker/Mysql，跳过真库邀请码事务测试");
        mysql = new MySQLContainer<>(MYSQL_IMAGE)
                .withDatabaseName(DATABASE)
                .withUsername(USER)
                .withPassword(PASSWORD)
                .withEnv("MYSQL_ROOT_HOST", "%");
        mysql.start();
        String url = "jdbc:mysql://" + mysql.getHost() + ":" + mysql.getMappedPort(3306)
                + "/" + DATABASE + "?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC";
        DriverManagerDataSource dataSource = new DriverManagerDataSource();
        dataSource.setDriverClassName("com.mysql.cj.jdbc.Driver");
        dataSource.setUrl(url);
        dataSource.setUsername(USER);
        dataSource.setPassword(PASSWORD);
        jdbc = new JdbcTemplate(dataSource);
        createSchema();
        jdbc.update("""
                INSERT INTO tenant (id, slug, name, tier, isolation, status)
                VALUES (?, 'default', 'Default', 'FREE', 'SHARED', 'ACTIVE')
                """, TENANT_ID.toString());

        inviteCodeRepository = new JdbcInviteCodeRepository(jdbc);
        userRepository = new JdbcUserRepository(jdbc);
        auditEventRepository = new JdbcAuditEventRepository(jdbc, new ObjectMapper());
        AuthProperties authProperties = new AuthProperties();
        authProperties.setRegistrationAllowedSlugs(Set.of("default"));
        TransactionTemplate transactions = new TransactionTemplate(new DataSourceTransactionManager(dataSource));
        service = new InviteRegistrationService(
                inviteCodeRepository,
                userRepository,
                auditEventRepository,
                new TenantResolver(new JdbcTenantRepository(jdbc), authProperties),
                new BCryptPasswordEncoder(4),
                Clock.fixed(NOW, ZoneOffset.UTC),
                transactions);
    }

    @AfterAll
    static void stopMysql() {
        if (mysql != null) {
            mysql.stop();
        }
    }

    @BeforeEach
    void cleanData() {
        jdbc.update("DELETE FROM audit_event");
        jdbc.update("DELETE FROM app_user_role");
        jdbc.update("DELETE FROM refresh_token");
        jdbc.update("DELETE FROM invite_code");
        jdbc.update("DELETE FROM app_user");
    }

    @Test
    @DisplayName("有效邀请码：名额扣减、账号、角色与使用审计在同一事务提交")
    void validInviteCommitsConsumeUserRoleAndAuditTogether() {
        seedInvite(UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);

        InviteGrant grant = service.register(RAW_CODE, "zhang.wei", "correct-horse-9", TENANT_ID);

        assertThat(grant.tenantId()).isEqualTo(TENANT_ID);
        assertThat(jdbc.queryForObject(
                "SELECT used_count FROM invite_code WHERE id = ?", Integer.class, INVITE_ID.toString()))
                .isEqualTo(1);
        assertThat(jdbc.queryForObject(
                "SELECT COUNT(*) FROM app_user WHERE tenant_id = ? AND username = ?",
                Long.class, TENANT_ID.toString(), "zhang.wei"))
                .isEqualTo(1);
        assertThat(jdbc.queryForList(
                "SELECT role FROM app_user_role WHERE tenant_id = ? AND user_id = ? ORDER BY role",
                String.class, TENANT_ID.toString(), grant.userId().toString()))
                .containsExactly("USER");
        assertThat(jdbc.queryForObject(
                "SELECT COUNT(*) FROM audit_event WHERE tenant_id = ? AND user_id = ? AND event_type = ?",
                Long.class, TENANT_ID.toString(), grant.userId().toString(), InviteRegistrationService.EVENT_USED))
                .isEqualTo(1);
        String payload = jdbc.queryForObject(
                "SELECT CAST(payload_redacted AS CHAR) FROM audit_event WHERE event_type = ?",
                String.class, InviteRegistrationService.EVENT_USED);
        assertThat(payload).contains(INVITE_ID.toString()).doesNotContain(RAW_CODE);
    }

    @Test
    @DisplayName("建号失败时名额扣减随事务回滚，不会白白消耗")
    void failedUserCreationRollsBackTheConsumedUse() {
        seedInvite(UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);
        userRepository.insert(
                TENANT_ID,
                new NewUser(UUID.randomUUID(), "taken", "$2a$04$" + "x".repeat(53), UserStatus.ACTIVE, NOW),
                Set.of(UserRole.USER));

        assertThatThrownBy(() -> service.register(RAW_CODE, "taken", "correct-horse-9", TENANT_ID))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_CONFLICT_001));

        assertThat(jdbc.queryForObject(
                "SELECT used_count FROM invite_code WHERE id = ?", Integer.class, INVITE_ID.toString()))
                .isZero();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM app_user", Long.class)).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM audit_event", Long.class)).isZero();
    }

    @Test
    @DisplayName("并发抢最后一个名额时只有一个事务成功，其余按邀请码无效拒绝")
    void concurrentRedemptionOnRealMysqlHasSingleWinner() throws Exception {
        seedInvite(UserRole.USER, 1, 0, NOW.plus(Duration.ofHours(1)), false);
        int threads = 4;
        java.util.concurrent.ExecutorService pool = java.util.concurrent.Executors.newFixedThreadPool(threads);
        java.util.concurrent.CountDownLatch ready = new java.util.concurrent.CountDownLatch(threads);
        java.util.concurrent.CountDownLatch start = new java.util.concurrent.CountDownLatch(1);
        java.util.List<java.util.concurrent.Future<Boolean>> futures = new java.util.ArrayList<>();
        for (int i = 0; i < threads; i++) {
            String username = "race.user" + i;
            futures.add(pool.submit(() -> {
                ready.countDown();
                start.await(5, java.util.concurrent.TimeUnit.SECONDS);
                try {
                    service.register(RAW_CODE, username, "correct-horse-9", TENANT_ID);
                    return true;
                } catch (BusinessException ex) {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_INVITE_001);
                    return false;
                }
            }));
        }
        assertThat(ready.await(5, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
        start.countDown();
        int successes = 0;
        for (java.util.concurrent.Future<Boolean> future : futures) {
            if (future.get(20, java.util.concurrent.TimeUnit.SECONDS)) {
                successes++;
            }
        }
        pool.shutdownNow();

        assertThat(successes).isEqualTo(1);
        assertThat(jdbc.queryForObject(
                "SELECT used_count FROM invite_code WHERE id = ?", Integer.class, INVITE_ID.toString()))
                .isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM app_user", Long.class)).isEqualTo(1);
    }

    private static void seedInvite(UserRole role, int maxUses, int usedCount, Instant expiresAt, boolean revoked) {
        InviteCodeRow row = new InviteCodeRow(
                INVITE_ID,
                TENANT_ID,
                Fingerprints.sha256(RAW_CODE),
                RAW_CODE.substring(0, 12),
                role,
                maxUses,
                usedCount,
                expiresAt,
                ADMIN_ID,
                revoked,
                revoked ? NOW.minusSeconds(10) : null,
                revoked ? ADMIN_ID : null,
                NOW.minusSeconds(20));
        inviteCodeRepository.insert(TENANT_ID, row);
    }

    private static void createSchema() {
        jdbc.execute("""
                CREATE TABLE tenant (
                  id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  slug VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  name VARCHAR(120) NOT NULL,
                  tier VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  isolation VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'ACTIVE',
                  owner_user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
                  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (id),
                  UNIQUE KEY uk_tenant_slug (slug)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        jdbc.execute("""
                CREATE TABLE app_user (
                  id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  tenant_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  username VARCHAR(32) CHARACTER SET ascii COLLATE ascii_general_ci NOT NULL,
                  password_hash CHAR(60) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'ACTIVE',
                  last_login_at DATETIME(3) NULL,
                  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (id),
                  UNIQUE KEY uk_app_user_tenant_username (tenant_id, username),
                  UNIQUE KEY uk_app_user_tenant_id (tenant_id, id),
                  CONSTRAINT chk_app_user_status CHECK (status IN ('ACTIVE', 'DISABLED')),
                  CONSTRAINT chk_app_user_hash_length CHECK (CHAR_LENGTH(password_hash) = 60)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        jdbc.execute("""
                CREATE TABLE app_user_role (
                  user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  tenant_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  role VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (user_id, role),
                  CONSTRAINT chk_app_user_role CHECK (role IN ('USER', 'ADMIN')),
                  CONSTRAINT fk_app_user_role_tenant_user FOREIGN KEY (tenant_id, user_id)
                    REFERENCES app_user (tenant_id, id) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        jdbc.execute("""
                CREATE TABLE invite_code (
                  id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  tenant_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  code_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  code_prefix CHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  role VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  max_uses INT UNSIGNED NOT NULL,
                  used_count INT UNSIGNED NOT NULL DEFAULT 0,
                  expires_at DATETIME(3) NOT NULL,
                  created_by CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  revoked BOOLEAN NOT NULL DEFAULT FALSE,
                  revoked_at DATETIME(3) NULL,
                  revoked_by CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
                  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (id),
                  UNIQUE KEY uk_invite_code_hash (code_hash),
                  KEY idx_invite_code_tenant_created (tenant_id, created_at, id),
                  CONSTRAINT fk_invite_code_tenant FOREIGN KEY (tenant_id)
                    REFERENCES tenant (id) ON DELETE CASCADE,
                  CONSTRAINT chk_invite_code_role CHECK (role IN ('USER', 'ADMIN')),
                  CONSTRAINT chk_invite_code_uses CHECK (
                    max_uses >= 1 AND max_uses <= 1000 AND used_count <= max_uses
                  ),
                  CONSTRAINT chk_invite_code_revoked CHECK (
                    (revoked = 0 AND revoked_at IS NULL AND revoked_by IS NULL)
                    OR (revoked = 1 AND revoked_at IS NOT NULL AND revoked_by IS NOT NULL)
                  )
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        jdbc.execute("""
                CREATE TABLE audit_event (
                  id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  tenant_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  trace_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  event_type VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  agent_name VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
                  source VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  severity VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'INFO',
                  payload_redacted JSON NOT NULL,
                  occurred_at DATETIME(3) NOT NULL,
                  ingested_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (id),
                  KEY idx_audit_tenant_user (tenant_id, user_id, occurred_at, id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        jdbc.execute("""
                CREATE TABLE refresh_token (
                  id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  tenant_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  family_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  token_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                  status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'ACTIVE',
                  expires_at DATETIME(3) NOT NULL,
                  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
                  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
                  PRIMARY KEY (id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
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