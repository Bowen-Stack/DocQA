-- 004/005 的追加式收口：不修改已应用迁移。
-- 自动回填由 maintenance.backfill_tenant_id --mapping ... --apply 在同一事务完成；
-- 本迁移是部署链上的 fail-closed 闸门，防止只执行 004 后带着空租户行上线。
-- PG 行里没有租户归属信息，不能编造默认租户；出现空串时必须让迁移失败并提供映射。

DO $$
DECLARE
  empty_offline_rows BIGINT;
  empty_v4_rows BIGINT;
BEGIN
  SELECT COUNT(*) INTO empty_offline_rows FROM chunk_embedding_1024 WHERE tenant_id = '';
  SELECT COUNT(*) INTO empty_v4_rows FROM chunk_embedding_1024_text_embedding_v4 WHERE tenant_id = '';
  IF empty_offline_rows > 0 OR empty_v4_rows > 0 THEN
    RAISE EXCEPTION 'tenant backfill incomplete: offline=%, v4=%; run backfill_tenant_id --mapping ... --apply',
      empty_offline_rows, empty_v4_rows;
  END IF;
END
$$;

ALTER TABLE chunk_embedding_1024
  ALTER COLUMN tenant_id DROP DEFAULT;
ALTER TABLE chunk_embedding_1024
  ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE chunk_embedding_1024_text_embedding_v4
  ALTER COLUMN tenant_id DROP DEFAULT;
ALTER TABLE chunk_embedding_1024_text_embedding_v4
  ALTER COLUMN tenant_id SET NOT NULL;
