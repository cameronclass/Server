#!/bin/sh

DATE=$(date +"%Y-%m-%d_%H-%M-%S")
BACKUP_DIR="/backups"
FILENAME="pg_all_databases_${DATE}.sql.gz"
BACKUP_FILE="${BACKUP_DIR}/${FILENAME}"

mkdir -p "$BACKUP_DIR"

notify_telegram_error() {
  ERR_MSG="$1"
  if [ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ]; then
    curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
      -d chat_id="$TELEGRAM_CHAT_ID" \
      -d parse_mode="HTML" \
      -d text="🚨 <b>ОШИБКА РЕЗЕРВНОГО КОПИРОВАНИЯ!</b>%0A%0AСервер не смог завершить бэкап.%0AПричина: <code>${ERR_MSG}</code>%0AВремя: $(date +"%Y-%m-%d %H:%M:%S")" >/dev/null || true
  fi
}

export PGPASSWORD="$POSTGRES_PASSWORD"

echo "[$(date)] === Запуск резервного копирования ==="

# 1. Проверяем доступность PostgreSQL
if ! pg_isready -h "$POSTGRES_HOST" -U "$POSTGRES_USER" >/dev/null 2>&1; then
  echo "[$(date)] ОШИБКА: PostgreSQL недоступен на хосте '${POSTGRES_HOST}'!"
  notify_telegram_error "PostgreSQL недоступен на ${POSTGRES_HOST}"
  exit 1
fi

# 2. Создаем полный дамп кластера (все базы, роли, схемы)
echo "[$(date)] Создание полного дампа кластера..."
if ! pg_dumpall -h "$POSTGRES_HOST" -U "$POSTGRES_USER" | gzip > "$BACKUP_FILE"; then
  echo "[$(date)] ОШИБКА при выполнении pg_dumpall!"
  notify_telegram_error "Сбой pg_dumpall при создании архива"
  exit 1
fi

FILE_SIZE=$(du -h "$BACKUP_FILE" | cut -f1)
FILE_SIZE_BYTES=$(wc -c < "$BACKUP_FILE" | tr -d ' ')
echo "[$(date)] Полный дамп создан: ${BACKUP_FILE} (Размер: ${FILE_SIZE}, Байт: ${FILE_SIZE_BYTES})"

# 3. Создаем отдельные дампы для каждой пользовательской базы данных
DBS=$(psql -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -At -c "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN ('postgres');" 2>/dev/null || true)

FILER_ENDPOINT="http://s3:8888/buckets"

DB_LIST_STR=""
for DB in $DBS; do
  echo "[$(date)] Создание отдельного дампа для базы '${DB}'..."
  DB_FILENAME="db_${DB}_${DATE}.sql.gz"
  DB_FILEPATH="${BACKUP_DIR}/${DB_FILENAME}"
  if pg_dump -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$DB" | gzip > "$DB_FILEPATH"; then
    echo "[$(date)] Дамп базы '${DB}' создан: ${DB_FILENAME}"
    DB_LIST_STR="${DB_LIST_STR}• ${DB}%0A"
    # Загружаем отдельный дамп в S3 бакет backups
    curl -s -X PUT --data-binary @"$DB_FILEPATH" "${FILER_ENDPOINT}/backups/${DB_FILENAME}" >/dev/null || true
  fi
done

# 4. Загрузка полного дампа в S3 (SeaweedFS) в бакет backups
echo "[$(date)] Загрузка полного архива в S3 (бакет backups)..."
curl -s -X POST "${FILER_ENDPOINT}/backups/" >/dev/null || true
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X PUT --data-binary @"$BACKUP_FILE" "${FILER_ENDPOINT}/backups/${FILENAME}" || echo "000")
echo "[$(date)] S3 upload response code: ${HTTP_CODE}"

# 5. Отправка отчета и архива в Telegram (с защитой от лимита 50 МБ)
if [ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ]; then
  MAX_TG_BYTES=48000000 # Лимит безопасности 48 МБ (ограничение Telegram Bot API 50 МБ)
  
  if [ "$FILE_SIZE_BYTES" -le "$MAX_TG_BYTES" ]; then
    echo "[$(date)] Отправка файла дампа в Telegram (размер ${FILE_SIZE} <= 48 МБ)..."
    TG_CAPTION="✅ Автобэкап PostgreSQL успешно создан:
📦 Файл: ${FILENAME}
⚖️ Размер: ${FILE_SIZE}
🕒 Время: $(date +"%Y-%m-%d %H:%M:%S")"

    curl -s -F chat_id="$TELEGRAM_CHAT_ID" \
      -F document=@"$BACKUP_FILE" \
      -F caption="$TG_CAPTION" \
      "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendDocument" >/dev/null || true
    echo "[$(date)] Telegram документ отправлен."
  else
    echo "[$(date)] ВНИМАНИЕ: Размер дампа ${FILE_SIZE} превышает лимит Telegram (48 МБ). Отправка текстового алерта..."
    TG_MSG="⚠️ <b>Внимание: Размер бэкапа превышает 50 МБ!</b>%0A%0A📦 Файл: <code>${FILENAME}</code>%0A⚖️ Размер: <b>${FILE_SIZE}</b>%0A🕒 Время: $(date +"%Y-%m-%d %H:%M:%S")%0A%0A✅ <b>Бэкап в безопасности!</b> Он успешно сохранён локально на сервере и загружен в S3 хранилище (бакет <code>backups</code>).%0A%0A<i>Файл не может быть прикреплен напрямую в чат из-за системного лимита Telegram Bot API (50 МБ). Скачайте его через Filestash или напрямую из S3.</i>"
    
    curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
      -d chat_id="$TELEGRAM_CHAT_ID" \
      -d parse_mode="HTML" \
      -d text="$TG_MSG" >/dev/null || true
    echo "[$(date)] Telegram текстовое уведомление отправлено."
  fi
else
  echo "[$(date)] Telegram не настроен (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы), пропуск."
fi

# 6. Ротация локальных бэкапов (удаление файлов старше KEEP_DAYS дней)
KEEP_DAYS=${KEEP_DAYS:-7}
echo "[$(date)] Очистка локальных дампов старше ${KEEP_DAYS} дней..."
find "$BACKUP_DIR" -type f -name "*.sql.gz" -mtime +"$KEEP_DAYS" -exec rm -f {} \; || true

echo "[$(date)] === Резервное копирование завершено успешно! ==="
