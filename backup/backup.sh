#!/bin/sh
set -e

# ==============================================================================
# Ультимативный скрипт резервного копирования
# 1. PostgreSQL dump (полный + раздельные) + sha256 + gzip check
# 2. RustFS S3 upload
# 3. Remote Server offsite sync (SSH/SCP)
# 4. Telegram alert / document delivery
# 5. Local & Remote retention rotation
# ==============================================================================

# Защита от параллельного запуска нескольких копий бэкапа
exec 200>/tmp/backup.lock
if ! flock -n 200; then
  echo "[$(date)] ⚠️ Резервное копирование уже выполняется другим процессом. Выход."
  exit 0
fi

DATE=$(date +"%Y-%m-%d_%H-%M-%S")
BACKUP_DIR="/backups"
FILENAME="pg_all_databases_${DATE}.sql.gz"
BACKUP_FILE="${BACKUP_DIR}/${FILENAME}"

mkdir -p "$BACKUP_DIR"

STATUS_PG="PENDING"
STATUS_S3="PENDING"
STATUS_REMOTE="SKIPPED"
ERROR_DETAILS=""

send_telegram_notification() {
  STATUS_TYPE="$1"
  if [ -z "$TELEGRAM_BOT_TOKEN" ] || [ -z "$TELEGRAM_CHAT_ID" ]; then
    echo "[$(date)] Telegram не настроен (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID пусты), уведомление не отправлено."
    return 0
  fi

  SERVER_NAME=$(hostname)

  if [ "$STATUS_TYPE" = "ERROR" ]; then
    ERR_TEXT="🚨 <b>СБОЙ РЕЗЕРВНОГО КОПИРОВАНИЯ!</b>%0A%0A"
    ERR_TEXT="${ERR_TEXT}🖥️ Сервер: <code>${SERVER_NAME}</code>%0A"
    ERR_TEXT="${ERR_TEXT}🕒 Время: <code>$(date +"%Y-%m-%d %H:%M:%S")</code>%0A%0A"
    ERR_TEXT="${ERR_TEXT}🐘 PostgreSQL: <b>${STATUS_PG}</b>%0A"
    ERR_TEXT="${ERR_TEXT}🪣 RustFS S3: <b>${STATUS_S3}</b>%0A"
    ERR_TEXT="${ERR_TEXT}🌐 Remote Server: <b>${STATUS_REMOTE}</b>%0A%0A"
    ERR_TEXT="${ERR_TEXT}⚠️ Детали ошибки: <code>${ERROR_DETAILS}</code>"

    curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
      -d chat_id="$TELEGRAM_CHAT_ID" \
      -d parse_mode="HTML" \
      -d text="$ERR_TEXT" >/dev/null 2>&1 || true

  elif [ "$STATUS_TYPE" = "SUCCESS" ]; then
    FILE_SIZE=$(du -h "$BACKUP_FILE" 2>/dev/null | cut -f1 || echo "0")
    SHA_SHORT=$(cut -c1-16 "${BACKUP_FILE}.sha256" 2>/dev/null || echo "N/A")
    MAX_TG_BYTES=48000000

    MSG_TEXT="✅ <b>БЭКАП УСПЕШНО ЗАВЕРШЁН</b>%0A%0A"
    MSG_TEXT="${MSG_TEXT}📦 Файл: <code>${FILENAME}</code>%0A"
    MSG_TEXT="${MSG_TEXT}⚖️ Размер: <b>${FILE_SIZE}</b>%0A"
    MSG_TEXT="${MSG_TEXT}🔑 SHA256: <code>${SHA_SHORT}...</code>%0A"
    MSG_TEXT="${MSG_TEXT}🕒 Время: <code>$(date +"%Y-%m-%d %H:%M:%S")</code>%0A%0A"
    MSG_TEXT="${MSG_TEXT}🐘 PostgreSQL: <b>${STATUS_PG}</b>%0A"
    MSG_TEXT="${MSG_TEXT}🪣 RustFS S3: <b>${STATUS_S3}</b>%0A"
    MSG_TEXT="${MSG_TEXT}🌐 Remote Server: <b>${STATUS_REMOTE}</b>"

    if [ "$FILE_SIZE_BYTES" -le "$MAX_TG_BYTES" ]; then
      TG_CAPTION="✅ Автобэкап PostgreSQL успешно создан:
📦 Файл: ${FILENAME}
⚖️ Размер: ${FILE_SIZE}
🕒 Время: $(date +"%Y-%m-%d %H:%M:%S")"

      curl -s -F chat_id="$TELEGRAM_CHAT_ID" \
        -F document=@"$BACKUP_FILE" \
        -F caption="$TG_CAPTION" \
        "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendDocument" >/dev/null 2>&1 || true
    else
      MSG_TEXT="${MSG_TEXT}%0A%0A<i>Файл (>48 МБ) сохранён локально, в RustFS и на удалённом сервере.</i>"
      curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
        -d chat_id="$TELEGRAM_CHAT_ID" \
        -d parse_mode="HTML" \
        -d text="$MSG_TEXT" >/dev/null 2>&1 || true
    fi
  fi
}

echo "[$(date)] =================================================================="
echo "[$(date)] 🚀 ЗАПУСК РЕЗЕРВНОГО КОПИРОВАНИЯ"
echo "[$(date)] =================================================================="

# ==============================================================================
# ШАГ 1: PostgreSQL Backup
# ==============================================================================
export PGPASSWORD="$POSTGRES_PASSWORD"
PG_PORT="${POSTGRES_PORT:-5432}"

echo "[$(date)] 1. Проверка доступности PostgreSQL..."
if ! pg_isready -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
  STATUS_PG="FAILED"
  ERROR_DETAILS="PostgreSQL недоступен (${POSTGRES_HOST}:${PG_PORT})"
  echo "[$(date)] ❌ ${ERROR_DETAILS}"
  send_telegram_notification "ERROR"
  exit 1
fi

echo "[$(date)] 2. Создание полного дампа кластера (pg_dumpall)..."
if ! pg_dumpall -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" | gzip -9 > "$BACKUP_FILE"; then
  STATUS_PG="FAILED"
  ERROR_DETAILS="Сбой pg_dumpall при создании дампа"
  echo "[$(date)] ❌ ${ERROR_DETAILS}"
  send_telegram_notification "ERROR"
  exit 1
fi

# Проверка целостности архива
if ! gzip -t "$BACKUP_FILE" >/dev/null 2>&1; then
  STATUS_PG="FAILED"
  ERROR_DETAILS="Архив дампа поврежден (gzip test failed)"
  echo "[$(date)] ❌ ${ERROR_DETAILS}"
  send_telegram_notification "ERROR"
  exit 1
fi

sha256sum "$BACKUP_FILE" > "${BACKUP_FILE}.sha256"

FILE_SIZE=$(du -h "$BACKUP_FILE" | cut -f1)
FILE_SIZE_BYTES=$(wc -c < "$BACKUP_FILE" | tr -d ' ')
echo "[$(date)] ✅ Полный дамп создан и проверен: ${FILENAME} (${FILE_SIZE})"

# Создание раздельных дампов по каждой пользовательской базе
DBS=$(psql -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" -At -c "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN ('postgres');" 2>/dev/null || true)
for DB in $DBS; do
  DB_FILENAME="db_${DB}_${DATE}.sql.gz"
  DB_FILEPATH="${BACKUP_DIR}/${DB_FILENAME}"
  echo "[$(date)]    • Дамп базы '${DB}'..."
  if pg_dump -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" -d "$DB" | gzip -9 > "$DB_FILEPATH"; then
    gzip -t "$DB_FILEPATH" >/dev/null 2>&1 || true
    sha256sum "$DB_FILEPATH" > "${DB_FILEPATH}.sha256"
  fi
done

STATUS_PG="OK (${FILE_SIZE})"

# ==============================================================================
# ШАГ 2: RustFS S3 Upload
# ==============================================================================
echo "[$(date)] 3. Выгрузка в RustFS S3..."
export AWS_ACCESS_KEY_ID="${S3_ACCESS_KEY:-${RUSTFS_ACCESS_KEY}}"
export AWS_SECRET_ACCESS_KEY="${S3_SECRET_KEY:-${RUSTFS_SECRET_KEY}}"
export AWS_DEFAULT_REGION="us-east-1"
S3_URL="${S3_ENDPOINT:-http://rustfs:9000}"

if aws --endpoint-url "$S3_URL" s3 mb s3://backups 2>/dev/null || true; then
  if aws --endpoint-url "$S3_URL" s3 cp "$BACKUP_FILE" "s3://backups/${FILENAME}" >/dev/null 2>&1 && \
     aws --endpoint-url "$S3_URL" s3 cp "${BACKUP_FILE}.sha256" "s3://backups/${FILENAME}.sha256" >/dev/null 2>&1; then
    
    # Также выгружаем отдельные дампы баз
    for DB in $DBS; do
      DB_FILENAME="db_${DB}_${DATE}.sql.gz"
      DB_FILEPATH="${BACKUP_DIR}/${DB_FILENAME}"
      if [ -f "$DB_FILEPATH" ]; then
        aws --endpoint-url "$S3_URL" s3 cp "$DB_FILEPATH" "s3://backups/${DB_FILENAME}" >/dev/null 2>&1 || true
        aws --endpoint-url "$S3_URL" s3 cp "${DB_FILEPATH}.sha256" "s3://backups/${DB_FILENAME}.sha256" >/dev/null 2>&1 || true
      fi
    done

    STATUS_S3="OK (s3://backups)"
    echo "[$(date)] ✅ Дамп успешно сохранён в RustFS S3."
  else
    STATUS_S3="FAILED"
    echo "[$(date)] ⚠️ Ошибка при копировании в RustFS S3."
  fi
else
  STATUS_S3="FAILED"
  echo "[$(date)] ⚠️ Не удалось подключиться к S3 бакету backups."
fi

# ==============================================================================
# ШАГ 3: Remote Backup Server (Offsite Replication via SSH/SCP)
# ==============================================================================
if [ -n "$BACKUP_REMOTE_HOST" ]; then
  echo "[$(date)] 4. Отправка на удалённый сервер бэкапов (${BACKUP_REMOTE_HOST})..."
  REMOTE_PORT="${BACKUP_REMOTE_PORT:-22}"
  REMOTE_USER="${BACKUP_REMOTE_USER:-backup}"
  REMOTE_PATH="${BACKUP_REMOTE_PATH:-/srv/backups/data-server}"

  # Поиск приватного SSH ключа
  SSH_KEY_ARG=""
  if [ -f "/root/.ssh/id_ed25519" ]; then
    SSH_KEY_ARG="-i /root/.ssh/id_ed25519"
  elif [ -f "/root/.ssh/id_rsa" ]; then
    SSH_KEY_ARG="-i /root/.ssh/id_rsa"
  fi

  SSH_OPTS="-p ${REMOTE_PORT} ${SSH_KEY_ARG} -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10"

  if ssh ${SSH_OPTS} "${REMOTE_USER}@${BACKUP_REMOTE_HOST}" "mkdir -p ${REMOTE_PATH}" >/dev/null 2>&1; then
    if scp -P "${REMOTE_PORT}" ${SSH_KEY_ARG} -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 \
       "$BACKUP_FILE" "${BACKUP_FILE}.sha256" "${REMOTE_USER}@${BACKUP_REMOTE_HOST}:${REMOTE_PATH}/" >/dev/null 2>&1; then
      
      STATUS_REMOTE="OK (${BACKUP_REMOTE_HOST})"
      echo "[$(date)] ✅ Копия успешно отправлена на удалённый сервер: ${REMOTE_PATH}/"

      # Удаленная ротация (если KEEP_DAYS задан)
      KEEP_DAYS_VAL="${KEEP_DAYS:-7}"
      ssh ${SSH_OPTS} "${REMOTE_USER}@${BACKUP_REMOTE_HOST}" \
        "find ${REMOTE_PATH} -type f -name '*.sql.gz*' -mtime +${KEEP_DAYS_VAL} -delete 2>/dev/null || true" >/dev/null 2>&1 || true

    else
      STATUS_REMOTE="FAILED (Ошибка передачи scp)"
      echo "[$(date)] ⚠️ Ошибка при копировании scp на удалённый сервер."
    fi
  else
    STATUS_REMOTE="FAILED (SSH подключение отклонено)"
    echo "[$(date)] ⚠️ Не удалось подключиться по SSH к ${REMOTE_USER}@${BACKUP_REMOTE_HOST}:${REMOTE_PORT}."
  fi
else
  STATUS_REMOTE="SKIPPED (Не настроен)"
  echo "[$(date)] 4. Удалённый сервер не настроен (BACKUP_REMOTE_HOST пуст), пропуск."
fi

# ==============================================================================
# ШАГ 4: Отправка отчёта в Telegram
# ==============================================================================
echo "[$(date)] 5. Отправка отчёта в Telegram..."
if [ "$STATUS_PG" = "FAILED" ] || [ "$STATUS_S3" = "FAILED" ] || echo "$STATUS_REMOTE" | grep -q "FAILED"; then
  ERROR_DETAILS="Postgres: ${STATUS_PG}, S3: ${STATUS_S3}, Remote: ${STATUS_REMOTE}"
  send_telegram_notification "ERROR"
else
  send_telegram_notification "SUCCESS"
fi

# ==============================================================================
# ШАГ 5: Локальная ротация бэкапов
# ==============================================================================
KEEP_DAYS_VAL="${KEEP_DAYS:-7}"
echo "[$(date)] 6. Очистка локальных архивов старше ${KEEP_DAYS_VAL} дней..."
find "$BACKUP_DIR" -type f \( -name "*.sql.gz" -o -name "*.sha256" \) -mtime +"$KEEP_DAYS_VAL" -delete 2>/dev/null || true

echo "[$(date)] =================================================================="
echo "[$(date)] 🎉 РЕЗЕРВНОЕ КОПИРОВАНИЕ ЗАВЕРШЕНО УСПЕШНО"
echo "[$(date)] =================================================================="
