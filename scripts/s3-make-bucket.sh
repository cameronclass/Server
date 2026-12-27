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

if docker ps --format '{{.Names}}' | grep -qx 'data-garage'; then
  docker exec data-garage sh -ec '/garage bucket info "$1" >/dev/null 2>&1 || /garage bucket create "$1"' sh "$BUCKET_NAME"
  echo "Bucket ${BUCKET_NAME} is ready in Garage (http://garage:3900). Manage keys via Garage UI."
  exit 0
fi

if docker ps --format '{{.Names}}' | grep -qx 'data-rustfs'; then
  docker exec data-rustfs sh -ec '
    export HOME=/tmp
    rc alias set local http://127.0.0.1:9000 "$RUSTFS_ACCESS_KEY" "$RUSTFS_SECRET_KEY" >/dev/null
    rc ls "local/$1" >/dev/null 2>&1 || rc mb "local/$1"
  ' sh "$BUCKET_NAME"
elif docker ps --format '{{.Names}}' | grep -qx 'data-backup'; then
  docker exec data-backup sh -ec '
    export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1
    aws --endpoint-url http://rustfs:9000 s3api head-bucket --bucket "$1" >/dev/null 2>&1 ||
      aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"
  ' sh "$BUCKET_NAME"
else
  echo "Neither data-rustfs, data-garage, nor data-backup container is running" >&2
  exit 1
fi

echo "Bucket ${BUCKET_NAME} is ready. Internal S3 endpoint: http://rustfs:9000"
echo "Create a bucket-scoped IAM user in RustFS Console before giving an application access."
