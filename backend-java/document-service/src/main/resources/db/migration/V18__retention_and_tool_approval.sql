-- 第二轮修复：
--   1. conversation.deleted_at：会话删除走软删，消息随会话保留到保留期结束后由清理任务物理删除；
--   2. tool_approval：高风险工具审批记录，独立审批接口据此裁决并记录审批人。
--
-- 本迁移是纯 DDL（0 条 INSERT/UPDATE/DELETE/REPLACE）：迁移账号 ss_migrator 没有业务表写权限。

ALTER TABLE conversation
  ADD COLUMN deleted_at DATETIME(3) NULL
    COMMENT '软删除位；非空即对所有读路径不可见，保留期结束后由清理任务物理删除' AFTER last_message_at,
  ADD KEY idx_conversation_deleted (deleted_at, id)
    COMMENT '保留期清理扫描已软删会话';

CREATE TABLE tool_approval (
  id                   CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  tenant_id            CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  conversation_id      CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  requester_id         CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  trace_id             CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  question_hash        CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  question             MEDIUMTEXT NOT NULL,
  document_ids_json    JSON NULL,
  tool_name            VARCHAR(128) NOT NULL,
  tool_input           MEDIUMTEXT NULL,
  status               VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'PENDING',
  approver_id          CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  decided_at           DATETIME(3) NULL,
  created_at           DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at           DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  KEY idx_tool_approval_tenant_status_created (tenant_id, status, created_at, id)
    COMMENT '审批人按租户查看待审批列表',
  KEY idx_tool_approval_question (tenant_id, conversation_id, question_hash, status)
    COMMENT '按会话与问题摘要查找已批准记录，供问答续跑校验',
  CONSTRAINT fk_tool_approval_tenant FOREIGN KEY (tenant_id)
    REFERENCES tenant (id) ON DELETE CASCADE,
  CONSTRAINT chk_tool_approval_documents CHECK (
    document_ids_json IS NULL OR JSON_TYPE(document_ids_json) = 'ARRAY'
  ),
  CONSTRAINT chk_tool_approval_status CHECK (
    status IN ('PENDING', 'APPROVED', 'DENIED', 'CONSUMED', 'EXPIRED')
  ),
  CONSTRAINT chk_tool_approval_decision CHECK (
    (status IN ('PENDING', 'EXPIRED') AND approver_id IS NULL AND decided_at IS NULL)
    OR (status IN ('APPROVED', 'DENIED', 'CONSUMED') AND approver_id IS NOT NULL AND decided_at IS NOT NULL)
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
  COMMENT='高风险工具审批记录；独立审批接口写入审批人，问答续跑消费批准结果';
