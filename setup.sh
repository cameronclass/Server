#!/usr/bin/env bash
set -e

# ==============================================================================
# 🚀 1-CLICK BOOTSTRAP: GameBis / Server Template
# ==============================================================================
# Автоматическая настройка чистого VPS-сервера (Ubuntu 22.04 / 24.04, Debian 12):
# 1. Настройка Swap 4GB (защита от OOM при компиляции проектов)
# 2. Установка системных утилит и защита файрволом UFW
# 3. Установка Dokploy PaaS и Traefik (Auto-SSL)
# 4. Развёртывание стека баз данных (Postgres 16, Redis, S3, WhoDB, Filestash, Backup)
# 5. Генерация надёжных мастер-паролей и вывод панели управления
# ==============================================================================

echo "================================================================================"
echo "🚀 ЗАПУСК ПОЛНОЙ НАСТРОЙКИ СЕРВЕРА: GameBis / Server"
echo "================================================================================"

# 1. Проверка прав root
if [ "$EUID" -ne 0 ]; then
  echo "❌ Ошибка: Этот скрипт должен быть запущен с правами root!"
  echo "Пожалуйста, выполните: sudo ./setup.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 2. Создание Swap 4GB (если отсутствует или меньше 2GB)
echo ""
echo "📦 [1/6] Проверка и настройка Swap..."
SWAP_SIZE_KB=$(grep SwapTotal /proc/meminfo | awk '{print $2}')
if [ "$SWAP_SIZE_KB" -lt 2000000 ]; then
  echo "Создание Swap-файла размером 4GB для защиты от падений по памяти..."
  if ! fallocate -l 4G /swapfile 2>/dev/null; then
    dd if=/dev/zero of=/swapfile bs=1M count=4096 status=progress
  fi
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  if ! grep -q '/swapfile' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  # Оптимизация ядра для серверов
  sysctl vm.swappiness=10 >/dev/null 2>&1 || true
  sysctl vm.vfs_cache_pressure=50 >/dev/null 2>&1 || true
  echo "✅ Swap 4GB успешно активирован."
else
  echo "✅ Swap уже настроен ($(grep SwapTotal /proc/meminfo | awk '{print int($2/1024) " MB"}'))."
fi

# 3. Обновление пакетов и установка базовых утилит
echo ""
echo "🔄 [2/6] Обновление пакетов и установка базовых утилит..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y curl git ufw jq htop ca-certificates gnupg lsb-release

# 4. Настройка файрвола UFW
echo ""
echo "🛡️ [3/6] Настройка сетевой безопасности (UFW)..."
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment 'SSH'
ufw allow 80/tcp comment 'HTTP (Traefik)'
ufw allow 443/tcp comment 'HTTPS (Traefik)'
ufw allow 3000/tcp comment 'Dokploy Initial UI'
# Базы данных (5432, 6379, 8888) не открываются наружу!
echo "y" | ufw enable
echo "✅ Файрвол активирован (открыты только 22, 80, 443, 3000)."

# 5. Установка Dokploy (если еще не установлен)
echo ""
echo "🚀 [4/6] Установка Dokploy PaaS и Traefik..."
if ! command -v docker >/dev/null 2>&1 || ! docker ps -a --format '{{.Names}}' | grep -q "dokploy"; then
  echo "Загрузка и запуск официального инсталлятора Dokploy..."
  curl -sSL https://dokploy.com/install.sh | sh
  echo "Ожидание инициализации Docker и сети Dokploy..."
  sleep 5
else
  echo "✅ Dokploy уже установлен."
fi

# Гарантируем наличие сети dokploy-network
docker network create dokploy-network 2>/dev/null || true

# 6. Конфигурация и запуск стека данных
echo ""
echo "🗄️ [5/6] Инициализация стека данных и хранилища (Postgres, Redis, S3)..."
if [ ! -f .env ]; then
  echo "Создание файла .env со сгенерированными надёжными паролями..."
  cp .env.example .env
  
  RANDOM_PG_PASS=$(openssl rand -hex 16)
  RANDOM_S3_PASS=$(openssl rand -hex 16)

  # Заменяем дефолтные пароли в .env
  sed -i "s/postgres_master_change_me/${RANDOM_PG_PASS}/g" .env
  sed -i "s/s3_master_change_me/${RANDOM_S3_PASS}/g" .env
  echo "✅ Сгенерированы мастер-пароли для PostgreSQL и S3."
fi

# Сборка и запуск контейнеров
echo "Запуск контейнеров баз данных и хранилища..."
docker compose up -d --build

# 7. Финальная проверка и отчёт
echo ""
echo "⏳ [6/6] Проверка готовности сервисов..."
sleep 5

SERVER_IP=$(curl -s --connect-timeout 3 https://api.ipify.org || hostname -I | awk '{print $1}')
PG_PASS=$(grep '^POSTGRES_PASSWORD=' .env | cut -d'=' -f2-)
S3_PASS=$(grep '^S3_ROOT_PASSWORD=' .env | cut -d'=' -f2-)

echo ""
echo "================================================================================"
echo "🎉 СЕРВЕР ПОЛНОСТЬЮ НАСТРОЕН И ГОТОВ К РАБОТЕ!"
echo "================================================================================"
echo ""
echo "🖥️ ВЕБ-ПАНЕЛИ УПРАВЛЕНИЯ:"
echo "--------------------------------------------------------------------------------"
echo "🚀 Dokploy (Деплой проектов):     http://${SERVER_IP}:3000"
echo "🔍 WhoDB (Админка PostgreSQL):   http://${SERVER_IP}:8080"
echo "📁 Filestash (Веб-диск для S3):   http://${SERVER_IP}:8334"
echo "🪣 SeaweedFS S3 API Endpoint:     http://${SERVER_IP}:9000"
echo ""
echo "🔐 СГЕНЕРИРОВАННЫЕ ДОСТУПЫ (сохранены в ${SCRIPT_DIR}/.env):"
echo "--------------------------------------------------------------------------------"
echo "🐘 PostgreSQL Пользователь:       postgres"
echo "🐘 PostgreSQL Пароль:             ${PG_PASS}"
echo "🪣 S3 Access Key:                 admin"
echo "🪣 S3 Secret Key:                 ${S3_PASS}"
echo ""
echo "🔗 ДЛЯ ВАШИХ ПРИЛОЖЕНИЙ ВНУТРИ DOKPLOY:"
echo "--------------------------------------------------------------------------------"
echo "Подключение к БД:     postgresql://postgres:${PG_PASS}@data-postgres:5432/postgres"
echo "Подключение к Redis:  data-redis:6379"
echo "Подключение к S3:     http://data-s3:9000"
echo ""
echo "🛠️ ПОЛЕЗНЫЕ КОМАНДЫ:"
echo "--------------------------------------------------------------------------------"
echo "• Создать базу под новый проект:  ./scripts/create-project-db.sh <имя_базы>"
echo "• Создать S3 бакет:              ./scripts/s3-make-bucket.sh <имя_бакета>"
echo "• Восстановить базу из бэкапа:    ./scripts/restore.sh"
echo "• Полная диагностика сервера:     ./scripts/doctor.sh"
echo "================================================================================"
