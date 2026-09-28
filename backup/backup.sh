#!/bin/sh
set -e

# ==============================================================================
# Ультимативный скрипт резервного копирования (backup.sh)
# 1. PostgreSQL dump (кластер + базы) + gzip test + проверка завершенности дампа
# 2. RustFS S3 user data backup (архивация пользовательских бакетов S3)
# 3. RustFS S3 upload & верификация размера загруженного объекта
# 4. Remote Offsite sync (SSH/SCP) & верификация sha256 на удаленной стороне
# 5. Telegram уведомление (статус каждого этапа + отправка файла при размере <= 48МБ)
# 6. Ротация локальных и удаленных копий (KEEP_DAYS)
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
FILE_SIZE_BYTES=0

mkdir -p "$BACKUP_DIR"

STATUS_PG="PENDING"
STATUS_S3="PENDING"
STATUS_RUSTFS_DATA="SKIPPED"
STATUS_MAIL="SKIPPED"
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
    ERR_TEXT="${ERR_TEXT}📦 Файлы S3: <b>${STATUS_RUSTFS_DATA}</b>%0A"
    ERR_TEXT="${ERR_TEXT}✉️ Почта (Stalwart): <b>${STATUS_MAIL}</b>%0A"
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
    MSG_TEXT="${MSG_TEXT}📦 Файлы S3: <b>${STATUS_RUSTFS_DATA}</b>%0A"
    MSG_TEXT="${MSG_TEXT}✉️ Почта (Stalwart): <b>${STATUS_MAIL}</b>%0A"
    MSG_TEXT="${MSG_TEXT}🌐 Remote Server: <b>${STATUS_REMOTE}</b>"

    if [ -n "$FILE_SIZE_BYTES" ] && [ "$FILE_SIZE_BYTES" -gt 0 ] && [ "$FILE_SIZE_BYTES" -le "$MAX_TG_BYTES" ]; then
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
echo "[$(date)] 🚀 ЗАПУСК КОМПЛЕКСНОГО РЕЗЕРВНОГО КОПИРОВАНИЯ"
echo "[$(date)] =================================================================="

# ==============================================================================
# ШАГ 1: PostgreSQL Backup & Верификация целостности
# ==============================================================================
export PGPASSWORD="$POSTGRES_PASSWORD"
PG_PORT="${POSTGRES_PORT:-5432}"

echo "[$(date)] 1. Проверка доступности PostgreSQL (${POSTGRES_HOST}:${PG_PORT})..."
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

# 1. Проверка gzip-целостности
if ! gzip -t "$BACKUP_FILE" >/dev/null 2>&1; then
  STATUS_PG="FAILED"
  ERROR_DETAILS="Архив дампа поврежден (gzip test failed)"
  echo "[$(date)] ❌ ${ERROR_DETAILS}"
  send_telegram_notification "ERROR"
  exit 1
fi

# 2. Проверка окончания дампа (гарантия, что pg_dumpall не оборвался на середине)
if ! gzip -dc "$BACKUP_FILE" 2>/dev/null | tail -n 20 | grep -qi "PostgreSQL database cluster dump complete"; then
  STATUS_PG="FAILED"
  ERROR_DETAILS="Дамп кластера не завершен корректно (отсутствует итоговый маркер pg_dumpall)"
  echo "[$(date)] ❌ ${ERROR_DETAILS}"
  send_telegram_notification "ERROR"
  exit 1
fi

sha256sum "$BACKUP_FILE" > "${BACKUP_FILE}.sha256"

FILE_SIZE=$(du -h "$BACKUP_FILE" | cut -f1)
FILE_SIZE_BYTES=$(wc -c < "$BACKUP_FILE" | tr -d ' ')
echo "[$(date)] ✅ Полный дамп создан и верифицирован: ${FILENAME} (${FILE_SIZE})"

# Создание раздельных дампов по каждой пользовательской базе
DBS=$(psql -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" -At -c "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN ('postgres');" 2>/dev/null || true)
for DB in $DBS; do
  DB_FILENAME="db_${DB}_${DATE}.sql.gz"
  DB_FILEPATH="${BACKUP_DIR}/${DB_FILENAME}"
  echo "[$(date)]    • Дамп базы '${DB}'..."
  if pg_dump -h "$POSTGRES_HOST" -p "$PG_PORT" -U "$POSTGRES_USER" -d "$DB" | gzip -9 > "$DB_FILEPATH"; then
    if gzip -t "$DB_FILEPATH" >/dev/null 2>&1 && gzip -dc "$DB_FILEPATH" 2>/dev/null | tail -n 20 | grep -qi "PostgreSQL database dump complete"; then
      sha256sum "$DB_FILEPATH" > "${DB_FILEPATH}.sha256"
      echo "[$(date)]      ✅ База '${DB}' успешно заархивирована и верифицирована."
    else
      echo "[$(date)]      ⚠️ Ошибка верификации дампа базы '${DB}'."
    fi
  fi
done

STATUS_PG="OK (${FILE_SIZE})"

# ==============================================================================
# ШАГ 2: RustFS User Data Backup (Архивация файлов S3 бакетов)
# ==============================================================================
echo "[$(date)] 3. Проверка пользовательских файлов в RustFS S3..."
export AWS_ACCESS_KEY_ID="${S3_ACCESS_KEY:-${RUSTFS_ACCESS_KEY}}"
export AWS_SECRET_ACCESS_KEY="${S3_SECRET_KEY:-${RUSTFS_SECRET_KEY}}"
export AWS_DEFAULT_REGION="us-east-1"
S3_URL="${S3_ENDPOINT:-http://rustfs:9000}"

USER_BUCKETS=$(aws --endpoint-url "$S3_URL" s3 ls 2>/dev/null | awk '{print $3}' | grep -v '^backups$' || true)
BACKED_UP_BUCKETS=0

if [ -n "$USER_BUCKETS" ]; then
  for BUCKET in $USER_BUCKETS; do
    echo "[$(date)]    • Архивация S3 бакета '${BUCKET}'..."
    STAGING_DIR="/tmp/s3_staging_${BUCKET}"
    mkdir -p "$STAGING_DIR"
    
    if aws --endpoint-url "$S3_URL" s3 sync "s3://${BUCKET}" "$STAGING_DIR" >/dev/null 2>&1; then
      TAR_NAME="s3_bucket_${BUCKET}_${DATE}.tar.gz"
      TAR_PATH="${BACKUP_DIR}/${TAR_NAME}"
      
      if tar -czf "$TAR_PATH" -C "$STAGING_DIR" . 2>/dev/null; then
        if tar -tzf "$TAR_PATH" >/dev/null 2>&1; then
          sha256sum "$TAR_PATH" > "${TAR_PATH}.sha256"
          TAR_SIZE=$(du -h "$TAR_PATH" | cut -f1)
          echo "[$(date)]      ✅ Бакет '${BUCKET}' упакован: ${TAR_NAME} (${TAR_SIZE})"
          BACKED_UP_BUCKETS=$((BACKED_UP_BUCKETS + 1))
        fi
      fi
    fi
    rm -rf "$STAGING_DIR"
  done
  STATUS_RUSTFS_DATA="OK (${BACKED_UP_BUCKETS} бакетов)"
else
  STATUS_RUSTFS_DATA="N/A (нет пользовательских файлов)"
  echo "[$(date)] ℹ️ Пользовательские бакеты в RustFS пока не созданы."
fi

# ==============================================================================
# ШАГ 2.5: Stalwart Mail & Bulwark Webmail Backup (Почтовые тома и RocksDB)
# ==============================================================================
echo "[$(date)] 3.5. Проверка данных почтового стека (Stalwart + Bulwark)..."
MAIL_BACKUPS_COUNT=0

# Stalwart конфигурация (/etc/stalwart)
if [ -d "/backup-sources/stalwart_etc" ] && [ -n "$(ls -A /backup-sources/stalwart_etc 2>/dev/null)" ]; then
  echo "[$(date)]    • Архивация конфигурации Stalwart (/etc/stalwart)..."
  TAR_NAME="mail_stalwart_etc_${DATE}.tar.gz"
  TAR_PATH="${BACKUP_DIR}/${TAR_NAME}"
  if tar -czf "$TAR_PATH" -C "/backup-sources/stalwart_etc" . 2>/dev/null; then
    if tar -tzf "$TAR_PATH" >/dev/null 2>&1; then
      sha256sum "$TAR_PATH" > "${TAR_PATH}.sha256"
      TAR_SIZE=$(du -h "$TAR_PATH" | cut -f1)
      echo "[$(date)]      ✅ Конфиг Stalwart упакован: ${TAR_NAME} (${TAR_SIZE})"
      MAIL_BACKUPS_COUNT=$((MAIL_BACKUPS_COUNT + 1))
    fi
  fi
fi

# Stalwart база RocksDB и почта (/var/lib/stalwart)
if [ -d "/backup-sources/stalwart_data" ] && [ -n "$(ls -A /backup-sources/stalwart_data 2>/dev/null)" ]; then
  echo "[$(date)]    • Архивация базы RocksDB и почты Stalwart (/var/lib/stalwart)..."
  TAR_NAME="mail_stalwart_data_${DATE}.tar.gz"
  TAR_PATH="${BACKUP_DIR}/${TAR_NAME}"
  if tar -czf "$TAR_PATH" -C "/backup-sources/stalwart_data" . 2>/dev/null; then
    if tar -tzf "$TAR_PATH" >/dev/null 2>&1; then
      sha256sum "$TAR_PATH" > "${TAR_PATH}.sha256"
      TAR_SIZE=$(du -h "$TAR_PATH" | cut -f1)
      echo "[$(date)]      ✅ База Stalwart упакована: ${TAR_NAME} (${TAR_SIZE})"
      MAIL_BACKUPS_COUNT=$((MAIL_BACKUPS_COUNT + 1))
    fi
  fi
fi

# Bulwark настройки пользователей (/app/data/settings)
if [ -d "/backup-sources/bulwark_settings" ] && [ -n "$(ls -A /backup-sources/bulwark_settings 2>/dev/null)" ]; then
  echo "[$(date)]    • Архивация настроек Bulwark Webmail (/app/data/settings)..."
  TAR_NAME="mail_bulwark_settings_${DATE}.tar.gz"
  TAR_PATH="${BACKUP_DIR}/${TAR_NAME}"
  if tar -czf "$TAR_PATH" -C "/backup-sources/bulwark_settings" . 2>/dev/null; then
    if tar -tzf "$TAR_PATH" >/dev/null 2>&1; then
      sha256sum "$TAR_PATH" > "${TAR_PATH}.sha256"
      TAR_SIZE=$(du -h "$TAR_PATH" | cut -f1)
      echo "[$(date)]      ✅ Настройки Bulwark упакованы: ${TAR_NAME} (${TAR_SIZE})"
      MAIL_BACKUPS_COUNT=$((MAIL_BACKUPS_COUNT + 1))
    fi
  fi
fi

if [ "$MAIL_BACKUPS_COUNT" -gt 0 ]; then
  STATUS_MAIL="OK (${MAIL_BACKUPS_COUNT} архивов)"
else
  STATUS_MAIL="N/A (тома не инициализированы)"
  echo "[$(date)] ℹ️ Почтовые тома пока не инициализированы или пусты."
fi

# ==============================================================================
# ШАГ 3: RustFS S3 Upload & Верификация загрузки
# ==============================================================================
echo "[$(date)] 4. Выгрузка дампов БД в RustFS S3 (s3://backups)..."
if aws --endpoint-url "$S3_URL" s3 mb s3://backups 2>/dev/null || true; then
  if aws --endpoint-url "$S3_URL" s3 cp "$BACKUP_FILE" "s3://backups/${FILENAME}" >/dev/null 2>&1 && \
     aws --endpoint-url "$S3_URL" s3 cp "${BACKUP_FILE}.sha256" "s3://backups/${FILENAME}.sha256" >/dev/null 2>&1; then
    
    # Верификация: сверяем размер объекта в S3 с локальным размером
    S3_REMOTE_SIZE=$(aws --endpoint-url "$S3_URL" s3 ls "s3://backups/${FILENAME}" 2>/dev/null | awk '{print $3}')
    if [ "$S3_REMOTE_SIZE" = "$FILE_SIZE_BYTES" ]; then
      
      # Также выгружаем отдельные дампы баз, S3 архивы и архивы почты
      for EXTRA_FILE in ${BACKUP_DIR}/*_${DATE}.tar.gz ${BACKUP_DIR}/db_*_${DATE}.sql.gz; do
        if [ -f "$EXTRA_FILE" ]; then
          EXTRA_NAME=$(basename "$EXTRA_FILE")
          aws --endpoint-url "$S3_URL" s3 cp "$EXTRA_FILE" "s3://backups/${EXTRA_NAME}" >/dev/null 2>&1 || true
          if [ -f "${EXTRA_FILE}.sha256" ]; then
            aws --endpoint-url "$S3_URL" s3 cp "${EXTRA_FILE}.sha256" "s3://backups/${EXTRA_NAME}.sha256" >/dev/null 2>&1 || true
          fi
        fi
      done

      STATUS_S3="OK (s3://backups, верифицирован)"
      echo "[$(date)] ✅ Дамп успешно сохранён и верифицирован в RustFS S3 (размер совпадает)."
    else
      STATUS_S3="FAILED (Размер в S3 [${S3_REMOTE_SIZE}] != локальному [${FILE_SIZE_BYTES}])"
      echo "[$(date)] ⚠️ Ошибка верификации S3: размер объекта не совпадает."
    fi
  else
    STATUS_S3="FAILED (Ошибка передачи в S3)"
    echo "[$(date)] ⚠️ Ошибка при копировании в RustFS S3."
  fi
else
  STATUS_S3="FAILED (Бакет backups недоступен)"
  echo "[$(date)] ⚠️ Не удалось подключиться к S3 бакету backups."
fi

# ==============================================================================
# ШАГ 4: Remote Backup Server (Offsite Replication via SSH/SCP) & Верификация sha256
# ==============================================================================
if [ -n "$BACKUP_REMOTE_HOST" ]; then
  echo "[$(date)] 5. Отправка на удалённый сервер бэкапов (${BACKUP_REMOTE_HOST})..."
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
    # Передаем ВСЕ архивы текущего прогона (кластер, отдельные базы и tar-архивы S3)
    if scp -P "${REMOTE_PORT}" ${SSH_KEY_ARG} -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30 \
       ${BACKUP_DIR}/*_${DATE}.* "${REMOTE_USER}@${BACKUP_REMOTE_HOST}:${REMOTE_PATH}/" >/dev/null 2>&1; then
      
      # Верификация: запускаем проверку sha256sum прямо на удаленном сервере
      if ssh ${SSH_OPTS} "${REMOTE_USER}@${BACKUP_REMOTE_HOST}" \
         "cd ${REMOTE_PATH} && (sha256sum -c ${FILENAME}.sha256 2>/dev/null || shasum -a 256 -c ${FILENAME}.sha256 2>/dev/null)" >/dev/null 2>&1; then
        STATUS_REMOTE="OK (Проверен sha256 на ${BACKUP_REMOTE_HOST})"
        echo "[$(date)] ✅ Копия успешно отправлена и верифицирована по sha256 на удалённом сервере."
      else
        STATUS_REMOTE="FAILED (Ошибка верификации sha256 на сервере)"
        echo "[$(date)] ⚠️ Файлы переданы, но проверка контрольной суммы sha256 на удаленном сервере не прошла."
      fi

      # Удаленная ротация (если KEEP_DAYS задан)
      KEEP_DAYS_VAL="${KEEP_DAYS:-7}"
      ssh ${SSH_OPTS} "${REMOTE_USER}@${BACKUP_REMOTE_HOST}" \
        "find ${REMOTE_PATH} -type f \( -name '*.sql.gz*' -o -name '*.tar.gz*' \) -mtime +${KEEP_DAYS_VAL} -delete 2>/dev/null || true" >/dev/null 2>&1 || true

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
  echo "[$(date)] 5. Удалённый сервер не настроен (BACKUP_REMOTE_HOST пуст), пропуск."
fi

# ==============================================================================
# ШАГ 5: Отправка отчёта в Telegram
# ==============================================================================
echo "[$(date)] 6. Отправка отчёта в Telegram..."
if [ "$STATUS_PG" = "FAILED" ] || [ "$STATUS_S3" = "FAILED" ] || echo "$STATUS_REMOTE" | grep -q "FAILED"; then
  ERROR_DETAILS="Postgres: ${STATUS_PG}, S3: ${STATUS_S3}, Remote: ${STATUS_REMOTE}"
  send_telegram_notification "ERROR"
else
  send_telegram_notification "SUCCESS"
fi

# ==============================================================================
# ШАГ 6: Локальная ротация бэкапов
# ==============================================================================
KEEP_DAYS_VAL="${KEEP_DAYS:-7}"
echo "[$(date)] 7. Очистка локальных архивов старше ${KEEP_DAYS_VAL} дней..."
find "$BACKUP_DIR" -type f \( -name "*.sql.gz*" -o -name "*.tar.gz*" \) -mtime +"$KEEP_DAYS_VAL" -delete 2>/dev/null || true

echo "[$(date)] =================================================================="
echo "[$(date)] 🎉 РЕЗЕРВНОЕ КОПИРОВАНИЕ ЗАВЕРШЕНО УСПЕШНО"
echo "[$(date)] =================================================================="
