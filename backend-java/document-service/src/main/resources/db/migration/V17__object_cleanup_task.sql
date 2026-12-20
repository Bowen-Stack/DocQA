-- DQ-R3：删除文档后清理对象存储中的原始文件。
--
-- 背景：DELETE /documents/{id} 只删 chunk、软删 document 行并投递向量清理消息，
-- 原始文件永久留在 MinIO。删除接口不能因为对象存储瞬时不可用而失败，也不能
-- 在失败后丢失重试机会，因此用本表作为持久化清理队列：
--   1. 与软删同一事务入队（幂等，唯一键去重）；
--   2. 事务提交后先做一次尽力而为的删除，成功即出队；
--   3. 失败时由 ObjectCleanupJob 周期重试，直到 remove 成功才 DELETE 本行，
--      attempts 只用于观测，不设重投上限，避免对象永久残留。
--
-- 既有迁移 V17 之前只有 document.object_key 一个原始对象键（重建复用同一 key，
-- 不产生中间对象）；将来若引入中间对象，必须按相同作用域入队。
--
-- 纯 DDL（0 条 INSERT/UPDATE/DELETE）：迁移账号 ss_migrator 只有 schema 级 DDL 权限，
-- 业务数据的写入全部由 app 账号在运行时完成。
CREATE TABLE object_cleanup_task (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id      CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  document_id    CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  user_id        CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  object_key     VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  attempts       INT UNSIGNED NOT NULL DEFAULT 0,
  created_at     DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at     DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uk_object_cleanup_scope (tenant_id, document_id, object_key),
  KEY idx_object_cleanup_pending (updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
  COMMENT='待删除的对象存储原始文件；成功删除才出队，失败持续重试';
