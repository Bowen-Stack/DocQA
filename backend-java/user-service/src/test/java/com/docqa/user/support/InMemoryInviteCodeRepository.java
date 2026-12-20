package com.docqa.user.support;

import com.docqa.user.domain.InviteCodeRow;
import com.docqa.user.repository.InviteCodeRepository;
import java.time.Instant;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

/**
 * 进程内邀请码仓储：复刻真实 SQL 的条件消费语义（吊销、过期、用完），
 * 并用 synchronized 保证并发抢最后一个名额时只有一个调用能成功。
 */
public class InMemoryInviteCodeRepository implements InviteCodeRepository {

    private final Map<UUID, InviteCodeRow> rows = new LinkedHashMap<>();
    private final Map<UUID, UUID> tenantById = new LinkedHashMap<>();

    @Override
    public synchronized void insert(UUID tenantId, InviteCodeRow row) {
        rows.put(row.id(), row);
        tenantById.put(row.id(), tenantId);
    }

    @Override
    public synchronized Optional<InviteCodeRow> findByHash(String codeHash) {
        return rows.values().stream()
                .filter(row -> row.codeHash().equals(codeHash))
                .findFirst();
    }

    @Override
    public synchronized Optional<InviteCodeRow> findById(UUID tenantId, UUID id) {
        InviteCodeRow row = rows.get(id);
        if (row == null || !tenantId.equals(tenantById.get(id))) {
            return Optional.empty();
        }
        return Optional.of(row);
    }

    @Override
    public synchronized List<InviteCodeRow> findPage(
            UUID tenantId, Instant beforeCreatedAt, UUID beforeId, int limit) {
        return rows.values().stream()
                .filter(row -> tenantId.equals(tenantById.get(row.id())))
                .filter(row -> beforeCreatedAt == null
                        || row.createdAt().isBefore(beforeCreatedAt)
                        || (row.createdAt().equals(beforeCreatedAt) && row.id().compareTo(beforeId) < 0))
                .sorted(Comparator.comparing(InviteCodeRow::createdAt).reversed()
                        .thenComparing(InviteCodeRow::id, Comparator.reverseOrder()))
                .limit(limit)
                .toList();
    }

    @Override
    public synchronized int consume(UUID tenantId, String codeHash, Instant now) {
        InviteCodeRow row = rows.values().stream()
                .filter(candidate -> candidate.codeHash().equals(codeHash))
                .findFirst()
                .orElse(null);
        if (row == null
                || !tenantId.equals(tenantById.get(row.id()))
                || row.revoked()
                || !row.expiresAt().isAfter(now)
                || row.usedCount() >= row.maxUses()) {
            return 0;
        }
        rows.put(row.id(), new InviteCodeRow(
                row.id(),
                row.tenantId(),
                row.codeHash(),
                row.codePrefix(),
                row.role(),
                row.maxUses(),
                row.usedCount() + 1,
                row.expiresAt(),
                row.createdBy(),
                row.revoked(),
                row.revokedAt(),
                row.revokedBy(),
                row.createdAt()));
        return 1;
    }

    @Override
    public synchronized int revoke(UUID tenantId, UUID id, UUID revokedBy, Instant now) {
        InviteCodeRow row = rows.get(id);
        if (row == null || !tenantId.equals(tenantById.get(id)) || row.revoked()) {
            return 0;
        }
        rows.put(id, row.revokedBy(revokedBy, now));
        return 1;
    }

    public synchronized Optional<InviteCodeRow> raw(UUID id) {
        return Optional.ofNullable(rows.get(id));
    }

    public synchronized void replace(InviteCodeRow row) {
        rows.put(row.id(), row);
    }
}