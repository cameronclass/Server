#!/usr/bin/env bash
set -euo pipefail
umask 077

# ==============================================================================
# GameBis Unified Backup System
# PostgreSQL 18 + Redis 8 + Portal2 Media/Support Volumes + GFS Rotation + Cloud
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

BACKUP_ROOT="${ROOT_DIR}/backups"
BACKUP_DATA_DIR="${BACKUP_ROOT}/data"
LOG_FILE="${BACKUP_ROOT}/backup.log"
LOCK_FILE="/tmp/gamebis-backup.lock"
TIMESTAMP="$(date +%Y-%m-%d_%H-%M-%S)"
TARGET_DIR="${BACKUP_DATA_DIR}/${TIMESTAMP}"
MIN_FREE_MB="${MIN_FREE_MB:-2048}"

mkdir -p "${BACKUP_DATA_DIR}"
chmod 700 "${BACKUP_DATA_DIR}"

exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ ERROR: Backup or restore is already running." | tee -a "${LOG_FILE}"
  exit 1
fi

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "${LOG_FILE}"
}

FREE_MB="$(df -Pm "${BACKUP_DATA_DIR}" | awk 'NR==2 {print $4}')"
if [[ -z "${FREE_MB}" || "${FREE_MB}" -lt "${MIN_FREE_MB}" ]]; then
  log "❌ Ошибка: недостаточно свободного места для бэкапа (${FREE_MB:-0} MiB < ${MIN_FREE_MB} MiB)."
  exit 1
fi

echo "================================================================="
log "▶️  Начало резервного копирования GameBis (${TIMESTAMP}), свободно ${FREE_MB} MiB"
echo "================================================================="
mkdir -p "${TARGET_DIR}"
chmod 700 "${TARGET_DIR}"

# 1. PostgreSQL 18 Backup
PG_CONTAINER=$(docker ps --filter name=infrastructure-postgres18 --format '{{.Names}}' | head -n 1)
if [[ -z "${PG_CONTAINER}" ]]; then
  log "❌ Ошибка: контейнер PostgreSQL 18 (infrastructure-postgres18) не запущен!"
  exit 1
fi

log "[1/7] Экспорт глобальных ролей и прав PostgreSQL (globals.sql.gz)..."
docker exec "${PG_CONTAINER}" pg_dumpall -U gamebis_admin --globals-only | gzip -9 > "${TARGET_DIR}/globals.sql.gz"
chmod 600 "${TARGET_DIR}/globals.sql.gz"
SIZE_GLOBALS=$(du -h "${TARGET_DIR}/globals.sql.gz" | cut -f1)
log "      -> globals.sql.gz (${SIZE_GLOBALS}) готов."

# Auto-discover databases
DATABASES=$(docker exec "${PG_CONTAINER}" psql -U gamebis_admin -d postgres -t -A -c "SELECT datname FROM pg_database WHERE datistemplate = false AND datname NOT IN ('postgres');")

LEGACY_FROZEN_DBS="${BACKUP_LEGACY_FROZEN_DBS:-gamebis_portal gamebis_web gamebis_support gamebis_ai}"
DAY_OF_MONTH="$(date +%d)"
for DB in ${DATABASES}; do
  if [[ "${DAY_OF_MONTH}" != "01" && " ${LEGACY_FROZEN_DBS} " == *" ${DB} "* ]]; then
    log "[2/7] Пропуск замороженной архивной БД '${DB}' (полный архив снимается 1-го числа месяца)."
    continue
  fi
  log "[2/7] Снятие дампа базы данных '${DB}' (сжатый формат pg_dump -Fc)..."
  docker exec "${PG_CONTAINER}" pg_dump -U gamebis_admin -d "${DB}" -Fc > "${TARGET_DIR}/${DB}.dump"
  chmod 600 "${TARGET_DIR}/${DB}.dump"
  SIZE_DB=$(du -h "${TARGET_DIR}/${DB}.dump" | cut -f1)
  log "      -> ${DB}.dump (${SIZE_DB}) готов."
done

# 2. Redis 8 Backup (REDISCLI_AUTH env var — zero CLI-arg passwords)
REDIS_CONTAINER=$(docker ps --filter name=infrastructure-redis --format '{{.Names}}' | head -n 1)
REDIS_PASS=""
if [[ -n "${REDIS_CONTAINER}" ]]; then
  log "[3/7] Снятие снимка Redis 8 (bgsave / redis.rdb)..."
  REDIS_PASS=$(docker inspect "${REDIS_CONTAINER}" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^REDIS_PASSWORD=' | cut -d= -f2- || true)

  if [[ -n "${REDIS_PASS}" ]]; then
    docker exec -e REDISCLI_AUTH="${REDIS_PASS}" "${REDIS_CONTAINER}" redis-cli bgsave >/dev/null 2>&1 || true
    for _ in $(seq 1 30); do
      IN_PROG=$(docker exec -e REDISCLI_AUTH="${REDIS_PASS}" "${REDIS_CONTAINER}" redis-cli info persistence 2>/dev/null | grep 'rdb_bgsave_in_progress:1' || true)
      if [[ -z "${IN_PROG}" ]]; then break; fi
      sleep 1
    done
    docker exec -e REDISCLI_AUTH="${REDIS_PASS}" "${REDIS_CONTAINER}" redis-cli --rdb /tmp/dump.rdb >/dev/null 2>&1 || true
    docker cp "${REDIS_CONTAINER}:/tmp/dump.rdb" "${TARGET_DIR}/redis.rdb" 2>/dev/null || true
    docker exec "${REDIS_CONTAINER}" rm -f /tmp/dump.rdb 2>/dev/null || true
    if [[ -f "${TARGET_DIR}/redis.rdb" ]]; then
      chmod 600 "${TARGET_DIR}/redis.rdb"
    fi
    SIZE_REDIS=$(du -h "${TARGET_DIR}/redis.rdb" 2>/dev/null | cut -f1 || echo "0K")
    log "      -> redis.rdb (${SIZE_REDIS}) готов."
  else
    log "      ⚠️ Предупреждение: REDIS_PASSWORD не найден в конфигурации контейнера."
  fi
fi

# 3. Portal2 Docker Volumes (media + support uploads, fail-loud inspect + hardened read-only tar)
log "[4/7] Архивация томов portal2 (media и support-uploads)..."
ARCHIVE_IMAGE="postgres:18-alpine"
if docker image inspect alpine:3.20 >/dev/null 2>&1; then
  ARCHIVE_IMAGE="alpine:3.20"
fi
PORTAL2_VOLUMES=(
  "portal2gamebisru_portal2_media:portal2_media.tar.gz"
  "portal2gamebisru_portal2_support_uploads:portal2_support_uploads.tar.gz"
)
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
for ENTRY in "${PORTAL2_VOLUMES[@]}"; do
  VOL_NAME="${ENTRY%%:*}"
  OUT_FILE="${ENTRY##*:}"
  if ! docker volume inspect "${VOL_NAME}" >/dev/null 2>&1; then
    log "❌ Ошибка: обязательный Docker-том '${VOL_NAME}' не найден!"
    exit 1
  fi
  docker run --rm --network none --cap-drop ALL --cap-add DAC_READ_SEARCH --security-opt no-new-privileges \
    --entrypoint "" \
    -v "${VOL_NAME}:/src:ro" \
    "${ARCHIVE_IMAGE}" \
    tar -czf - -C /src . > "${TARGET_DIR}/${OUT_FILE}"
  chown "${HOST_UID}:${HOST_GID}" "${TARGET_DIR}/${OUT_FILE}"
  chmod 600 "${TARGET_DIR}/${OUT_FILE}"
  VOL_SIZE=$(du -h "${TARGET_DIR}/${OUT_FILE}" | cut -f1)
  log "      -> ${OUT_FILE} (${VOL_SIZE}) готов."
done

# 4. Checksums and TAR packaging
log "[5/7] Расчёт контрольных сумм SHA-256 и упаковка архива..."
cd "${TARGET_DIR}"
sha256sum * > SHA256SUMS.txt
chmod 600 SHA256SUMS.txt
cd "${BACKUP_DATA_DIR}"
tar -czf "${TARGET_DIR}.tar.gz" -C "${TARGET_DIR}" .
chmod 600 "${TARGET_DIR}.tar.gz"
tar -tzf "${TARGET_DIR}.tar.gz" >/dev/null
TAR_SIZE=$(du -sh "${TARGET_DIR}.tar.gz" | cut -f1)
rm -rf "${TARGET_DIR}"
log "      -> Локальный архив проверен и готов: ${TARGET_DIR}.tar.gz (${TAR_SIZE}); временная папка очищена."

# 5. Rotation Policy: keep 7 days + 1 per month for 12 months
log "[6/7] Ротация: сохранение последних 7 дней + 1 копия на каждый месяц (12 мес)..."
python3 "${SCRIPT_DIR}/rotate-backups.py" --backup-dir "${BACKUP_DATA_DIR}" --keep-days 7 --keep-months 12 | while read -r line; do
  log "      ${line}"
done

# 6. Cloud Offsite Backup (S3 primary + optional Google Drive — never fail-block each other)
log "[7/7] Отправка в облачные хранилища..."
if [ -f "${ROOT_DIR}/.env" ]; then
  if python3 "${SCRIPT_DIR}/s3-backup.py" upload "${TARGET_DIR}.tar.gz" --env-file "${ROOT_DIR}/.env" 2>&1 | while read -r line; do log "      ${line}"; done; then
    python3 "${SCRIPT_DIR}/s3-backup.py" rotate --env-file "${ROOT_DIR}/.env" --keep-days 7 --keep-months 12 2>&1 | while read -r line; do log "      ${line}"; done || true
  else
    log "      ⚠️ Ошибка отправки в S3 (локальный архив сохранён)."
  fi
fi

if [[ "${BACKUP_GDRIVE_ENABLED:-false}" == "true" ]]; then
  if python3 "${SCRIPT_DIR}/gdrive-backup.py" upload "${TARGET_DIR}.tar.gz" 2>&1 | while read -r line; do log "      ${line}"; done; then
    python3 "${SCRIPT_DIR}/gdrive-backup.py" rotate --keep-days 7 --keep-months 12 2>&1 | while read -r line; do log "      ${line}"; done || true
  else
    log "      ⚠️ Google Drive недоступен (локальный и S3 бэкапы не затронуты)."
  fi
else
  log "      [Google Drive] Отключён (BACKUP_GDRIVE_ENABLED=false); облачная копия идёт в S3."
fi

# Publish nightly backup telemetry into Portal2 Redis DB /2 (zero CLI-arg passwords)
if [[ -n "${REDIS_CONTAINER}" && -n "${REDIS_PASS}" ]]; then
  COMPLETED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  STATUS_JSON="{\"configured\":true,\"status\":\"ok\",\"lastBackupAt\":\"${COMPLETED_AT}\",\"timestamp\":\"${TIMESTAMP}\",\"archiveSize\":\"${TAR_SIZE}\",\"volumes\":[\"portal2gamebisru_portal2_media\",\"portal2gamebisru_portal2_support_uploads\"]}"
  docker exec -e REDISCLI_AUTH="${REDIS_PASS}" "${REDIS_CONTAINER}" \
    redis-cli -n 2 SET portal2:ops:backup_status "${STATUS_JSON}" >/dev/null 2>&1 || true
  log "      -> Обновлён статус бэкапа в Redis DB /2 (portal2:ops:backup_status)."
fi

log "✅ Резервное копирование успешно завершено (${TIMESTAMP})."
echo "================================================================="
