#!/usr/bin/env bash
set -e

# ==============================================================================
# 🚀 1-CLICK BOOTSTRAP: GameBis / Server Template
# ==============================================================================
# Автоматическая настройка чистого VPS-сервера (Ubuntu 22.04 / 24.04, Debian 12):
# 1. Настройка часового пояса (Europe/Moscow), Swap 4GB и оптимизация ядра
# 2. Увеличение системных лимитов (limits.conf) и sysctl hardening
# 3. Установка утилит, Fail2Ban, автообновлений и защита файрволом UFW
# 4. Настройка Docker Daemon с ротацией логов (max-size 10m)
# 5. Установка Dokploy PaaS и Traefik (Auto-SSL)
# 6. Развёртывание стека данных (Postgres 16, Redis, RustFS S3, WhoDB, Backup)
# 7. Генерация надёжных мастер-паролей и вывод панели управления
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

# 2. Настройка часового пояса
echo ""
echo "🕒 [1/8] Настройка часового пояса (Europe/Moscow)..."
timedatectl set-timezone Europe/Moscow >/dev/null 2>&1 || true

# 3. Системные лимиты дескрипторов (limits.conf)
echo ""
echo "📈 [2/8] Увеличение системных лимитов дескрипторов файлов..."
if ! grep -q "nofile 65536" /etc/security/limits.conf 2>/dev/null; then
  cat >> /etc/security/limits.conf << 'EOF'
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
EOF
  echo "✅ Лимиты nofile 65536 добавлены."
fi

# 4. Защита ядра (Sysctl Hardening) и Swap 4GB
echo ""
echo "🛡️ [3/8] Защита ядра Linux (Sysctl) и настройка Swap 4GB..."

# Sysctl hardening
cat > /etc/sysctl.d/99-hardening.conf << 'EOF'
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
vm.swappiness = 10
vm.vfs_cache_pressure = 50
EOF
sysctl --system >/dev/null 2>&1 || true

# Swap 4GB
SWAP_SIZE_KB=$(grep SwapTotal /proc/meminfo | awk '{print $2}')
if [ -z "$SWAP_SIZE_KB" ] || [ "$SWAP_SIZE_KB" -lt 2000000 ]; then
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
  echo "✅ Swap 4GB успешно активирован."
else
  echo "✅ Swap уже настроен ($(grep SwapTotal /proc/meminfo | awk '{print int($2/1024) " MB"}'))."
fi

# 5. Обновление пакетов, Fail2Ban и защита UFW
echo ""
echo "🔄 [4/8] Установка пакетов, Fail2Ban и настройка UFW..."

# Ожидание освобождения apt lock (часто занят cloud-init на новом сервере)
while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
  echo "⏳ Ожидание завершения фонового обновления пакетов хостинга (apt lock)..."
  sleep 3
done

# Проверка конфликтов на портах 80 и 443 (если хостинг предустановил apache2 или nginx)
if systemctl is-active --quiet apache2 2>/dev/null; then
  echo "⚠️ Обнаружен работающий Apache2 на хосте. Отключаю его для Traefik..."
  systemctl stop apache2 2>/dev/null || true
  systemctl disable apache2 2>/dev/null || true
fi
if systemctl is-active --quiet nginx 2>/dev/null; then
  echo "⚠️ Обнаружен работающий Nginx на хосте. Отключаю его для Traefik..."
  systemctl stop nginx 2>/dev/null || true
  systemctl disable nginx 2>/dev/null || true
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y sudo ufw nano vim curl wget git htop net-tools fail2ban unattended-upgrades ca-certificates gnupg lsb-release software-properties-common apt-transport-https

# Настройка Fail2Ban
cat > /etc/fail2ban/jail.local << 'EOF'
[DEFAULT]
bantime = 3600
findtime = 600
maxretry = 5

[sshd]
enabled = true
port = ssh
logpath = /var/log/auth.log
EOF
systemctl enable --now fail2ban >/dev/null 2>&1 || true

# Настройка UFW
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment 'SSH'
ufw allow 80/tcp comment 'HTTP (Traefik)'
ufw allow 443/tcp comment 'HTTPS (Traefik)'
ufw allow 3000/tcp comment 'Dokploy Initial UI'
ufw allow 9001/tcp comment 'RustFS Console'
echo "y" | ufw enable
echo "✅ Файрвол активирован (порты БД 5432 и 6379 надёжно закрыты снаружи)."

# 6. Настройка Docker Daemon (ротация логов) и установка Dokploy
echo ""
echo "🐳 [5/8] Настройка Docker Daemon и установка Dokploy PaaS..."
mkdir -p /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json << 'EOF'
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF
fi

if ! command -v docker >/dev/null 2>&1 || ! docker ps -a --format '{{.Names}}' | grep -q "dokploy"; then
  echo "Загрузка и запуск официального инсталлятора Dokploy..."
  curl -sSL https://dokploy.com/install.sh | sh
  echo "Ожидание инициализации Docker и сети Dokploy..."
  sleep 5
else
  echo "✅ Dokploy уже установлен."
fi

# Применяем daemon.json если Docker уже работал
systemctl restart docker >/dev/null 2>&1 || true
docker network create dokploy-network 2>/dev/null || true

# 7. Конфигурация и запуск стека данных
echo ""
echo "🗄️ [6/8] Инициализация стека данных и хранилища (Postgres, Redis, S3)..."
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

# Настройка оповещения при входе по SSH в Telegram (если заданы токен и chat_id в .env)
TG_TOKEN=$(grep '^TELEGRAM_BOT_TOKEN=' .env | cut -d'=' -f2-)
TG_CHAT=$(grep '^TELEGRAM_CHAT_ID=' .env | cut -d'=' -f2-)
if [ -n "$TG_TOKEN" ] && [ -n "$TG_CHAT" ]; then
  echo ""
  echo "🔔 [7/8] Настройка Telegram-оповещений при входе по SSH..."
  cat > /etc/profile.d/ssh-telegram-alert.sh << EOF
#!/bin/sh
if [ -n "\$SSH_CLIENT" ]; then
  IP=\$(echo "\$SSH_CLIENT" | awk '{print \$1}')
  curl -s -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
    -d chat_id="${TG_CHAT}" \
    -d text="🔑 Вход на сервер \$(hostname) от \${USER} с IP: \${IP}" >/dev/null 2>&1 || true
fi
EOF
  chmod +x /etc/profile.d/ssh-telegram-alert.sh
  echo "✅ Telegram-сигнализация SSH активирована."
fi

# Сборка и запуск контейнеров
echo ""
echo "📦 [8/8] Запуск контейнеров баз данных и хранилища..."
docker compose up -d --build

# Финальный отчёт
sleep 5
SERVER_IP=$(curl -s --connect-timeout 3 https://api.ipify.org || hostname -I | awk '{print $1}')
PG_PASS=$(grep '^POSTGRES_PASSWORD=' .env | cut -d'=' -f2-)
S3_PASS=$(grep '^S3_ROOT_PASSWORD=' .env | cut -d'=' -f2-)

echo ""
echo "================================================================================"
echo "🎉 СЕРВЕР ПОЛНОСТЬЮ НАСТРОЕН, ЗАЩИЩЕН И ГОТОВ К РАБОТЕ!"
echo "================================================================================"
echo ""
echo "🖥️ ВЕБ-ПАНЕЛИ УПРАВЛЕНИЯ:"
echo "--------------------------------------------------------------------------------"
echo "🚀 Dokploy (Деплой проектов):     http://${SERVER_IP}:3000"
echo "🔍 WhoDB (Админка PostgreSQL):   http://${SERVER_IP}:8080"
echo "🪣 RustFS Web Console (S3 UI):   http://${SERVER_IP}:9001"
echo "🪣 RustFS S3 API Endpoint:       http://${SERVER_IP}:9000"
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
echo "🛠️ ПОЛЕЗНЫЕ СКРИПТЫ В ПАПКЕ scripts/:"
echo "--------------------------------------------------------------------------------"
echo "• Создать базу под проект:  ./scripts/create-project-db.sh <имя_базы>"
echo "• Создать S3 бакет:        ./scripts/s3-make-bucket.sh <имя_бакета>"
echo "• Настроить Git Deploy Key: ./scripts/setup-git-ssh.sh"
echo "• Восстановить базу:        ./scripts/restore.sh"
echo "• Диагностика сервера:      ./scripts/doctor.sh"
echo "================================================================================"
