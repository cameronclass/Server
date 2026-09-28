#!/bin/sh
set -e

# Устанавливаем cron расписание (по умолчанию каждую ночь в 03:00)
CRON_SCHEDULE="${BACKUP_CRON:-0 3 * * *}"
echo "${CRON_SCHEDULE} /backup.sh >> /var/log/cron.log 2>&1" > /etc/crontabs/root

touch /var/log/cron.log

echo "=============================================="
echo "  Backup Service started"
echo "  Schedule: ${CRON_SCHEDULE}"
echo "=============================================="

# Запуск первого проверочного бэкапа при старте
echo "Выполняю первичный бэкап при запуске контейнера..."
/backup.sh || echo "Первичный бэкап завершился с предупреждением, ожидание cron..."

# Запуск cron в foreground режиме
exec crond -f -l 2
