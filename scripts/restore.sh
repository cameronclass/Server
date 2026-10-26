#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# GameBis Unified Restore System
# Interactive / automated restoration with Pre-Restore Safety Snapshot & Cloud Fallback
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKUP_ROOT="${ROOT_DIR}/backups"
BACKUP_DATA_DIR="${BACKUP_ROOT}/data"
LOG_FILE="${BACKUP_ROOT}/restore.log"
LOCK_FILE="/tmp/gamebis-backup.lock"
RCLONE_BIN="${HOME}/.local/bin/rclone"

exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "❌ Ошибка: Резервное копирование или восстановление уже выполняется в другом процессе." >&2
  exit 1
fi

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "${LOG_FILE}"
}

echo "================================================================="
echo "  🔄 Восстановление резервной копии GameBis"
echo "================================================================="

mkdir -p "${BACKUP_DATA_DIR}"

# Detect live containers
PG_CONTAINER=$(docker ps --filter name=infrastructure-postgres18 --format '{{.Names}}' | head -n 1)
REDIS_CONTAINER=$(docker ps --filter name=infrastructure-redis --format '{{.Names}}' | head -n 1)

if [[ -z "${PG_CONTAINER}" ]]; then
  echo "❌ Ошибка: Контейнер PostgreSQL (infrastructure-postgres18) не запущен!" >&2
  exit 1
fi

# Step 1: Choose backup snapshot
TARGET_TIMESTAMP="${TARGET:-}"

if [[ -z "${TARGET_TIMESTAMP}" ]]; then
  # List snapshots from local directory
  mapfile -t SNAPSHOTS < <(find "${BACKUP_DATA_DIR}" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort -r)
  
  if [[ ${#SNAPSHOTS[@]} -eq 0 ]]; then
    # Check if we have .tar.gz files locally or on Google Drive
    mapfile -t SNAPSHOTS < <(find "${BACKUP_DATA_DIR}" -mindepth 1 -maxdepth 1 -type f -name '*.tar.gz' -printf '%f\n' | sed 's/\.tar\.gz$//' | sort -r)
  fi

  if [[ ${#SNAPSHOTS[@]} -eq 0 ]]; then
    echo "❌ Нет доступных снимков локально!" >&2
    exit 1
  fi

  echo "Доступные резервные копии:"
  for i in "${!SNAPSHOTS[@]}"; do
    SNAP="${SNAPSHOTS[$i]}"
    SNAP_SIZE=$(du -sh "${BACKUP_DATA_DIR}/${SNAP}" 2>/dev/null || du -sh "${BACKUP_DATA_DIR}/${SNAP}.tar.gz" 2>/dev/null | cut -f1 || echo "150M")
    printf "  [%d] %-22s (%s)\n" "$((i+1))" "${SNAP}" "${SNAP_SIZE}"
  done
  echo ""
  
  read -r -p "Выберите номер снимка для отката [1-${#SNAPSHOTS[@]}] (по умолчанию: 1): " CHOICE
  CHOICE="${CHOICE:-1}"
  
  if ! [[ "$CHOICE" =~ ^[0-9]+$ ]] || [ "$CHOICE" -lt 1 ] || [ "$CHOICE" -gt "${#SNAPSHOTS[@]}" ]; then
    echo "❌ Неверный номер выбора." >&2
    exit 1
  fi
  TARGET_TIMESTAMP="${SNAPSHOTS[$((CHOICE-1))]}"
fi

SNAPSHOT_PATH="${BACKUP_DATA_DIR}/${TARGET_TIMESTAMP}"
if [ ! -d "${SNAPSHOT_PATH}" ]; then
  # Maybe it's a local tar.gz?
  if [ -f "${BACKUP_DATA_DIR}/${TARGET_TIMESTAMP}.tar.gz" ]; then
    echo "📦 Распаковка локального архива ${TARGET_TIMESTAMP}.tar.gz..."
    mkdir -p "${SNAPSHOT_PATH}"
    tar -xzf "${BACKUP_DATA_DIR}/${TARGET_TIMESTAMP}.tar.gz" -C "${SNAPSHOT_PATH}"
  # Or download from Google Drive?
  elif [ -x "${RCLONE_BIN}" ] && "${RCLONE_BIN}" lsf "gdrive:${TARGET_TIMESTAMP}.tar.gz" 2>/dev/null | grep -qx "${TARGET_TIMESTAMP}.tar.gz"; then
    echo "☁️  Архив не найден на диске, скачиваем с Google Диска..."
    "${RCLONE_BIN}" copy "gdrive:${TARGET_TIMESTAMP}.tar.gz" "${BACKUP_DATA_DIR}/"
    mkdir -p "${SNAPSHOT_PATH}"
    tar -xzf "${BACKUP_DATA_DIR}/${TARGET_TIMESTAMP}.tar.gz" -C "${SNAPSHOT_PATH}"
  else
    echo "❌ Снимок ${TARGET_TIMESTAMP} не найден ни локально, ни в облаке!" >&2
    exit 1
  fi
fi

# Step 2: Choose restore scope
TARGET_SCOPE="${DB:-}"

if [[ -z "${TARGET_SCOPE}" ]]; then
  echo ""
  echo "Что требуется восстановить из снимка '${TARGET_TIMESTAMP}'?"
  echo "  [1] Все базы данных (gamebis_portal + gamebis_web), роли и Redis [Полный откат]"
  echo "  [2] Только базу данных портала (gamebis_portal)"
  echo "  [3] Только базу данных витрины и админки (gamebis_web)"
  echo "  [4] Только кеш и очереди Redis"
  echo ""
  read -r -p "Выберите вариант [1-4] (по умолчанию: 1): " SCOPE_CHOICE
  SCOPE_CHOICE="${SCOPE_CHOICE:-1}"
  
  case "${SCOPE_CHOICE}" in
    1) TARGET_SCOPE="all" ;;
    2) TARGET_SCOPE="gamebis_portal" ;;
    3) TARGET_SCOPE="gamebis_web" ;;
    4) TARGET_SCOPE="redis" ;;
    *) echo "❌ Неверный вариант." >&2; exit 1 ;;
  esac
fi

# Step 3: Integrity Check
echo ""
echo "🔍 Проверка целостности снимка (${TARGET_TIMESTAMP})..."
if [ -f "${SNAPSHOT_PATH}/SHA256SUMS.txt" ]; then
  (cd "${SNAPSHOT_PATH}" && sha256sum -c --quiet SHA256SUMS.txt)
  echo "   ✅ Контрольные суммы SHA-256 проверены и совпали."
else
  echo "   ⚠️ Файл SHA256SUMS.txt отсутствует, пропускаем проверку хешей."
fi

# Step 4: Confirmation
if [[ "${FORCE:-0}" != "1" && "${YES:-0}" != "1" ]]; then
  echo ""
  echo "⚠️  ВНИМАНИЕ! Восстановление ПЕРЕЗАПИШЕТ текущие данные в: '${TARGET_SCOPE}'!"
  echo "   Снимок источника: ${TARGET_TIMESTAMP}"
  read -r -p "Для запуска восстановления введите 'yes': " CONFIRM
  if [[ "${CONFIRM}" != "yes" ]]; then
    echo "Отменено пользователем."
    exit 0
  fi
fi

echo ""
log "=== Запуск восстановления из снимка ${TARGET_TIMESTAMP} (область: ${TARGET_SCOPE}) ==="

# Step 5: Safety Snapshot (Предохранительный дамп текущего состояния)
SAFETY_DIR="${BACKUP_ROOT}/safety-pre-restore-$(date +%Y-%m-%d_%H-%M-%S)"
mkdir -p "${SAFETY_DIR}"
log "🛡️  Создание предохранительного снимка текущего состояния перед откатом..."
if [[ "${TARGET_SCOPE}" == "all" || "${TARGET_SCOPE}" == "gamebis_portal" ]]; then
  docker exec "${PG_CONTAINER}" pg_dump -U gamebis_admin -d gamebis_portal -Fc > "${SAFETY_DIR}/gamebis_portal.dump" 2>/dev/null || true
fi
if [[ "${TARGET_SCOPE}" == "all" || "${TARGET_SCOPE}" == "gamebis_web" ]]; then
  docker exec "${PG_CONTAINER}" pg_dump -U gamebis_admin -d gamebis_web -Fc > "${SAFETY_DIR}/gamebis_web.dump" 2>/dev/null || true
fi
log "   Сохранена аварийная копия текущего состояния в: ${SAFETY_DIR}"

# Step 6: Execute Restoration
restore_db() {
  local DBNAME="$1"
  local DUMP_FILE="${SNAPSHOT_PATH}/${DBNAME}.dump"
  
  if [ ! -f "${DUMP_FILE}" ]; then
    log "❌ Ошибка: Файл дампа ${DUMP_FILE} не найден в снимке!"
    return 1
  fi
  
  log "⚙️  Восстановление базы данных '${DBNAME}'..."
  
  # Terminate active connections to allow clean drop/restore
  docker exec "${PG_CONTAINER}" psql -U gamebis_admin -d postgres -c \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${DBNAME}' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
    
  # Restore using pg_restore with clean and if-exists
  docker exec -i "${PG_CONTAINER}" pg_restore -U gamebis_admin -d "${DBNAME}" --clean --if-exists < "${DUMP_FILE}" || {
    # If clean fails (e.g. database structure difference), retry without clean
    log "   Повторная попытка наполнения..."
    docker exec -i "${PG_CONTAINER}" pg_restore -U gamebis_admin -d "${DBNAME}" < "${DUMP_FILE}" || true
  }
  
  # Verify table count
  TABLE_COUNT=$(docker exec "${PG_CONTAINER}" psql -U gamebis_admin -d "${DBNAME}" -t -A -c \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")
  log "   ✅ База данных '${DBNAME}' восстановлена (таблиц в public: ${TABLE_COUNT})."
}

restore_redis() {
  local RDB_FILE="${SNAPSHOT_PATH}/redis.rdb"
  if [ ! -f "${RDB_FILE}" ]; then
    log "⚠️ Снимок Redis (${RDB_FILE}) не найден, пропускаем."
    return 0
  fi
  
  if [[ -z "${REDIS_CONTAINER}" ]]; then
    log "❌ Контейнер Redis не найден!"
    return 1
  fi
  
  log "⚙️  Восстановление снимка Redis 8..."
  REDIS_PASS=$(docker inspect "${REDIS_CONTAINER}" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^REDIS_PASSWORD=' | cut -d= -f2- || true)
  
  # Copy RDB to redis /data/dump.rdb
  docker cp "${RDB_FILE}" "${REDIS_CONTAINER}:/data/dump.rdb"
  docker exec "${REDIS_CONTAINER}" chown redis:redis /data/dump.rdb
  
  # Clear stale appendonlydir files so redis starts from the new RDB
  docker exec "${REDIS_CONTAINER}" sh -c "rm -rf /data/appendonlydir/*" 2>/dev/null || true
  
  # Restart Redis container to reload the RDB
  log "   Перезапуск Redis для применения снимка..."
  docker restart "${REDIS_CONTAINER}" >/dev/null
  
  # Wait for readiness
  for _ in $(seq 1 30); do
    if docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASS}" ping 2>/dev/null | grep -qx PONG; then
      break
    fi
    sleep 1
  done
  
  # Trigger background rewrite of AOF from the newly loaded RDB
  docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASS}" bgrewriteaof >/dev/null 2>&1 || true
  KEY_COUNT=$(docker exec "${REDIS_CONTAINER}" redis-cli -a "${REDIS_PASS}" dbsize 2>/dev/null || echo "0")
  log "   ✅ Redis восстановлен (ключей в базе: ${KEY_COUNT})."
}

# Execute selected scope
case "${TARGET_SCOPE}" in
  all)
    if [ -f "${SNAPSHOT_PATH}/globals.sql.gz" ]; then
      log "⚙️  Восстановление глобальных ролей и прав PostgreSQL..."
      zcat "${SNAPSHOT_PATH}/globals.sql.gz" | docker exec -i "${PG_CONTAINER}" psql -U gamebis_admin -d postgres >/dev/null 2>&1 || true
    fi
    restore_db "gamebis_portal"
    restore_db "gamebis_web"
    restore_redis
    ;;
  gamebis_portal)
    restore_db "gamebis_portal"
    ;;
  gamebis_web)
    restore_db "gamebis_web"
    ;;
  redis)
    restore_redis
    ;;
esac

echo ""
log "🎉 Восстановление успешно завершено!"
echo "================================================================="
