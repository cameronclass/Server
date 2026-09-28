#!/usr/bin/env bash

# ==============================================================================
# Диагностика состояния сервера, Dokploy и стека данных (doctor.sh)
# ==============================================================================

echo "================================================================================"
echo "🩺 СЕРВЕРНАЯ ДИАГНОСТИКА: GameBis / Server"
echo "================================================================================"

# 1. Системные ресурсы
echo ""
echo "📊 [1/5] Системные ресурсы:"
echo "--------------------------------------------------------------------------------"
echo "ОС:       $(uname -s) $(uname -r) ($(uname -m))"
echo "Uptime:   $(uptime -p 2>/dev/null || uptime)"
echo "Память:   $(free -h 2>/dev/null | grep Mem | awk '{print "Всего: " $2 ", Использовано: " $3 ", Свободно: " $4}' || echo 'N/A')"
echo "Swap:     $(free -h 2>/dev/null | grep Swap | awk '{print "Всего: " $2 ", Использовано: " $3 ", Свободно: " $4}' || echo 'N/A')"
echo "Диск:     $(df -h / | tail -n 1 | awk '{print "Всего: " $2 ", Использовано: " $3 " (" $5 "), Свободно: " $4}')"

# 2. Файрвол UFW и Fail2Ban
echo ""
echo "🛡️ [2/5] Безопасность (UFW и Fail2Ban):"
echo "--------------------------------------------------------------------------------"
if command -v ufw >/dev/null 2>&1; then
  sudo ufw status | head -n 10
else
  echo "UFW не установлен."
fi

if command -v fail2ban-client >/dev/null 2>&1; then
  echo ""
  echo "Статус Fail2Ban (SSH jail):"
  sudo fail2ban-client status sshd 2>/dev/null || echo "Fail2Ban sshd jail не активен."
fi

# 3. Docker и Сеть
echo ""
echo "🐳 [3/5] Docker и сети:"
echo "--------------------------------------------------------------------------------"
if command -v docker >/dev/null 2>&1; then
  echo "Docker версия: $(docker --version)"
  if docker network ls | grep -q "dokploy-network"; then
    echo "Сеть 'dokploy-network': ✅ Создана"
  else
    echo "Сеть 'dokploy-network': ⚠️ Не найдена (запустите ./setup.sh)"
  fi
  if docker network inspect data-app >/dev/null 2>&1; then
    echo "Сеть 'data-app': ✅ Создана; проверьте членство приложения через docker network inspect"
  else
    echo "Сеть 'data-app': ❌ Не найдена"
  fi
else
  echo "❌ Docker не установлен!"
fi

# 4. Состояние контейнеров
echo ""
echo "📦 [4/5] Статус контейнеров:"
echo "--------------------------------------------------------------------------------"
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}" 2>/dev/null || echo "Docker не запущен."

echo ""
echo "Потребление оперативной памяти контейнерами:"
docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}\t{{.MemPerc}}" 2>/dev/null || true

# 5. Проверка доступности сервисов
echo ""
echo "🔌 [5/5] Проверка ключевых сервисов:"
echo "--------------------------------------------------------------------------------"

# PostgreSQL
if docker exec data-postgres pg_isready -U postgres >/dev/null 2>&1; then
  echo "🐘 PostgreSQL:   ✅ Работает и принимает соединения"
else
  echo "🐘 PostgreSQL:   ❌ Не отвечает"
fi

# Redis (пароль остаётся внутри переменных контейнера)
REDIS_PONG=$(docker exec data-redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping' 2>/dev/null || true)

if [ "$REDIS_PONG" = "PONG" ]; then
  echo "⚡ Redis:        ✅ Работает и авторизован (PONG)"
elif docker exec data-redis redis-cli ping 2>&1 | grep -q "NOAUTH"; then
  echo "⚡ Redis:        ✅ Работает (требует пароль, защищен)"
else
  echo "⚡ Redis:        ❌ Не отвечает"
fi

# S3 (RustFS)
if docker exec data-rustfs curl -fsS http://127.0.0.1:9000/health/ready >/dev/null 2>&1; then
  echo "🪣 RustFS S3:    ✅ S3 API отвечает"
else
  echo "🪣 RustFS S3:    ⚠️ Проверьте статус контейнера data-rustfs"
fi

# WhoDB
if curl -s -I http://127.0.0.1:8080/ 2>/dev/null | grep -qi "HTTP"; then
  echo "🔍 WhoDB:        ✅ Панель доступна на порту 8080"
else
  echo "🔍 WhoDB:        ⚠️ Порт 8080 не отвечает (проверьте 'docker ps | grep whodb')"
fi

# Stalwart Mail Server
if docker exec data-stalwart curl -fsS http://127.0.0.1:8080/healthz/live >/dev/null 2>&1; then
  echo "✉️ Stalwart:      ✅ Почтовый сервер активен и здоров (/healthz/live)"
elif docker ps --format '{{.Names}}' | grep -q "data-stalwart"; then
  echo "✉️ Stalwart:      ⚠️ Контейнер запущен, статус инициализации проверяется"
else
  echo "✉️ Stalwart:      ❌ Контейнер не запущен"
fi

# Bulwark Webmail
if docker exec data-bulwark wget --no-verbose --tries=1 --spider http://127.0.0.1:3000/api/health >/dev/null 2>&1; then
  echo "🌐 Bulwark Web:   ✅ Веб-почта активна и отвечает (/api/health)"
elif docker ps --format '{{.Names}}' | grep -q "data-bulwark"; then
  echo "🌐 Bulwark Web:   ⚠️ Контейнер запущен, статус инициализации проверяется"
else
  echo "🌐 Bulwark Web:   ❌ Контейнер не запущен"
fi

# Backup Service
BACKUP_DIR="$(cd "$(dirname "$0")/.." && pwd)/backups"
LATEST_BACKUP=$(ls -t "$BACKUP_DIR"/backup_*.bytes 2>/dev/null | head -n 1)
LATEST_OFFSITE=$(ls -t "$BACKUP_DIR"/backup_*.offsite-ok 2>/dev/null | head -n 1)
NOW=$(date +%s)
if ! systemctl is-active --quiet data-backup.timer; then
  echo "💾 Backup:       ❌ Таймер data-backup.timer не активен"
else
  echo "💾 Backup:       ✅ Таймер data-backup.timer активен"
fi
if [ -z "$LATEST_BACKUP" ] || [ "$(( NOW - $(stat -c %Y "$LATEST_BACKUP") ))" -gt 93600 ]; then
  echo "💾 Backup:       ⚠️ Нет полного локального набора за последние 26 часов"
else
  echo "💾 Backup:       ✅ Локальный набор моложе 26 часов"
fi
if [ -z "$LATEST_OFFSITE" ] || [ "$(( NOW - $(stat -c %Y "$LATEST_OFFSITE") ))" -gt 93600 ]; then
  echo "💾 Backup:       ⚠️ Нет подтверждённой внешней копии за последние 26 часов"
else
  echo "💾 Backup:       ✅ Внешняя копия проверена за последние 26 часов"
fi
if systemctl is-failed --quiet data-backup.service; then
  echo "💾 Backup:       ⚠️ Последний запуск data-backup.service завершился с ошибкой"
fi
if ! grep -qE '^BACKUP_REMOTE_HOST=.+$|^BACKUP_EXTERNAL_S3_BUCKET=.+$' "$(dirname "$BACKUP_DIR")/.env" 2>/dev/null; then
  echo "💾 Backup:       ⚠️ Внешнее хранилище не настроено"
fi

# Dokploy
if curl -s -I http://127.0.0.1:3000/ 2>/dev/null | grep -q "HTTP"; then
  echo "🚀 Dokploy:      ✅ Панель доступна на порту 3000"
else
  echo "🚀 Dokploy:      ℹ️ Порт 3000 не отвечает локально (проверьте 'docker ps | grep dokploy')"
fi

# GOST Forward Proxy
if docker exec data-proxy nc -z 127.0.0.1 1080 >/dev/null 2>&1; then
  echo "🛡️ GOST Proxy:    ✅ Прокси активен (порты 1080/auto, 1081/http)"
elif docker ps --format '{{.Names}}' | grep -q "data-proxy"; then
  echo "🛡️ GOST Proxy:    ⚠️ Контейнер запущен, проверяется статус"
else
  echo "🛡️ GOST Proxy:    ❌ Контейнер не запущен"
fi

# Почтовые порты
echo ""
echo "📬 Почтовые порты (Stalwart):"
for PORT_INFO in "25:SMTP" "465:SMTPS" "587:Submission" "993:IMAPS" "4190:ManageSieve"; do
  PORT=$(echo "$PORT_INFO" | cut -d: -f1)
  DESC=$(echo "$PORT_INFO" | cut -d: -f2)
  if docker port data-stalwart "$PORT" >/dev/null 2>&1; then
    echo "  • Порт ${PORT} (${DESC}): ✅ Привязан ($(docker port data-stalwart "$PORT" | tr '\n' ' '))"
  else
    echo "  • Порт ${PORT} (${DESC}): ⚠️ Не привязан к контейнеру data-stalwart"
  fi
done

# Прокси порты
echo ""
echo "🛡️ Порты форвард-прокси (GOST):"
for PORT_INFO in "1080:Auto SOCKS5/HTTP" "1081:HTTP CONNECT"; do
  PORT=$(echo "$PORT_INFO" | cut -d: -f1)
  DESC=$(echo "$PORT_INFO" | cut -d: -f2)
  if docker port data-proxy "$PORT" >/dev/null 2>&1; then
    echo "  • Порт ${PORT} (${DESC}): ✅ Привязан ($(docker port data-proxy "$PORT" | tr '\n' ' '))"
  else
    echo "  • Порт ${PORT} (${DESC}): ⚠️ Не привязан к контейнеру data-proxy"
  fi
done

echo ""
echo "================================================================================"
echo "Диагностика завершена."
echo "================================================================================"
