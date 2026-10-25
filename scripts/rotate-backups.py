#!/usr/bin/env python3
import os
import sys
import shutil
import re
import datetime
import argparse

def parse_backup_item(item_name):
    # Match standard timestamp: YYYY-MM-DD_HH-MM-SS
    m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})", item_name)
    if not m:
        return None
    try:
        dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d_%H-%M-%S")
        return m.group(1), dt
    except ValueError:
        return None

def calculate_rotation(items, now=None, keep_days=7, keep_months=12):
    if now is None:
        now = datetime.datetime.now()

    parsed = []
    for item in items:
        res = parse_backup_item(item)
        if res:
            parsed.append((item, res[0], res[1]))

    parsed.sort(key=lambda x: x[2])

    keep = set()
    delete = set()

    recent_cutoff = now - datetime.timedelta(days=keep_days)
    max_history_cutoff = now - datetime.timedelta(days=keep_months * 31)

    older = []
    for item, ts, dt in parsed:
        if dt >= recent_cutoff:
            keep.add(item)
        elif dt < max_history_cutoff:
            delete.add(item)
        else:
            older.append((item, ts, dt))

    # Group older items by (year, month)
    by_month = {}
    for item, ts, dt in older:
        key = (dt.year, dt.month)
        if key not in by_month:
            by_month[key] = []
        by_month[key].append((item, ts, dt))

    for key, monthly in by_month.items():
        # Earliest backup in that calendar month is preserved
        earliest = min(monthly, key=lambda x: x[2])
        keep.add(earliest[0])
        for item, _, _ in monthly:
            if item != earliest[0]:
                delete.add(item)

    return keep, delete

def main():
    parser = argparse.ArgumentParser(description="Rotate GameBis backups (7-day daily + 1 per month for 12 months)")
    parser.add_argument("--backup-dir", required=True, help="Path to directory containing backups")
    parser.add_argument("--keep-days", type=int, default=7, help="Keep all backups within this number of days (default: 7)")
    parser.add_argument("--keep-months", type=int, default=12, help="Keep monthly snapshots for this number of months (default: 12)")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be deleted without deleting")
    args = parser.parse_args()

    if not os.path.exists(args.backup_dir):
        print(f"Directory does not exist: {args.backup_dir}")
        sys.exit(0)

    entries = os.listdir(args.backup_dir)
    # Group directories and archives with the same timestamp
    base_names = set()
    for entry in entries:
        parsed = parse_backup_item(entry)
        if parsed:
            base_names.add(parsed[0])

    if not base_names:
        print("No timestamped backups found.")
        sys.exit(0)

    keep, delete = calculate_rotation(base_names, keep_days=args.keep_days, keep_months=args.keep_months)

    print(f"[Rotation] Total snapshots: {len(base_names)}, Kept: {len(keep)}, Obsolete: {len(delete)}")

    for ts in sorted(list(delete)):
        # Find matching items (folders or .tar.gz files)
        matching = [e for e in entries if e.startswith(ts)]
        for m in matching:
            path = os.path.join(args.backup_dir, m)
            if args.dry_run:
                print(f"[DRY-RUN] Would delete: {path}")
            else:
                try:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                    print(f"[DELETED] {path}")
                except Exception as e:
                    print(f"[ERROR] Failed to delete {path}: {e}", file=sys.stderr)

if __name__ == "__main__":
    main()
