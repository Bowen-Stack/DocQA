-- 批量重建向量索引任务表（DQ-15）。任务由 Python 数据面写入，供管理员按文档范围
-- 重嵌入到指定目标向量表；旧向量表只读不改，重建完成前旧表继续服务检索。

CREATE TABLE IF NOT EXISTS vector_reindex_job (
  job_id              UUID PRIMARY KEY,
  tenant_id           TEXT NOT NULL,
  document_ids        JSONB NOT NULL DEFAULT '[]'::jsonb,
  source_table        TEXT NOT NULL,
  target_table        TEXT NOT NULL,
  embedding_model     TEXT NOT NULL,
  status              TEXT NOT NULL CHECK (status IN ('PENDING','RUNNING','COMPLETED','FAILED','CANCELED')),
  total_documents     INT NOT NULL DEFAULT 0 CHECK (total_documents >= 0),
  processed_documents INT NOT NULL DEFAULT 0 CHECK (processed_documents >= 0),
  failed_documents    INT NOT NULL DEFAULT 0 CHECK (failed_documents >= 0),
  total_chunks        INT NOT NULL DEFAULT 0 CHECK (total_chunks >= 0),
  processed_chunks    INT NOT NULL DEFAULT 0 CHECK (processed_chunks >= 0),
  attempt             INT NOT NULL DEFAULT 1 CHECK (attempt >= 1),
  cancel_requested    BOOLEAN NOT NULL DEFAULT FALSE,
  error_message       TEXT,
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at          TIMESTAMPTZ,
  finished_at         TIMESTAMPTZ,
  updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_vector_reindex_job_tenant_created
  ON vector_reindex_job (tenant_id, created_at DESC);

COMMENT ON TABLE vector_reindex_job IS
  'Bulk vector reindex jobs: scope is tenant_id + optional document_ids; target_table is written while source_table stays read-only.';
