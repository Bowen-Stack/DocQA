-- 邀请码注册凭证。事实源：docs/02-design/storage.md §2.20，代码侧由 MigrationV16ContractTest 对账。
--
-- 设计要点：
-- 1. 只存 SHA-256 摘要：明文邀请码只在生成响应中出现一次，之后任何 API、日志与审计都不再返回原文。
--    code_prefix 仅用于管理列表的打码展示（前 12 个字符），不能反推完整邀请码。
-- 2. 邀请码是「已认证管理员签发的准入凭证」，一次消费必须是原子条件更新：
--    revoked = 0 AND expires_at > now AND used_count < max_uses。
--    扣减与建号、授予角色落在同一事务里，建号失败时名额随事务回滚。
-- 3. tenant_id 刻意不设默认值：本表是 V10 租户地基之后新建的表，没有存量行需要归属，
--    默认值只会掩盖运行期漏传 tenantId。
-- 4. created_by / revoked_by 不建外键：管理员身份以 audit_event.user_id 为准，与 model_connection 同一约定。
-- 5. 本迁移是纯 DDL（0 条 INSERT/UPDATE/DELETE），迁移账号 ss_migrator 没有业务表写权限。

CREATE TABLE invite_code (
  id           CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  tenant_id    CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  code_hash    CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  code_prefix  CHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  role         VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  max_uses     INT UNSIGNED NOT NULL,
  used_count   INT UNSIGNED NOT NULL DEFAULT 0,
  expires_at   DATETIME(3) NOT NULL,
  created_by   CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  revoked      BOOLEAN NOT NULL DEFAULT FALSE,
  revoked_at   DATETIME(3) NULL,
  revoked_by   CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  created_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
                 ON UPDATE CURRENT_TIMESTAMP(3),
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
  COMMENT='邀请码注册凭证；只存 SHA-256 摘要与展示前缀，明文只在生成响应中出现一次';