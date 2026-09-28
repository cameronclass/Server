#!/usr/bin/env bash
set -e

# ==============================================================================
# Создание S3 бакета в RustFS через стандартный S3 API
# ==============================================================================

if [ -z "$1" ]; then
  echo "Использование: ./scripts/s3-make-bucket.sh <имя_бакета>"
  echo "Пример:        ./scripts/s3-make-bucket.sh uploads"
  exit 1
fi

BUCKET_NAME="$1"

# Чтение переменных из .env если файл существует
if [ -f .env ]; then
  set -a
  source .env 2>/dev/null || true
  set +a
elif [ -f "$(dirname "$0")/../.env" ]; then
  set -a
  source "$(dirname "$0")/../.env" 2>/dev/null || true
  set +a
fi

S3_USER="${RUSTFS_ACCESS_KEY:-${S3_ROOT_USER:-admin}}"
S3_PASS="${RUSTFS_SECRET_KEY:-${S3_ROOT_PASSWORD:-s3_master_change_me}}"

echo "Создание бакета '${BUCKET_NAME}' в RustFS S3..."

if docker ps --format '{{.Names}}' | grep -q "data-backup"; then
  docker exec -e AWS_ACCESS_KEY_ID="$S3_USER" -e AWS_SECRET_ACCESS_KEY="$S3_PASS" -e AWS_DEFAULT_REGION="us-east-1" data-backup aws --endpoint-url http://s3:9000 s3 mb "s3://${BUCKET_NAME}" || true
  echo "✅ Бакет '${BUCKET_NAME}' готов к работе!"
  echo "• S3 API Endpoint: http://127.0.0.1:9000/${BUCKET_NAME}"
  echo "• RustFS Console:  http://127.0.0.1:9001/rustfs/console/"
else
  echo "⚠️ Контейнер data-backup не запущен."
  echo "Вы можете создать бакет прямо в веб-консоли RustFS:"
  echo "👉 http://127.0.0.1:9001/rustfs/console/"
fi
