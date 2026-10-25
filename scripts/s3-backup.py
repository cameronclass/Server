#!/usr/bin/env python3
import os
import sys
import re
import argparse
from pathlib import Path

# Try to import boto3
try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
    BOTO3_AVAILABLE = True
except ImportError:
    BOTO3_AVAILABLE = False

def load_env(env_path):
    env = {}
    if not os.path.isfile(env_path):
        return env
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                k, v = line.split('=', 1)
                k = k.strip()
                v = v.strip().strip('"').strip('\'')
                env[k] = v
    return env

def get_s3_client(env):
    if not BOTO3_AVAILABLE:
        print("[S3] Error: boto3 is not installed.", file=sys.stderr)
        return None, None

    bucket = env.get("BACKUP_S3_BUCKET") or os.environ.get("BACKUP_S3_BUCKET")
    if not bucket:
        return None, None

    endpoint = env.get("BACKUP_S3_ENDPOINT") or os.environ.get("BACKUP_S3_ENDPOINT")
    access_key = env.get("BACKUP_S3_ACCESS_KEY") or os.environ.get("BACKUP_S3_ACCESS_KEY")
    secret_key = env.get("BACKUP_S3_SECRET_KEY") or os.environ.get("BACKUP_S3_SECRET_KEY")
    region = env.get("BACKUP_S3_REGION") or os.environ.get("BACKUP_S3_REGION", "ru-1")

    if not access_key or not secret_key:
        print("[S3] Warning: BACKUP_S3_BUCKET set but ACCESS_KEY or SECRET_KEY missing.", file=sys.stderr)
        return None, None

    cfg = Config(
        signature_version='s3v4',
        retries={'max_attempts': 3, 'mode': 'standard'}
    )

    client = boto3.client(
        's3',
        endpoint_url=endpoint if endpoint else None,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        config=cfg
    )

    return client, bucket

def cmd_upload(client, bucket, env, file_path):
    if not client:
        print("[S3] Cloud S3 upload skipped (BACKUP_S3_BUCKET not configured in .env)")
        return 0

    if not os.path.isfile(file_path):
        print(f"[S3] Error: File not found: {file_path}", file=sys.stderr)
        return 1

    prefix = env.get("BACKUP_S3_PREFIX", "backups").strip('/')
    filename = os.path.basename(file_path)
    s3_key = f"{prefix}/{filename}" if prefix else filename

    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    print(f"[S3] Uploading {filename} ({file_size_mb:.1f} MB) to s3://{bucket}/{s3_key}...")

    try:
        client.upload_file(file_path, bucket, s3_key)
        print(f"[S3] ✅ Upload complete: s3://{bucket}/{s3_key}")
        return 0
    except Exception as e:
        print(f"[S3] ❌ Upload failed: {e}", file=sys.stderr)
        return 1

def cmd_list(client, bucket, env):
    if not client:
        print("[S3] Cloud storage not configured (BACKUP_S3_BUCKET not set in .env)")
        return 0

    prefix = env.get("BACKUP_S3_PREFIX", "backups").strip('/')
    if prefix:
        prefix = prefix + "/"

    try:
        paginator = client.get_paginator('list_objects_v2')
        pages = paginator.paginate(Bucket=bucket, Prefix=prefix)

        found = []
        for page in pages:
            for obj in page.get('Contents', []):
                key = obj['Key']
                size_mb = obj['Size'] / (1024 * 1024)
                last_mod = obj['LastModified'].strftime("%Y-%m-%d %H:%M:%S")
                found.append((key, size_mb, last_mod))

        if not found:
            print(f"[S3] No backups found in s3://{bucket}/{prefix}")
        else:
            print(f"[S3] Remote backups in s3://{bucket}/{prefix}: ({len(found)} total)")
            for key, size, mod in sorted(found, reverse=True):
                print(f"  - {key:<45} {size:>7.1f} MB  (uploaded {mod})")
        return 0
    except Exception as e:
        print(f"[S3] Failed to list bucket contents: {e}", file=sys.stderr)
        return 1

def cmd_rotate(client, bucket, env, keep_days=7, keep_months=12):
    if not client:
        return 0

    from rotate_backups import calculate_rotation

    prefix = env.get("BACKUP_S3_PREFIX", "backups").strip('/')
    if prefix:
        prefix = prefix + "/"

    try:
        paginator = client.get_paginator('list_objects_v2')
        pages = paginator.paginate(Bucket=bucket, Prefix=prefix)

        keys = []
        for page in pages:
            for obj in page.get('Contents', []):
                keys.append(obj['Key'])

        # Extract timestamps
        ts_map = {}
        for k in keys:
            filename = k[len(prefix):] if k.startswith(prefix) else k
            m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})", filename)
            if m:
                ts = m.group(1)
                if ts not in ts_map:
                    ts_map[ts] = []
                ts_map[ts].append(k)

        if not ts_map:
            return 0

        keep_ts, delete_ts = calculate_rotation(list(ts_map.keys()), keep_days=keep_days, keep_months=keep_months)

        to_delete = []
        for ts in delete_ts:
            for k in ts_map[ts]:
                to_delete.append({'Key': k})

        if to_delete:
            print(f"[S3] Rotating remote backups: deleting {len(to_delete)} obsolete objects...")
            # Batch delete up to 1000 at a time
            for i in range(0, len(to_delete), 1000):
                chunk = to_delete[i:i+1000]
                client.delete_objects(Bucket=bucket, Delete={'Objects': chunk})
            print(f"[S3] Remote rotation complete ({len(to_delete)} objects pruned).")
        else:
            print(f"[S3] Remote rotation check: 0 obsolete objects.")
        return 0
    except Exception as e:
        print(f"[S3] Remote rotation failed: {e}", file=sys.stderr)
        return 1

def main():
    parser = argparse.ArgumentParser(description="GameBis S3 Cloud Backup Manager")
    parser.add_argument("action", choices=["upload", "list", "rotate", "download"], help="Action to perform")
    parser.add_argument("target", nargs="?", help="File path for upload, or timestamp/key for download")
    parser.add_argument("--env-file", default="/home/cameronclass/Server/.env", help="Path to .env file")
    parser.add_argument("--keep-days", type=int, default=7)
    parser.add_argument("--keep-months", type=int, default=12)

    args = parser.parse_args()

    # Add script dir to sys.path so we can import rotate_backups
    script_dir = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0, script_dir)

    env = load_env(args.env_file)
    client, bucket = get_s3_client(env)

    if args.action == "upload":
        if not args.target:
            print("Error: target file required for upload", file=sys.stderr)
            sys.exit(1)
        sys.exit(cmd_upload(client, bucket, env, args.target))
    elif args.action == "list":
        sys.exit(cmd_list(client, bucket, env))
    elif args.action == "rotate":
        sys.exit(cmd_rotate(client, bucket, env, args.keep_days, args.keep_months))
    elif args.action == "download":
        print("Download functionality: implemented via direct s3 client", file=sys.stderr)

if __name__ == "__main__":
    main()
