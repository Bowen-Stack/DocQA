# DocQA 备份、恢复与数据清理

本文覆盖 MySQL（业务控制面与身份/审计表）、PostgreSQL + PGVector（向量表）以及对象存储（MinIO）
原始文件的备份、恢复与未完成分片上传清理。脚本位于 `ops/backup/`，默认连接 `ops/env/local.env.example`
所列的本机端口；生产部署请用环境变量指向实际主机与凭据。

## 1. 备份对象与目标

| 数据 | 位置 | 备份方式 | 说明 |
|---|---|---|---|
| 业务控制面 / 身份 / 审计 | MySQL `docqa` | `ops/backup/backup.sh` 调用 `mysqldump --single-transaction` | 含 `audit_event` 与 `flyway_schema_history`；恢复后可执行 `flyway validate` 核对 |
| 向量表（chunk 正文与 embedding） | PostgreSQL `docqa_vec`（PGVector） | `pg_dump -Fc` | 含 `chunk_embedding_*` 表与 `vector` 扩展 |
| 原始文件 | MinIO `docqa-documents` | 可选 `mc mirror`，或对象存储多副本/版本控制 | 已删除文档的原始文件由 `object_cleanup_task` 主动清理；备份主要用于误删恢复 |
| 配置与密钥 | 环境变量 / `ops/env/local.env`（不入库） | 由部署系统安全托管 | 备份中**不包含** JWT、主密钥、数据库口令等凭据 |

建议目标：数据库备份 RPO ≤ 24 小时、保留至少 7 天；生产环境把备份文件复制到异机/对象存储，并定期做恢复演练。

## 2. 备份步骤

```bash
export DOCQA_BACKUP_MYSQL_PASSWORD='…'
export DOCQA_BACKUP_PG_PASSWORD='…'
# 本机默认端口：MySQL 13306、PostgreSQL 15432；可用 DOCQA_BACKUP_MYSQL_PORT / DOCQA_BACKUP_PG_PORT 覆盖
# 可选：export DOCQA_BACKUP_MINIO_ALIAS=myminio
ops/backup/backup.sh /path/to/backups/docqa-$(date -u +%Y%m%dT%H%M%SZ)
```

脚本会生成 `mysql/docqa.sql`、`postgres/docqa_vec.dump`、可选 `minio/`、`metadata.txt` 与
`SHA256SUMS`，并把目录权限限制为仅当前用户可读。备份前后不要改动 `ops/env/local.env`。

定时执行示例（Linux cron，每天 03:15）：

```cron
15 3 * * * cd /opt/docqa && . ./backup.env && ops/backup/backup.sh /var/backups/docqa/$(date -u +\%Y\%m\%dT\%H\%M\%SZ) >> /var/log/docqa-backup.log 2>&1
```

## 3. 恢复步骤

恢复是**破坏性操作**，会覆盖目标库同名表/对象。先确认目标环境、停止业务写入（停止 `agent-gateway` 与
`document-service` 等应用服务），再执行：

```bash
export DOCQA_RESTORE_CONFIRM=YES
export DOCQA_BACKUP_MYSQL_PASSWORD='…'
export DOCQA_BACKUP_PG_PASSWORD='…'
ops/backup/restore.sh /path/to/backups/docqa-20261220T031500Z
```

恢复顺序与注意事项：

1. 校验 `SHA256SUMS`；断言目标主机/端口是预期的环境。
2. MySQL：使用 `--databases` 备份恢复 `docqa`，随后以迁移账号执行 `flyway validate`（迁移只向前，不要修改已应用迁移）。
3. PostgreSQL：`pg_restore --clean --if-exists` 重建 PGVector 表与扩展；如目标库扩展已存在会保留。
4. MinIO：若备份包含 `minio/` 且设置了 `DOCQA_BACKUP_MINIO_ALIAS`，脚本会镜像回桶。
5. 启动应用后做冒烟：登录/刷新、文档列表、一次同步与流式问答、`/actuator/health/readiness`、管理面用量查询。
6. Redis 中的日配额、限流与问答缓存是短期状态，不随数据库恢复；恢复后当日配额从 0 开始计数，属预期行为。

## 4. 未完成分片上传清理

`POST /documents/{id}/complete` 会合并分片并删会话；取消/删除 `UPLOADED` 文档会中止分片并删除会话。
Redis 会话 TTL 为 45 分钟，但客户端直接放弃上传时 MinIO 中的未完成分片需要生命周期规则兜底：

```bash
# 幂等添加 abort-incomplete-multipart-1d 规则（前缀 documents/，1 天）
DOCQA_MINIO_ALIAS=docqa-minio ops/backup/cleanup-incomplete-uploads.sh
# 只打印命令不执行
DOCQA_MINIO_ALIAS=docqa-minio ops/backup/cleanup-incomplete-uploads.sh --dry-run
mc ilm rule ls docqa-minio/docqa-documents
```

等价的生命周期 JSON 与手工命令见 `docs/02-design/storage.md` §4.6。未完成分片的清理只依赖对象存储
生命周期，不需要应用进程在线；已删除文档的原始文件由 `object_cleanup_task`（§2.21）负责，两者互补。

## 5. 保留期与清理任务

应用内置的清理任务与默认保留期（可通过 `docqa.retention.*` 与 `docqa.document.*` / 环境变量覆盖）：

| 数据 | 配置项 | 默认 |
|---|---|---|
| 已软删会话及其消息 | `docqa.retention.deleted-conversation-retention` | 30 天 |
| 问答消息（用户问题与回答原文） | `docqa.retention.message-retention` | 365 天 |
| 问答执行快照 `agent_execution` | `docqa.retention.agent-execution-retention` | 180 天 |
| 已结束的高风险工具审批记录 | `docqa.retention.tool-approval-retention` | 180 天 |
| 已软删文档（向量/对象清理完成后）与标签关联 | `docqa.document.deleted-document-retention` | 30 天 |
| 零引用标签词表行 | `docqa.document.orphan-tag-retention` | 30 天 |
| 审计事件 `audit_event` | `docqa.retention.audit-event-retention` | 不清理（仅登记策略） |

注意：

- **问答原文以明文保存在数据库中**（`message.content`），当前只提供按保留期清理的能力，未做字段级加密或匿名化；
  如需更强保护，应结合数据库磁盘加密、访问控制与更短的保留期，或后续引入应用层加密。
- 审计表 `audit_event` 对运行时账号只有 `SELECT/INSERT`，应用不会自动删除审计行；如监管要求定期清理，
  须由 DBA 走独立归档流程并保留操作记录。
- 每个后台任务（解析对账、向量清理重试、原始文件清理、文档/标签/会话/消息/执行记录保留期清理）都会输出
  `docqa_background_job_*` 指标与结构化日志（含待处理数量与最老条目年龄），可据此发现长时间未完成的任务。

## 6. 恢复演练检查清单

- [ ] 在隔离环境用最近一次备份完整恢复 MySQL、PostgreSQL，应用可启动并通过 readiness
- [ ] 恢复后能登录、看到原文档列表与历史会话、对已索引文档提问并返回引用
- [ ] 新上传文档可完成解析并更新 `chunk` 与 PGVector 行数
- [ ] 抽查删除一条文档：对象存储原始文件、PGVector 向量、MySQL 切片均被清理
- [ ] 记录恢复时长（RTO）与备份时间点（RPO），复核是否满足目标
