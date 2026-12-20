#!/usr/bin/env bash
# DocQA 数据恢复：会覆盖目标库中的同名对象/表，务必先确认目标环境。
# 用法： DOCQA_RESTORE_CONFIRM=YES ops/backup/restore.sh <backup-dir>
# 环境变量与 backup.sh 相同（另加 DOCQA_BACKUP_MINIO_ALIAS 可选恢复原始文件）。
set -euo pipefail
umask 077

DIR="${1:-}"
if [ -z "$DIR" ] || [ ! -d "$DIR" ]; then
  echo "用法：DOCQA_RESTORE_CONFIRM=YES $0 <backup-dir>" >&2
  exit 2
fi
if [ "${DOCQA_RESTORE_CONFIRM:-}" != "YES" ]; then
  echo "恢复会覆盖目标数据库，请先确认目标并设置 DOCQA_RESTORE_CONFIRM=YES 再执行。" >&2
  exit 2
fi

MYSQL_HOST="${DOCQA_BACKUP_MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${DOCQA_BACKUP_MYSQL_PORT:-13306}"
MYSQL_USER="${DOCQA_BACKUP_MYSQL_USER:-root}"
MYSQL_DB="${DOCQA_BACKUP_MYSQL_DATABASE:-docqa}"
PG_HOST="${DOCQA_BACKUP_PG_HOST:-127.0.0.1}"
PG_PORT="${DOCQA_BACKUP_PG_PORT:-15432}"
PG_USER="${DOCQA_BACKUP_PG_USER:-docqa}"
PG_DB="${DOCQA_BACKUP_PG_DATABASE:-docqa_vec}"

: "${DOCQA_BACKUP_MYSQL_PASSWORD:?需要设置 DOCQA_BACKUP_MYSQL_PASSWORD}"
: "${DOCQA_BACKUP_PG_PASSWORD:?需要设置 DOCQA_BACKUP_PG_PASSWORD}"
command -v mysql >/dev/null || { echo "缺少 mysql 客户端" >&2; exit 1; }
command -v pg_restore >/dev/null || { echo "缺少 pg_restore" >&2; exit 1; }

echo "[restore] 校验文件摘要"
( cd "$DIR" && sha256sum -c SHA256SUMS )

MYSQL_DUMP="$DIR/mysql/${MYSQL_DB}.sql"
PG_DUMP="$DIR/postgres/${PG_DB}.dump"
[ -f "$MYSQL_DUMP" ] || { echo "缺少 MySQL 备份：$MYSQL_DUMP" >&2; exit 1; }
[ -f "$PG_DUMP" ] || { echo "缺少 PostgreSQL 备份：$PG_DUMP" >&2; exit 1; }

echo "[restore] 停止应用服务，避免恢复期间写入（建议按 docs/00-infra/backup-restore.md 执行）"
echo "[restore] MySQL <- $MYSQL_DUMP"
MYSQL_PWD="$DOCQA_BACKUP_MYSQL_PASSWORD" mysql \
  --host="$MYSQL_HOST" --port="$MYSQL_PORT" --user="$MYSQL_USER" \
  --default-character-set=utf8mb4 < "$MYSQL_DUMP"

# --clean --if-exists 先删后建，保证恢复后的 PGVector 表与备份一致；扩展 pgvector 由备份中的 CREATE EXTENSION 重建。
echo "[restore] PostgreSQL <- $PG_DUMP"
PGPASSWORD="$DOCQA_BACKUP_PG_PASSWORD" pg_restore \
  --host="$PG_HOST" --port="$PG_PORT" --username="$PG_USER" --dbname="$PG_DB" \
  --clean --if-exists --no-owner --no-privileges --exit-on-error "$PG_DUMP"

if [ -n "${DOCQA_BACKUP_MINIO_ALIAS:-}" ] && [ -d "$DIR/minio" ]; then
  if command -v mc >/dev/null; then
    BUCKET="${DOCQA_BACKUP_MINIO_BUCKET:-docqa-documents}"
    echo "[restore] MinIO mirror back -> ${DOCQA_BACKUP_MINIO_ALIAS}/${BUCKET}"
    mc mirror --overwrite --preserve "$DIR/minio/${BUCKET}" "${DOCQA_BACKUP_MINIO_ALIAS}/${BUCKET}"
  else
    echo "[restore] 找不到 mc，跳过 MinIO 原始文件恢复" >&2
  fi
fi

echo "[restore] 完成。启动应用后执行冒烟：登录、文档列表、一次问答、/actuator/health/readiness"
