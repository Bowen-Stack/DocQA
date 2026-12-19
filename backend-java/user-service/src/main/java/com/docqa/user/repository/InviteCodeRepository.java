package com.docqa.user.repository;

import com.docqa.user.domain.InviteCodeRow;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

/**
 * 邀请码仓储。业务读写一律带 tenant_id 谓词；
 * {@link #findByHash(String)} 是控制面入口：邀请码摘要本身即凭证作用域，注册请求尚无 tenantId 可传。
 */
public interface InviteCodeRepository {

    void insert(UUID tenantId, InviteCodeRow row);

    /** 注册路径按摘要定位邀请码（控制面：摘要本身即凭证）。 */
    Optional<InviteCodeRow> findByHash(String codeHash);

    Optional<InviteCodeRow> findById(UUID tenantId, UUID id);

    List<InviteCodeRow> findPage(UUID tenantId, Instant beforeCreatedAt, UUID beforeId, int limit);

    /**
     * 原子消费一次名额：仅在未吊销、未过期且未用完时递增 used_count。
     *
     * @return 1 表示扣减成功；0 表示已失效或名额已用完
     */
    int consume(UUID tenantId, String codeHash, Instant now);

    /** 吊销未吊销的邀请码；返回 0 表示不存在、跨租户或已经吊销。 */
    int revoke(UUID tenantId, UUID id, UUID revokedBy, Instant now);
}