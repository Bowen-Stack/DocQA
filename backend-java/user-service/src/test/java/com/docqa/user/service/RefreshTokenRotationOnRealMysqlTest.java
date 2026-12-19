package com.docqa.user.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.config.AuthProperties;
import com.docqa.user.domain.RefreshTokenStatus;
import com.docqa.user.repository.JdbcRefreshTokenRepository;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.MySQLContainer;

/**
 * DQ-R3-01 回归：刷新令牌复用检测的回滚陷阱必须在真实 Spring 事务 + 真实 MySQL 上验证。
 *
 * <p>内存仓储测试不经过事务代理，覆盖不到「吊销后抛业务异常导致整事务回滚」的缺陷。
 * 这里用 Spring 的 {@link DataSourceTransactionManager} 驱动 {@link RefreshTokenService}
 * 的真实轮换路径：A 续期得到 B -> 复用 A 被拒 -> B 也必须被拒，且库里该家族全部为 REVOKED。
 */
class RefreshTokenRotationOnRealMysqlTest {

    static {
        if (System.getProperty("api.version") == null && System.getenv("API_VERSION") == null) {
            System.setProperty("api.version", "1.44");
        }
    }

    private static final String MYSQL_IMAGE = "mysql:8.4";
    private static final String DATABASE = "docqa_user";
    private static final String USER = "tester";
    private static final String PASSWORD = "test-password";
    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID USER_ID = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    private static MySQLContainer<?> mysql;
    private static JdbcTemplate jdbc;
    private static JdbcRefreshTokenRepository repository;
    private static RefreshTokenService service;

    @BeforeAll
    static void startMysql() throws SQLException {
        Assumptions.assumeTrue(integrationEnabled(), "未检测到可用 Docker/Mysql，跳过真库刷新令牌测试");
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
                  PRIMARY KEY (id),
                  UNIQUE KEY uk_refresh_token_hash (token_hash),
                  KEY idx_refresh_token_family_status (family_id, status),
                  CONSTRAINT chk_refresh_token_status CHECK (status IN ('ACTIVE', 'USED', 'REVOKED'))
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """);
        repository = new JdbcRefreshTokenRepository(jdbc);
        AuthProperties properties = new AuthProperties();
        properties.setRefreshTtl(Duration.ofDays(14));
        service = new RefreshTokenService(
                repository,
                properties,
                Clock.fixed(NOW, ZoneOffset.UTC),
                new DataSourceTransactionManager(dataSource));
    }

    @AfterAll
    static void stopMysql() {
        if (mysql != null) {
            mysql.stop();
        }
    }

    @Test
    @DisplayName("复用旧令牌被拒后，整组令牌的吊销真正提交，新令牌也不能再续期")
    void reuseDetectionRevokesFamilyOutsideTheRejectedTransaction() {
        RefreshTokenService.IssuedRefreshToken first = service.startFamily(TENANT_ID, USER_ID);
        RefreshTokenService.IssuedRefreshToken second = service.rotate(first.value());

        assertThat(second.value()).isNotEqualTo(first.value());
        assertThatThrownBy(() -> service.rotate(first.value()))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.USR_REFRESH_001);

        // 复用的是 A，此时 B 仍未被使用；吊销必须已提交，否则攻击者手里的 B 还能续期。
        assertThatThrownBy(() -> service.rotate(second.value()))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.USR_REFRESH_001);

        List<String> statuses = jdbc.queryForList(
                "SELECT status FROM refresh_token WHERE tenant_id = ? AND family_id = ?",
                String.class,
                TENANT_ID.toString(),
                first.familyId().toString());
        assertThat(statuses).hasSize(2);
        assertThat(statuses).allMatch(RefreshTokenStatus.REVOKED.name()::equals);
        assertThat(jdbc.queryForObject(
                "SELECT COUNT(*) FROM refresh_token WHERE family_id = ? AND status = 'ACTIVE'",
                Long.class,
                first.familyId().toString())).isZero();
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

    @SuppressWarnings("unused")
    private static void execute(String sql) throws SQLException {
        try (Connection connection = DriverManager.getConnection(
                        "jdbc:mysql://" + mysql.getHost() + ":" + mysql.getMappedPort(3306) + "/" + DATABASE,
                        USER,
                        PASSWORD);
                Statement statement = connection.createStatement()) {
            statement.execute(sql);
        }
    }
}