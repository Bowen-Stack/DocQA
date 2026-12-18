-- 扩展词法召回的 CJK 覆盖：扩展 A + 基本区 + 兼容表意区。
-- 002/003 已在部分环境执行，不原地改写；本迁移以新索引名创建后删除旧索引，避免切换窗口无索引。
--
-- 成本与执行窗口：表达式 GIN 必须按新字符类重建，无法靠 ALTER INDEX 原地变更。
-- 这里刻意使用普通 CREATE INDEX 而非 CONCURRENTLY：项目迁移器会幂等重放文件，普通索引创建
-- 失败后不会遗留 INVALID 索引；大表应在低峰执行，构建期间阻塞写、不阻塞读，HNSW 索引不动。

CREATE INDEX IF NOT EXISTS idx_chunk_embedding_lexical_cjk_v2
  ON chunk_embedding_1024
  USING gin (
    to_tsvector('simple'::regconfig,
                regexp_replace(content, '([㐀-䶿一-鿿豈-﫿])', ' \1 ', 'g'))
 );

CREATE INDEX IF NOT EXISTS idx_chunk_embedding_v4_lexical_cjk_v2
  ON chunk_embedding_1024_text_embedding_v4
  USING gin (
    to_tsvector('simple'::regconfig,
                regexp_replace(content, '([㐀-䶿一-鿿豈-﫿])', ' \1 ', 'g'))
 );

DROP INDEX IF EXISTS idx_chunk_embedding_lexical;
DROP INDEX IF EXISTS idx_chunk_embedding_v4_lexical;

COMMENT ON INDEX idx_chunk_embedding_lexical_cjk_v2 IS
  'Lexical recall with CJK Extension A, Basic and Compatibility Ideographs; replaces the Basic-only expression.';
COMMENT ON INDEX idx_chunk_embedding_v4_lexical_cjk_v2 IS
  'Lexical recall with extended CJK coverage for the text-embedding-v4 vector space.';
