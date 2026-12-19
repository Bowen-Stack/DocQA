package com.docqa.user.service;

import com.docqa.common.api.FieldViolation;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.InviteGrant;
import com.docqa.user.domain.NewUser;
import com.docqa.user.domain.UserRole;
import com.docqa.user.domain.UserStatus;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.InviteCodeRepository;
import com.docqa.user.repository.UserRepository;
import com.docqa.user.support.Fingerprints;
import java.time.Clock;
import java.time.Instant;
import java.util.EnumSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionOperations;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * 邀请码注册的核心事务：原子扣减名额、创建账号、授予邀请码角色并写成功使用审计，四件事在同一事务内完成。
 *
 * <p>名额扣减由带条件的 UPDATE 完成（未吊销、未过期、未用完），并发抢最后一个名额时 InnoDB 行锁保证
 * 只有一个事务影响 1 行；其余事务抛「邀请码无效」。账号写入失败（重名、数据库异常、审计失败）会使整个事务
 * 回滚，名额不会被白白消耗。
 */
@Service
public class InviteRegistrationService {

    public static final String EVENT_USED = "INVITE_CODE_USED";

    private static final int MAX_CODE_LENGTH = 64;

    private final InviteCodeRepository inviteCodeRepository;
    private final UserRepository userRepository;
    private final AuditEventRepository auditEventRepository;
    private final TenantResolver tenantResolver;
    private final PasswordEncoder passwordEncoder;
    private final Clock clock;
    private final TransactionOperations transactions;

    @Autowired
    public InviteRegistrationService(
            InviteCodeRepository inviteCodeRepository,
            UserRepository userRepository,
            AuditEventRepository auditEventRepository,
            TenantResolver tenantResolver,
            PasswordEncoder passwordEncoder,
            Clock clock,
            PlatformTransactionManager transactionManager) {
        this(inviteCodeRepository, userRepository, auditEventRepository, tenantResolver,
                passwordEncoder, clock, new TransactionTemplate(transactionManager));
    }

    InviteRegistrationService(
            InviteCodeRepository inviteCodeRepository,
            UserRepository userRepository,
            AuditEventRepository auditEventRepository,
            TenantResolver tenantResolver,
            PasswordEncoder passwordEncoder,
            Clock clock,
            TransactionOperations transactions) {
        this.inviteCodeRepository = inviteCodeRepository;
        this.userRepository = userRepository;
        this.auditEventRepository = auditEventRepository;
        this.tenantResolver = tenantResolver;
        this.passwordEncoder = passwordEncoder;
        this.clock = clock;
        this.transactions = transactions;
    }

    public static String normalizeCode(String rawInviteCode) {
        if (rawInviteCode == null) {
            throw invalidInvite();
        }
        String trimmed = rawInviteCode.trim();
        if (trimmed.isEmpty() || trimmed.length() > MAX_CODE_LENGTH) {
            throw invalidInvite();
        }
        return trimmed;
    }

    /**
     * 在幂等占位前只读解析邀请码所属租户，让幂等 scope 与指纹带租户前缀；
     * 此时不校验是否过期/吊销/用完，真正的有效性判定留在事务内的原子扣减。
     */
    public UUID resolveTenantId(String rawInviteCode) {
        String normalized = normalizeCode(rawInviteCode);
        return inviteCodeRepository.findByHash(Fingerprints.sha256(normalized))
                .map(InviteCodeRow::tenantId)
                .orElseThrow(InviteRegistrationService::invalidInvite);
    }

    public InviteGrant register(String rawInviteCode, String username, String password, UUID requestedTenantId) {
        String normalized = normalizeCode(rawInviteCode);
        String hash = Fingerprints.sha256(normalized);
        // BCrypt 放在事务外，避免在持有邀请码行锁期间做昂贵计算。
        String passwordHash = passwordEncoder.encode(password);
        Instant now = clock.instant();
        InviteGrant grant = transactions.execute(status ->
                registerInTransaction(hash, username, passwordHash, requestedTenantId, now));
        if (grant == null) {
            throw new BusinessException(ErrorCode.COM_INTERNAL_001, "注册事务未返回结果。");
        }
        return grant;
    }

    private InviteGrant registerInTransaction(
            String codeHash, String username, String passwordHash, UUID requestedTenantId, Instant now) {
        InviteCodeRow row = inviteCodeRepository.findByHash(codeHash)
                .orElseThrow(InviteRegistrationService::invalidInvite);
        if (requestedTenantId != null && !requestedTenantId.equals(row.tenantId())) {
            throw invalidInvite();
        }
        if (!tenantResolver.isRegistrationAllowed(row.tenantId())) {
            throw invalidInvite();
        }
        if (inviteCodeRepository.consume(row.tenantId(), codeHash, now) != 1) {
            throw invalidInvite();
        }
        if (userRepository.existsByUsername(row.tenantId(), username)) {
            throw usernameTaken();
        }
        NewUser user = new NewUser(
                UUID.randomUUID(), username, passwordHash, UserStatus.ACTIVE, now);
        Set<UserRole> roles = rolesFor(row.role());
        try {
            userRepository.insert(row.tenantId(), user, roles);
        } catch (DuplicateKeyException ex) {
            throw usernameTaken();
        }
        auditEventRepository.insert(
                row.tenantId(),
                user.id(),
                EVENT_USED,
                Map.of("inviteCodeId", row.id().toString(), "role", row.role().name()),
                now);
        return new InviteGrant(row.tenantId(), user.id(), row.role(), row.id());
    }

    /** ADMIN 邀请同时授予 USER：契约口径里 USER 是任何账号的必备基础角色。 */
    static Set<UserRole> rolesFor(UserRole invitedRole) {
        return invitedRole == UserRole.ADMIN
                ? EnumSet.of(UserRole.USER, UserRole.ADMIN)
                : Set.of(UserRole.USER);
    }

    private static BusinessException invalidInvite() {
        return new BusinessException(ErrorCode.USR_INVITE_001);
    }

    private static BusinessException usernameTaken() {
        return new BusinessException(
                ErrorCode.USR_CONFLICT_001,
                null,
                List.of(FieldViolation.of("username", "already taken")));
    }
}