#!/usr/bin/env bash
# 为 MinIO 存储桶配置「1 天后中止未完成分片上传」的生命周期规则（幂等）。
# 用法： DOCQA_MINIO_ALIAS=docqa-minio ops/backup/cleanup-incomplete-uploads.sh [--dry-run]
# 也可直接在 MinIO 控制台配置；规则见 docs/02-design/storage.md §4.6。
set -euo pipefail
ALIAS="${DOCQA_MINIO_ALIAS:-docqa-minio}"
BUCKET="${DOCQA_MINIO_BUCKET:-docqa-documents}"
PREFIX="${DOCQA_MINIO_UPLOAD_PREFIX:-documents/}"
DAYS="${DOCQA_MINIO_ABORT_INCOMPLETE_DAYS:-1}"
RULE_ID="abort-incomplete-multipart-${DAYS}d"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

command -v mc >/dev/null || { echo "缺少 MinIO 客户端 mc（https://min.io/docs/minio/linux/reference/minio-mc.html）" >&2; exit 1; }

if mc ilm rule ls "${ALIAS}/${BUCKET}" 2>/dev/null | grep -q "$RULE_ID"; then
  echo "规则已存在：${RULE_ID} on ${ALIAS}/${BUCKET}"
  exit 0
fi

CMD=(mc ilm rule add "${ALIAS}/${BUCKET}" --id "$RULE_ID" --prefix "$PREFIX" \
  --expire-abort-incomplete-multipart "${DAYS}d")
if [ "$DRY_RUN" -eq 1 ]; then
  printf '[dry-run] %q ' "${CMD[@]}"; echo
  exit 0
fi
"${CMD[@]}"
echo "已添加生命周期规则：${RULE_ID}，前缀 ${PREFIX}，${DAYS} 天后中止未完成分片上传。"
