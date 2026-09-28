#!/usr/bin/env bash
set -e

# ==============================================================================
# Скрипт быстрого восстановления базы данных из резервной копии (.sql.gz)
# ==============================================================================

CONTAINER_NAME="data-postgres"
BACKUPS_DIR="./backups"

# Проверка запуска контейнера
if ! docker ps --format '{{.Names}}' | grep -q "^${CONTAINER_NAME}$"; then
  echo "❌ Ошибка: Контейнер ${CONTAINER_NAME} не запущен!"
  echo "Запустите стек перед восстановлением: docker compose up -d"
  exit 1
fi

TARGET_FILE="$1"

# Если файл не указан аргументом, ищем в папке backups/
if [ -z "$TARGET_FILE" ]; then
  if [ ! -d "$BACKUPS_DIR" ]; then
    echo "❌ Папка с бэкапами '${BACKUPS_DIR}' не найдена."
    exit 1
  fi

  # Находим все архивы бэкапов
  BACKUP_FILES=($(ls -1t "$BACKUPS_DIR"/*.sql.gz 2>/dev/null || true))

  if [ ${#BACKUP_FILES[@]} -eq 0 ]; then
    echo "❌ В папке '${BACKUPS_DIR}' не найдено файлов бэкапов (.sql.gz)."
    exit 1
  fi

  echo "📦 Доступные резервные копии:"
  echo "--------------------------------------------------------------------------------"
  INDEX=1
  for F in "${BACKUP_FILES[@]}"; do
    FSIZE=$(du -h "$F" | cut -f1)
    FNAME=$(basename "$F")
    echo "  [${INDEX}] ${FNAME} (${FSIZE})"
    INDEX=$((INDEX + 1))
  done
  echo "--------------------------------------------------------------------------------"
  
  read -r -p "Выберите номер бэкапа для восстановления [1-${#BACKUP_FILES[@]}]: " CHOICE

  if ! [[ "$CHOICE" =~ ^[0-9]+$ ]] || [ "$CHOICE" -lt 1 ] || [ "$CHOICE" -gt ${#BACKUP_FILES[@]} ]; then
    echo "❌ Неверный выбор."
    exit 1
  fi

  TARGET_FILE="${BACKUP_FILES[$((CHOICE - 1))]}"
fi

if [ ! -f "$TARGET_FILE" ]; then
  echo "❌ Файл бэкапа '${TARGET_FILE}' не существует!"
  exit 1
fi

BASENAME=$(basename "$TARGET_FILE")
FILE_SIZE=$(du -h "$TARGET_FILE" | cut -f1)

echo ""
echo "================================================================================"
echo "⚠️  ВНИМАНИЕ: ОПЕРАЦИЯ ВОССТАНОВЛЕНИЯ ДАННЫХ"
echo "================================================================================"
echo "Выбранный файл: ${BASENAME} (${FILE_SIZE})"
echo "Текущие данные в базе могут быть перезаписаны или обновлены."
echo ""
read -r -p "Вы действительно хотите начать восстановление? Введите 'yes' для подтверждения: " CONFIRM

if [ "$CONFIRM" != "yes" ]; then
  echo "❌ Восстановление отменено пользователем."
  exit 0
fi

echo ""
echo "⏳ Начинаю процесс восстановления..."

if [[ "$BASENAME" == pg_all_databases_* ]]; then
  echo "Разворачиваю полный дамп кластера (все базы и роли)..."
  gunzip -c "$TARGET_FILE" | docker exec -i "$CONTAINER_NAME" psql -U postgres
elif [[ "$BASENAME" == db_* ]]; then
  # Извлекаем имя базы данных, удаляя префикс db_ и суффикс даты _YYYY-MM-DD_HH-MM-SS.sql.gz
  DB_NAME=$(echo "$BASENAME" | sed -E -e 's/^db_//' -e 's/_[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}\.sql\.gz$//')
  echo "Разворачиваю дамп отдельной базы данных '${DB_NAME}'..."
  
  # Создаем базу если еще нет
  docker exec -i "$CONTAINER_NAME" psql -U postgres -c "CREATE DATABASE \"${DB_NAME}\";" 2>/dev/null || true
  
  gunzip -c "$TARGET_FILE" | docker exec -i "$CONTAINER_NAME" psql -U postgres -d "$DB_NAME"
else
  echo "Разворачиваю дамп через стандартный поток psql..."
  gunzip -c "$TARGET_FILE" | docker exec -i "$CONTAINER_NAME" psql -U postgres
fi

echo ""
echo "================================================================================"
echo "✅ ВОССТАНОВЛЕНИЕ УСПЕШНО ЗАВЕРШЕНО!"
echo "Файл: ${BASENAME}"
echo "================================================================================"
