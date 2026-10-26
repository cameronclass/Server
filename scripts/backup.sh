#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# GameBis Unified Backup System
# PostgreSQL 18 + Redis 8 + Auto-Discovery + GFS Rotation (7d + 12m) + Google Drive + S3
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

BACKUP_ROOT="${ROOT_DIR}/backups"
BACKUP_DATA_DIR="${BACKUP_ROOT}/data"
LOG_FILE="${BACKUP_ROOT}/backup.log"
LOCK_FILE="/tmp/gamebis-backup.lock"
TIMESTAMP="$(date +%Y-%m-%d_%H-%M-%S)"
TARGET_DIR="${BACKUP_DATA_DIR}/${TIMESTAMP}"

mkdir -p "${BACKUP_DATA_DIR}"

exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ ERROR: Backup or restore is already running." | tee -a "${LOG_FILE}"
  exit 1
fi

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "${LOG_FILE}"
}

echo "================================================================="
log "▶️  Начало резервного копирования GameBis (${TIMESTAMP})"
echo "================================================================="
mkdir -p "${TARGET_DIR}"

# 1. PostgreSQL 18 Backup
PG_CONTAINER=$(docker ps --filter name=infrastructure-postgres18 --format '{{.Names}}' | head -n 1)
if [[ -z "${PG_CONTAINER}" ]]; then
  log "❌ Ошибка: контейнер PostgreSQL 18 (infrastructure-postgres18) не запущен!"
  exit 1
fi

log "[1/6] Экспорт глобальных ролей и прав PostgreSQL (globals.sql.gz)..."
docker exec "${PG_CONTAINER}" pg_dumpall -U gamebis_admin --globals-only | gzip -9 > "${TARGET_DIR}/globals.sql.gz"
SIZE_GLOBALS=$(du -h "${TARGET_DIR}/globals.sql.gz" | cut -f1)
log "      -> globals.sql.gz (${SIZE_GLOBALS}) готов."

# Auto-discover databases
DATABASES=$(docker exec "${PG_CONTAINER}" psql -U gamebis_admin -d postgres -t -A -c "SELECT datname FROM pg_database WHERE datistemplate = false AND datname NOT IN ('postgres');")

for DB in ${DATABASES}; do
  log "[2/6] Снятие дампа базы данных '${DB}' (сжатый формат pg_dump -Fc)..."
  docker exec "${PG_CONTAINER}" pg_dump -U gamebis_admin -d "${DB}" -Fc > "${TARGET_DIR}/${DB}.dump"
  SIZE_DB=$(du -h "${TARGET_DIR}/${DB}.dump" | cut -f1)
  log "      -> ${DB}.dump (${SIZE_DB}) готов."
done

# 2. Redis 8 Backup
REDIS_CONTAINER=$(docker ps --filter name=infrastructure-redis --format '{{.Names}}' | head -n 1)
if [[ -n "${REDIS_CONTAINER}" ]]; then
  log "[3/6] Снятие снимка Redis 8 (bgsave / redis.rdb)..."
  REDIS_PASS=$(docker inspect "${REDIS_CONTAINER}" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^REDIS_PASSWORD=' | cut -d= -f2- || true)
  
  if [[ -n "${REDIS_PASS}" ]]; then
    docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASS}" bgsave >/dev/null 2>&1 || true
    for _ in $(seq 1 30); do
      IN_PROG=$(docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASS}" info persistence 2>/dev/null | grep 'rdb_bgsave_in_progress:1' || true)
      if [[ -z "${IN_PROG}" ]]; then break; fi
      sleep 1
    done
    docker exec "${REDIS_CONTAINER}" redis-cli --rdb /tmp/dump.rdb -a "${REDIS_PASS}" >/dev/null 2>&1 || true
    docker cp "${REDIS_CONTAINER}:/tmp/dump.rdb" "${TARGET_DIR}/redis.rdb" 2>/dev/null || true
    docker exec "${REDIS_CONTAINER}" rm -f /tmp/dump.rdb 2>/dev/null || true
    SIZE_REDIS=$(du -h "${TARGET_DIR}/redis.rdb" | cut -f1 || echo "0K")
    log "      -> redis.rdb (${SIZE_REDIS}) готов."
  else
    log "      ⚠️ Предупреждение: REDIS_PASSWORD не найден в конфигурации контейнера."
  fi
fi

# 3. Checksums and TAR packaging
log "[4/6] Расчёт контрольных сумм SHA-256 и упаковка архива..."
cd "${TARGET_DIR}"
sha256sum * > SHA256SUMS.txt
cd "${BACKUP_DATA_DIR}"
tar -czf "${TARGET_DIR}.tar.gz" -C "${TARGET_DIR}" .

TOTAL_SIZE=$(du -sh "${TARGET_DIR}" | cut -f1)
TAR_SIZE=$(du -sh "${TARGET_DIR}.tar.gz" | cut -f1)
log "      -> Локальный снимок готов: ${TARGET_DIR} (${TOTAL_SIZE}, архив ${TAR_SIZE})"

# 4. Rotation Policy: keep 7 days + 1 per month for 12 months
log "[5/6] Ротация: сохранение последних 7 дней + 1 копия на каждый месяц (12 мес)..."
python3 "${SCRIPT_DIR}/rotate-backups.py" --backup-dir "${BACKUP_DATA_DIR}" --keep-days 7 --keep-months 12 | while read -r line; do
  log "      ${line}"
done

# 5. Cloud Offsite Backup (Google Drive & S3)
log "[6/6] Отправка в облачные хранилища..."
python3 "${SCRIPT_DIR}/gdrive-backup.py" upload "${TARGET_DIR}.tar.gz" | while read -r line; do
  log "      ${line}"
done
python3 "${SCRIPT_DIR}/gdrive-backup.py" rotate --keep-days 7 --keep-months 12 | while read -r line; do
  log "      ${line}"
done

if [ -f "${ROOT_DIR}/.env" ]; then
  python3 "${SCRIPT_DIR}/s3-backup.py" upload "${TARGET_DIR}.tar.gz" --env-file "${ROOT_DIR}/.env" | while read -r line; do
    log "      ${line}"
  done
  python3 "${SCRIPT_DIR}/s3-backup.py" rotate --env-file "${ROOT_DIR}/.env" --keep-days 7 --keep-months 12 | while read -r line; do
    log "      ${line}"
  done
fi

log "✅ Резервное копирование успешно завершено (${TIMESTAMP})."
echo "================================================================="
