package com.docqa.user.domain;

import java.util.UUID;

/** 邀请码兑换结果：同一个事务里已扣减名额并写入账号与角色。 */
public record InviteGrant(UUID tenantId, UUID userId, UserRole role, UUID inviteCodeId) {
}