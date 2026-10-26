#!/usr/bin/env python3
import os
import sys
import re
import json
import subprocess
import argparse

RCLONE_BIN = os.path.expanduser("~/.local/bin/rclone")
if not os.path.isfile(RCLONE_BIN):
    RCLONE_BIN = "rclone"

script_dir = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, script_dir)
from rotate_backups import calculate_rotation, parse_backup_item

def is_gdrive_configured():
    try:
        res = subprocess.run([RCLONE_BIN, "listremotes"], capture_output=True, text=True)
        return "gdrive:" in res.stdout
    except Exception:
        return False

def cmd_upload(target_file):
    if not is_gdrive_configured():
        print("[Google Drive] Skipped (gdrive remote not configured in rclone)")
        return 0

    if not os.path.isfile(target_file):
        print(f"[Google Drive] Error: file not found: {target_file}", file=sys.stderr)
        return 1

    filename = os.path.basename(target_file)
    size_mb = os.path.getsize(target_file) / (1024 * 1024)
    print(f"[Google Drive] ☁️  Загрузка {filename} ({size_mb:.1f} MB) на Google Диск...")

    try:
        proc = subprocess.run(
            [RCLONE_BIN, "copy", target_file, "gdrive:", "--stats-one-line", "-v"],
            capture_output=True,
            text=True
        )
        if proc.returncode == 0:
            print(f"[Google Drive] ✅ Успешно загружено на Google Диск: {filename}")
            return 0
        else:
            print(f"[Google Drive] ❌ Ошибка загрузки:\n{proc.stderr}", file=sys.stderr)
            return proc.returncode
    except Exception as e:
        print(f"[Google Drive] ❌ Ошибка: {e}", file=sys.stderr)
        return 1

def cmd_rotate(keep_days=7, keep_months=12):
    if not is_gdrive_configured():
        return 0

    try:
        res = subprocess.run([RCLONE_BIN, "lsf", "gdrive:"], capture_output=True, text=True)
        if res.returncode != 0:
            return res.returncode

        files = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        if not files:
            return 0

        # Map timestamps to remote files
        ts_map = {}
        for f in files:
            parsed = parse_backup_item(f)
            if parsed:
                ts, dt = parsed
                if ts not in ts_map:
                    ts_map[ts] = []
                ts_map[ts].append(f)

        if not ts_map:
            return 0

        keep_ts, delete_ts = calculate_rotation(list(ts_map.keys()), keep_days=keep_days, keep_months=keep_months)

        if not delete_ts:
            print(f"[Google Drive] Ротация: все {len(ts_map)} снимков актуальны.")
            return 0

        print(f"[Google Drive] Ротация: удаление {len(delete_ts)} устаревших архивов...")
        for ts in delete_ts:
            for f in ts_map[ts]:
                subprocess.run([RCLONE_BIN, "deletefile", f"gdrive:{f}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print(f"[Google Drive]   Удалён старый архив: {f}")
        return 0
    except Exception as e:
        print(f"[Google Drive] Ошибка при ротации: {e}", file=sys.stderr)
        return 1

def cmd_list():
    if not is_gdrive_configured():
        print("[Google Drive] Не настроен.")
        return 0

    try:
        proc = subprocess.run([RCLONE_BIN, "lsjson", "gdrive:"], capture_output=True, text=True)
        if proc.returncode != 0:
            print("[Google Drive] Ошибка получения списка.")
            return 0

        items = json.loads(proc.stdout)
        archives = [it for it in items if not it.get("IsDir", False) and it.get("Name", "").endswith(".tar.gz")]

        if not archives:
            print("Google Диск: папка подключена, бэкапов пока нет.")
        else:
            print(f"Google Диск: найдено {len(archives)} удалённых копий:")
            for it in sorted(archives, key=lambda x: x["ModTime"], reverse=True):
                name = it["Name"]
                size_mb = it["Size"] / (1024 * 1024)
                mod = it["ModTime"][:19].replace("T", " ")
                print(f"  ☁️  {name:<36} {size_mb:>7.1f} MB  (загружен {mod})")
        return 0
    except Exception as e:
        print(f"[Google Drive] Ошибка: {e}")
        return 0

def main():
    parser = argparse.ArgumentParser(description="Google Drive Backup Manager via rclone")
    parser.add_argument("action", choices=["upload", "rotate", "list"])
    parser.add_argument("target", nargs="?", help="File to upload")
    parser.add_argument("--keep-days", type=int, default=7)
    parser.add_argument("--keep-months", type=int, default=12)

    args = parser.parse_args()

    if args.action == "upload":
        if not args.target:
            sys.exit(1)
        sys.exit(cmd_upload(args.target))
    elif args.action == "rotate":
        sys.exit(cmd_rotate(args.keep_days, args.keep_months))
    elif args.action == "list":
        sys.exit(cmd_list())

if __name__ == "__main__":
    main()
