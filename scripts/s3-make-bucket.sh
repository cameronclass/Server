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

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if docker ps --format '{{.Names}}' | grep -qx 'data-garage'; then
  docker exec data-garage /garage bucket create "$BUCKET_NAME"
  echo "Bucket ${BUCKET_NAME} created in Garage. Manage keys via Garage UI."
  exit 0
fi

if docker ps --format '{{.Names}}' | grep -qx 'data-backup'; then
  docker exec data-backup sh -ec '
    export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1
    aws --endpoint-url http://rustfs:9000 s3api head-bucket --bucket "$1" >/dev/null 2>&1 ||
      aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"
  ' sh "$BUCKET_NAME"
elif docker ps --format '{{.Names}}' | grep -qx 'data-rustfs'; then
  S3_KEY=$(sed -n 's/^RUSTFS_ACCESS_KEY=//p' "$ROOT_DIR/.env" 2>/dev/null | tail -n 1 || true)
  S3_SECRET=$(sed -n 's/^RUSTFS_SECRET_KEY=//p' "$ROOT_DIR/.env" 2>/dev/null | tail -n 1 || true)
  [[ -n "$S3_KEY" && -n "$S3_SECRET" ]] || { echo "RUSTFS_ACCESS_KEY/SECRET_KEY missing in .env" >&2; exit 1; }
  docker run --rm --network data-internal \
    -e AWS_ACCESS_KEY_ID="$S3_KEY" \
    -e AWS_SECRET_ACCESS_KEY="$S3_SECRET" \
    -e AWS_DEFAULT_REGION=us-east-1 \
    amazon/aws-cli:latest --endpoint-url http://rustfs:9000 s3 mb "s3://${BUCKET_NAME}"
else
  echo "Neither data-rustfs, data-garage, nor data-backup container is running" >&2
  exit 1
fi

echo "Bucket ${BUCKET_NAME} is ready. Internal S3 endpoint: http://rustfs:9000"
echo "Create a bucket-scoped IAM user in RustFS Console before giving an application access."
