package com.docqa.user.repository;

import com.docqa.user.domain.AppUserRow;
import com.docqa.user.domain.NewUser;
import com.docqa.user.domain.UserCredentials;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

/**
 * 所有查询都要求显式 tenantId：租户依赖出现在方法签名上，由编译器兜底防止漏传。
 * 登录 / 注册这类尚无 JWT 的路径由 TenantResolver 从请求体 tenantSlug 解析出 tenantId
 * （缺省回落默认租户）；刷新令牌从其家族反查 tenantId。二者都不再固定写 DEFAULT_TENANT_ID。
 */
public interface UserRepository {

    Optional<UserCredentials> findCredentialsByUsername(UUID tenantId, String username);

    Optional<UserCredentials> findCredentialsById(UUID tenantId, UUID id);

    Optional<AppUserRow> findById(UUID tenantId, UUID id);

    List<AppUserRow> findPage(UUID tenantId, UserStatus status, UserRole role,
            Instant beforeCreatedAt, UUID beforeId, int limit);

    boolean existsByUsername(UUID tenantId, String username);

    /** 账号与其角色在同一个事务里落库：没有角色的账号连令牌都签不出来。 */
    void insert(UUID tenantId, NewUser user, Set<UserRole> roles);

    int updateStatus(UUID tenantId, UUID id, UserStatus status, Instant updatedAt);

    int updatePasswordHash(UUID tenantId, UUID id, String passwordHash, Instant updatedAt);

    int touchLastLogin(UUID tenantId, UUID id, Instant lastLoginAt);

    /** 账号注销：物理删除用户行，角色/刷新令牌/配额覆盖随外键级联删除。 */
    int deleteById(UUID tenantId, UUID id);

    /** 除指定用户外，该租户仍处于 ACTIVE 状态的 ADMIN 数量；用于禁止注销最后一个管理员。 */
    long countOtherActiveAdmins(UUID tenantId, UUID excludeUserId);
}
