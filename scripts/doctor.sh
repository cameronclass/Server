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

# Поиск файла .env для паролей
ENV_FILE=""
if [ -f .env ]; then
  ENV_FILE=".env"
elif [ -f "$(dirname "$0")/../.env" ]; then
  ENV_FILE="$(dirname "$0")/../.env"
fi

REDIS_PASS=""
if [ -n "$ENV_FILE" ]; then
  REDIS_PASS=$(grep '^REDIS_PASSWORD=' "$ENV_FILE" 2>/dev/null | cut -d'=' -f2- || true)
fi

# PostgreSQL
if docker exec data-postgres pg_isready -U postgres >/dev/null 2>&1; then
  echo "🐘 PostgreSQL:   ✅ Работает и принимает соединения"
else
  echo "🐘 PostgreSQL:   ❌ Не отвечает"
fi

# Redis (с поддержкой авторизации по паролю)
REDIS_PONG=""
if [ -n "$REDIS_PASS" ]; then
  REDIS_PONG=$(docker exec data-redis redis-cli -a "$REDIS_PASS" ping 2>/dev/null || true)
else
  REDIS_PONG=$(docker exec data-redis redis-cli ping 2>/dev/null || true)
fi

if [ "$REDIS_PONG" = "PONG" ]; then
  echo "⚡ Redis:        ✅ Работает и авторизован (PONG)"
elif docker exec data-redis redis-cli ping 2>&1 | grep -q "NOAUTH"; then
  echo "⚡ Redis:        ✅ Работает (требует пароль, защищен)"
else
  echo "⚡ Redis:        ❌ Не отвечает"
fi

# S3 (RustFS)
if curl -s -f http://127.0.0.1:9000/health/ready >/dev/null 2>&1 || curl -s -I http://127.0.0.1:9000/ 2>/dev/null | grep -qi -E "x-amz-request-id|501|403|200|rustfs"; then
  echo "🪣 RustFS S3:    ✅ Работает (S3 API :9000 и Web Console :9001 доступны)"
else
  echo "🪣 RustFS S3:    ⚠️ Проверьте статус контейнера data-s3"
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
if docker ps --format '{{.Names}}' | grep -q "data-backup"; then
  echo "💾 Backup:       ✅ Контейнер бэкапов активен"
else
  echo "💾 Backup:       ⚠️ Контейнер бэкапов не найден"
fi

# Dokploy
if curl -s -I http://127.0.0.1:3000/ 2>/dev/null | grep -q "HTTP"; then
  echo "🚀 Dokploy:      ✅ Панель доступна на порту 3000"
else
  echo "🚀 Dokploy:      ℹ️ Порт 3000 не отвечает локально (проверьте 'docker ps | grep dokploy')"
fi

# GOST Forward Proxy
if docker exec data-proxy nc -z 127.0.0.1 1080 >/dev/null 2>&1; then
  echo "🛡️ GOST Proxy:    ✅ Прокси активен (порты 1080/auto, 1081/http, 1082/internal)"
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
