#!/usr/bin/env bash
set -euo pipefail

BUCKET_NAME="${1:-}"
if [ "$#" -ne 1 ] || [ "${#BUCKET_NAME}" -lt 3 ] || [ "${#BUCKET_NAME}" -gt 63 ] || ! [[ "$BUCKET_NAME" =~ ^[a-z0-9][a-z0-9.-]*[a-z0-9]$ ]] || [[ "$BUCKET_NAME" == *..* ]] || [[ "$BUCKET_NAME" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Usage: $0 <lowercase-bucket-name>" >&2
  exit 1
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: this helper needs access to Docker." >&2
  exit 1
fi
if ! docker ps --format '{{.Names}}' | grep -qx 'data-backup'; then
  echo "Backup container data-backup is not running" >&2
  exit 1
fi

docker exec data-backup sh -ec '
  export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1
  aws --endpoint-url http://rustfs:9000 s3api head-bucket --bucket "$1" >/dev/null 2>&1 ||
    aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"
' sh "$BUCKET_NAME"
echo "Bucket ${BUCKET_NAME} is ready. Dokploy endpoint: http://rustfs:9000"
echo "Create a bucket-scoped RustFS user before giving an application access."
