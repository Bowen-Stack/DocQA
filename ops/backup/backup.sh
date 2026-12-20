#!/usr/bin/env bash
# DocQA 数据备份：MySQL（业务控制面）+ PostgreSQL/PGVector（向量表）+ 可选 MinIO 原始文件。
# 用法： ops/backup/backup.sh [backup-dir]
# 环境变量（未设置时使用括号内默认值）：
#   DOCQA_BACKUP_MYSQL_HOST(127.0.0.1) DOCQA_BACKUP_MYSQL_PORT(13306) DOCQA_BACKUP_MYSQL_USER(root)
#   DOCQA_BACKUP_MYSQL_PASSWORD(必填) DOCQA_BACKUP_MYSQL_DATABASE(docqa)
#   DOCQA_BACKUP_PG_HOST(127.0.0.1) DOCQA_BACKUP_PG_PORT(15432) DOCQA_BACKUP_PG_USER(docqa)
#   DOCQA_BACKUP_PG_PASSWORD(必填) DOCQA_BACKUP_PG_DATABASE(docqa_vec)
#   DOCQA_BACKUP_MINIO_ALIAS(空=跳过) DOCQA_BACKUP_MINIO_BUCKET(docqa-documents)
# 依赖：mysqldump、pg_dump、sha256sum；MinIO 可选依赖 mc。
set -euo pipefail
umask 077

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${1:-./backups/docqa-${STAMP}}"
MYSQL_HOST="${DOCQA_BACKUP_MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${DOCQA_BACKUP_MYSQL_PORT:-13306}"
MYSQL_USER="${DOCQA_BACKUP_MYSQL_USER:-root}"
MYSQL_DB="${DOCQA_BACKUP_MYSQL_DATABASE:-docqa}"
PG_HOST="${DOCQA_BACKUP_PG_HOST:-127.0.0.1}"
PG_PORT="${DOCQA_BACKUP_PG_PORT:-15432}"
PG_USER="${DOCQA_BACKUP_PG_USER:-docqa}"
PG_DB="${DOCQA_BACKUP_PG_DATABASE:-docqa_vec}"

: "${DOCQA_BACKUP_MYSQL_PASSWORD:?需要设置 DOCQA_BACKUP_MYSQL_PASSWORD（MySQL 管理员口令）}"
: "${DOCQA_BACKUP_PG_PASSWORD:?需要设置 DOCQA_BACKUP_PG_PASSWORD（PostgreSQL docqa 口令）}"
command -v mysqldump >/dev/null || { echo "缺少 mysqldump" >&2; exit 1; }
command -v pg_dump >/dev/null || { echo "缺少 pg_dump" >&2; exit 1; }

mkdir -p "$OUT/mysql" "$OUT/postgres"
echo "[backup] 目标目录：$OUT"

echo "[backup] MySQL ${MYSQL_DB} @ ${MYSQL_HOST}:${MYSQL_PORT}"
MYSQL_PWD="$DOCQA_BACKUP_MYSQL_PASSWORD" mysqldump \
  --host="$MYSQL_HOST" --port="$MYSQL_PORT" --user="$MYSQL_USER" \
  --single-transaction --routines --triggers --events --hex-blob \
  --set-gtid-purged=OFF --default-character-set=utf8mb4 \
  --databases "$MYSQL_DB" > "$OUT/mysql/${MYSQL_DB}.sql"

echo "[backup] PostgreSQL ${PG_DB} @ ${PG_HOST}:${PG_PORT}（含 PGVector 扩展与向量表）"
PGPASSWORD="$DOCQA_BACKUP_PG_PASSWORD" pg_dump \
  --host="$PG_HOST" --port="$PG_PORT" --username="$PG_USER" --dbname="$PG_DB" \
  --format=custom --no-owner --no-privileges \
  --file="$OUT/postgres/${PG_DB}.dump"

if [ -n "${DOCQA_BACKUP_MINIO_ALIAS:-}" ]; then
  if command -v mc >/dev/null; then
    BUCKET="${DOCQA_BACKUP_MINIO_BUCKET:-docqa-documents}"
    echo "[backup] MinIO mirror ${DOCQA_BACKUP_MINIO_ALIAS}/${BUCKET}"
    mkdir -p "$OUT/minio/${BUCKET}"
    mc mirror --overwrite --preserve "${DOCQA_BACKUP_MINIO_ALIAS}/${BUCKET}" "$OUT/minio/${BUCKET}"
  else
    echo "[backup] 已设置 DOCQA_BACKUP_MINIO_ALIAS 但找不到 mc，跳过原始文件备份" >&2
  fi
else
  echo "[backup] 未设置 DOCQA_BACKUP_MINIO_ALIAS，跳过 MinIO 原始文件备份（原始文件可由对象存储生命周期/多副本另行保障）"
fi

{
  echo "createdAt=${STAMP}"
  echo "mysqlHost=${MYSQL_HOST}:${MYSQL_PORT}/${MYSQL_DB}"
  echo "pgHost=${PG_HOST}:${PG_PORT}/${PG_DB}"
  echo "minioAlias=${DOCQA_BACKUP_MINIO_ALIAS:-}"
} > "$OUT/metadata.txt"

( cd "$OUT" && find mysql postgres minio -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum > SHA256SUMS )
echo "[backup] 完成，校验清单：$OUT/SHA256SUMS"
