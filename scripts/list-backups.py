#!/usr/bin/env python3
import os
import sys
import datetime
import subprocess

script_dir = os.path.dirname(os.path.realpath(__file__))
root_dir = os.path.dirname(script_dir)
backup_data_dir = os.path.join(root_dir, "backups", "data")

sys.path.insert(0, script_dir)
from rotate_backups import calculate_rotation, parse_backup_item

print("=================================================================")
print("  📦 Резервные копии GameBis (PostgreSQL 18 + Redis 8)")
print("=================================================================")

if not os.path.isdir(backup_data_dir):
    print(f"Каталог резервных копий пока пуст: {backup_data_dir}")
    sys.exit(0)

entries = os.listdir(backup_data_dir)
snapshots = {}
for entry in entries:
    parsed = parse_backup_item(entry)
    if not parsed:
        continue
    ts, dt = parsed
    if ts not in snapshots:
        snapshots[ts] = {"dt": dt, "items": []}
    snapshots[ts]["items"].append(entry)

if not snapshots:
    print("Нет доступных резервных копий.")
    sys.exit(0)

keep, delete = calculate_rotation(list(snapshots.keys()), keep_days=7, keep_months=12)
sorted_ts = sorted(snapshots.keys(), reverse=True)
now = datetime.datetime.now()

print(f"Всего локальных снимков: {len(sorted_ts)}\n")
header = f"{'#':<4} {'Дата и время':<22} {'Размер':<10} {'Состав снимка':<28} {'Статус хранения'}"
print(header)
print("-" * 88)

for idx, ts in enumerate(sorted_ts, start=1):
    info = snapshots[ts]
    dt = info["dt"]
    dir_path = os.path.join(backup_data_dir, ts)
    tar_path = os.path.join(backup_data_dir, f"{ts}.tar.gz")

    size_str = "N/A"
    if os.path.isdir(dir_path):
        total_b = sum(os.path.getsize(os.path.join(dir_path, f)) for f in os.listdir(dir_path) if os.path.isfile(os.path.join(dir_path, f)))
        size_str = f"{total_b / (1024*1024):.1f} MB"
    elif os.path.isfile(tar_path):
        size_str = f"{os.path.getsize(tar_path) / (1024*1024):.1f} MB"

    comps = []
    if os.path.isdir(dir_path):
        files = os.listdir(dir_path)
        if any("portal" in f for f in files): comps.append("portal")
        if any("web" in f for f in files): comps.append("web")
        if any("redis" in f for f in files): comps.append("redis")
        if any("globals" in f for f in files): comps.append("roles")
    comps_str = ", ".join(comps) if comps else "dump+rdb"
    if os.path.isfile(tar_path):
        comps_str += " (+tar.gz)"

    age_days = (now - dt).days
    if age_days < 7:
        status = f"🟢 Активный ({age_days} дн. назад)"
    elif ts in keep:
        status = f"🔵 Месячный архив ({dt.strftime('%m.%Y')})"
    else:
        status = "⚪ Запланирован к ротации"

    row = f"[{idx:<2}] {ts:<22} {size_str:<10} {comps_str:<28} {status}"
    print(row)

print("-" * 88)

try:
    df_out = subprocess.check_output(["df", "-h", root_dir], text=True).splitlines()
    if len(df_out) > 1:
        parts = df_out[1].split()
        disk_free = parts[3]
        disk_used = parts[4]
    else:
        disk_free, disk_used = "N/A", "N/A"
    du_out = subprocess.check_output(["du", "-sh", os.path.join(root_dir, "backups")], text=True, stderr=subprocess.DEVNULL)
    backup_total_size = du_out.split()[0] if du_out else "N/A"
    print(f"\n💾 Занято бэкапами на диске: {backup_total_size} | Свободно на сервере: {disk_free} (занято {disk_used})\n")
except Exception:
    pass

subprocess.run([sys.executable, os.path.join(script_dir, "gdrive-backup.py"), "list"])
print("")
subprocess.run([sys.executable, os.path.join(script_dir, "s3-backup.py"), "list"])
print("=================================================================")
