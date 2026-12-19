package com.docqa.user.service;

import com.docqa.common.api.FieldViolation;
import com.docqa.common.api.KeysetCursor;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.domain.UserRole;
import com.docqa.user.dto.InviteCodeCreatedData;
import com.docqa.user.dto.InviteCodeData;
import com.docqa.user.dto.InviteCodeListData;
import com.docqa.user.repository.AuditEventRepository;
import com.docqa.user.repository.InviteCodeRepository;
import com.docqa.user.support.Fingerprints;
import java.security.SecureRandom;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 邀请码管理面：生成、分页列出与吊销。
 *
 * <p>安全边界：明文邀请码只在 {@link #create} 的响应中出现一次，落库只保存 SHA-256 摘要与展示前缀；
 * 审计 payload 只记录邀请码 ID、角色等非凭据元数据，不写明文也不写摘要。
 * 所有读写都以 Controller 传入的已验签 JWT tenantId 为租户谓词，跨租户的 ID 一律 404。
 */
@Service
public class InviteCodeService {

    public static final String EVENT_CREATED = "INVITE_CODE_CREATED";
    public static final String EVENT_REVOKED = "INVITE_CODE_REVOKED";

    static final int MAX_USES_MIN = 1;
    static final int MAX_USES_MAX = 1000;
    static final int MAX_PAGE_SIZE = 100;
    static final Duration MAX_VALIDITY = Duration.ofDays(365);

    private static final int RANDOM_BYTES = 24;
    private static final String CODE_PREFIX = "INV-";
    private static final int DISPLAY_PREFIX_LENGTH = 12;
    private static final String MASK_SUFFIX = "********";

    private final InviteCodeRepository inviteCodeRepository;
    private final AuditEventRepository auditEventRepository;
    private final Clock clock;
    private final SecureRandom secureRandom = new SecureRandom();

    public InviteCodeService(
            InviteCodeRepository inviteCodeRepository,
            AuditEventRepository auditEventRepository,
            Clock clock) {
        this.inviteCodeRepository = inviteCodeRepository;
        this.auditEventRepository = auditEventRepository;
        this.clock = clock;
    }

    @Transactional
    public InviteCodeCreatedData create(
            UUID tenantId, UUID adminId, UserRole role, int maxUses, Instant expiresAt) {
        if (role == null) {
            throw validationError("role", "must not be null");
        }
        if (maxUses < MAX_USES_MIN || maxUses > MAX_USES_MAX) {
            throw validationError("maxUses", "must be between 1 and 1000");
        }
        Instant now = clock.instant();
        if (expiresAt == null || !expiresAt.isAfter(now)) {
            throw validationError("expiresAt", "must be in the future");
        }
        if (expiresAt.isAfter(now.plus(MAX_VALIDITY))) {
            throw validationError("expiresAt", "must be within 365 days");
        }

        String plaintext = nextCode();
        String codePrefix = plaintext.substring(0, DISPLAY_PREFIX_LENGTH);
        InviteCodeRow row = new InviteCodeRow(
                UUID.randomUUID(),
                tenantId,
                Fingerprints.sha256(plaintext),
                codePrefix,
                role,
                maxUses,
                0,
                expiresAt,
                adminId,
                false,
                null,
                null,
                now);
        inviteCodeRepository.insert(tenantId, row);
        auditEventRepository.insert(
                tenantId,
                adminId,
                EVENT_CREATED,
                Map.of(
                        "inviteCodeId", row.id().toString(),
                        "role", role.name(),
                        "maxUses", maxUses,
                        "expiresAt", expiresAt.toString()),
                now);
        return new InviteCodeCreatedData(
                row.id(),
                plaintext,
                mask(row.codePrefix()),
                row.role(),
                row.maxUses(),
                row.usedCount(),
                row.statusAt(now),
                row.expiresAt(),
                row.createdBy(),
                row.createdAt(),
                row.revokedAt());
    }

    public InviteCodeListData list(UUID tenantId, String cursor, int limit) {
        int pageSize = validatePageSize(limit);
        KeysetCursor keyset = parseCursor(cursor);
        List<InviteCodeRow> rows = inviteCodeRepository.findPage(
                tenantId,
                keyset == null ? null : keyset.sortKey(),
                keyset == null ? null : keyset.id(),
                pageSize + 1);
        boolean hasMore = rows.size() > pageSize;
        List<InviteCodeRow> page = hasMore ? List.copyOf(rows.subList(0, pageSize)) : rows;
        Instant now = clock.instant();
        List<InviteCodeData> items = page.stream().map(row -> toData(row, now)).toList();
        String nextCursor = null;
        if (hasMore) {
            InviteCodeRow last = page.get(page.size() - 1);
            nextCursor = KeysetCursor.of(last.createdAt(), last.id()).encode();
        }
        return new InviteCodeListData(items, nextCursor, pageSize);
    }

    @Transactional
    public InviteCodeData revoke(UUID tenantId, UUID adminId, UUID inviteCodeId) {
        Instant now = clock.instant();
        InviteCodeRow row = inviteCodeRepository.findById(tenantId, inviteCodeId)
                .orElseThrow(() -> new BusinessException(ErrorCode.COM_NOT_FOUND_001, "邀请码不存在。"));
        if (row.revoked()) {
            return toData(row, now);
        }
        int updated = inviteCodeRepository.revoke(tenantId, inviteCodeId, adminId, now);
        if (updated == 1) {
            InviteCodeRow revoked = row.revokedBy(adminId, now);
            auditEventRepository.insert(
                    tenantId,
                    adminId,
                    EVENT_REVOKED,
                    Map.of("inviteCodeId", inviteCodeId.toString()),
                    now);
            return toData(revoked, now);
        }
        // 并发吊销：另一请求已先完成，重读后按已吊销回显，不重复写审计。
        return toData(inviteCodeRepository.findById(tenantId, inviteCodeId).orElse(row.revokedBy(adminId, now)), now);
    }

    private InviteCodeData toData(InviteCodeRow row, Instant now) {
        return new InviteCodeData(
                row.id(),
                mask(row.codePrefix()),
                row.role(),
                row.maxUses(),
                row.usedCount(),
                row.statusAt(now),
                row.expiresAt(),
                row.createdBy(),
                row.createdAt(),
                row.revokedAt());
    }

    private String nextCode() {
        byte[] bytes = new byte[RANDOM_BYTES];
        secureRandom.nextBytes(bytes);
        return CODE_PREFIX + Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }

    private static String mask(String codePrefix) {
        return codePrefix + MASK_SUFFIX;
    }

    private int validatePageSize(int limit) {
        if (limit < 1 || limit > MAX_PAGE_SIZE) {
            throw new BusinessException(
                    ErrorCode.COM_VALIDATION_001,
                    null,
                    List.of(FieldViolation.of("limit", "must be between 1 and " + MAX_PAGE_SIZE)));
        }
        return limit;
    }

    private KeysetCursor parseCursor(String cursor) {
        if (cursor == null || cursor.isBlank()) {
            return null;
        }
        return KeysetCursor.decode(cursor)
                .orElseThrow(() -> new BusinessException(
                        ErrorCode.COM_VALIDATION_001,
                        null,
                        List.of(FieldViolation.of("cursor", "cursor is malformed or belongs to another endpoint"))));
    }

    private BusinessException validationError(String field, String message) {
        return new BusinessException(
                ErrorCode.COM_VALIDATION_001,
                null,
                List.of(FieldViolation.of(field, message)));
    }
}