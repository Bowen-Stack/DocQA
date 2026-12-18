-- DQ2-P2-010：软删除历史行不再阻塞同 MD5 的重新上传。
--
-- 原 uk_document_tenant_user_md5 同时包含活动行与软删除行，导致删除后永远无法再传同一文件。
-- 不能简单把 deleted_at 加进唯一键：MySQL 唯一索引把 NULL 视为互不相等，活动行的
-- deleted_at 全为 NULL，这样会失去「同租户、同用户、同 MD5 仅一条活动文档」的约束。
--
-- active_md5 只在 deleted_at IS NULL 时取 md5，软删除行恒为 NULL：
--   1. 活动行仍受 (tenant_id, user_id, active_md5) 唯一约束；
--   2. 多条软删除历史行的 active_md5 都是 NULL，可以共存；
--   3. 重传使用新 documentId/objectKey，不会被旧文档的向量删除任务误伤。
--
-- 纯 DDL；查询侧同时只按 md5 查 deleted_at IS NULL 的活动行。
ALTER TABLE document
  ADD COLUMN active_md5 CHAR(32) CHARACTER SET ascii COLLATE ascii_bin
    GENERATED ALWAYS AS (IF(deleted_at IS NULL, md5, NULL)) VIRTUAL
    COMMENT '活动文档的 MD5 唯一键；软删除行恒为 NULL' AFTER md5,
  DROP INDEX uk_document_tenant_user_md5,
  ADD UNIQUE KEY uk_document_tenant_user_active_md5 (tenant_id, user_id, active_md5)
    COMMENT '同租户同用户仅一条活动同 MD5 文档，软删除历史不占槽位';
