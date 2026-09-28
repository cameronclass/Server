#!/usr/bin/env bash
set -e

# ==============================================================================
# Создание S3 бакета через SeaweedFS S3 API
# ==============================================================================

if [ -z "$1" ]; then
  echo "Использование: ./scripts/s3-make-bucket.sh <имя_бакета>"
  echo "Пример:        ./scripts/s3-make-bucket.sh uploads"
  exit 1
fi

BUCKET_NAME="$1"
FILER_URL="http://127.0.0.1:8888/buckets/${BUCKET_NAME}/"

echo "Создание бакета '${BUCKET_NAME}' в S3 хранилище..."
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$FILER_URL" || echo "000")

if [ "$HTTP_CODE" = "200" ] || [ "$HTTP_CODE" = "201" ]; then
  echo "✅ Бакет '${BUCKET_NAME}' успешно создан (HTTP ${HTTP_CODE})!"
  echo "S3 Endpoint: http://127.0.0.1:9000/${BUCKET_NAME}"
  echo "Web Проводник: http://127.0.0.1:8888/buckets/${BUCKET_NAME}/"
elif [ "$HTTP_CODE" = "409" ]; then
  echo "ℹ️ Бакет '${BUCKET_NAME}' уже существует."
else
  echo "⚠️ Ответ сервера: HTTP ${HTTP_CODE}"
fi
