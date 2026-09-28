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
ufw allow 25/tcp comment 'SMTP'
ufw allow 465/tcp comment 'SMTPS'
ufw allow 587/tcp comment 'Submission'
ufw allow 993/tcp comment 'IMAPS'
ufw allow 4190/tcp comment 'ManageSieve'
ufw allow 1080/tcp comment 'GOST Proxy (Auto SOCKS5/HTTP)'
ufw allow 1081/tcp comment 'GOST HTTP Proxy'
echo "y" | ufw enable
echo "✅ Файрвол активирован (порты БД 5432, 6379, 8080, 9000, 9001 надёжно закрыты снаружи)."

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
echo "🗄️ [6/8] Инициализация стека данных и хранилища (Postgres, Redis, S3, WhoDB, Mail)..."
if [ ! -f .env ]; then
  echo "Создание файла .env со сгенерированными надёжными паролями..."
  cp .env.example .env
  
  RANDOM_PG_PASS=$(openssl rand -hex 16)
  RANDOM_REDIS_PASS=$(openssl rand -hex 16)
  RANDOM_S3_KEY=$(openssl rand -hex 8)
  RANDOM_S3_SECRET=$(openssl rand -hex 16)
  RANDOM_WHODB_KEY=$(openssl rand -hex 32)
  RANDOM_BULWARK_SECRET=$(openssl rand -hex 32)
  RANDOM_PROXY_PASS=$(openssl rand -hex 16)

  # Заменяем дефолтные пароли в .env
  sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=${RANDOM_PG_PASS}/" .env
  sed -i "s/^REDIS_PASSWORD=.*/REDIS_PASSWORD=${RANDOM_REDIS_PASS}/" .env
  sed -i "s/^RUSTFS_ACCESS_KEY=.*/RUSTFS_ACCESS_KEY=${RANDOM_S3_KEY}/" .env
  sed -i "s/^RUSTFS_SECRET_KEY=.*/RUSTFS_SECRET_KEY=${RANDOM_S3_SECRET}/" .env
  sed -i "s/^WHODB_ENCRYPTION_KEY=.*/WHODB_ENCRYPTION_KEY=${RANDOM_WHODB_KEY}/" .env
  sed -i "s/^BULWARK_SESSION_SECRET=.*/BULWARK_SESSION_SECRET=${RANDOM_BULWARK_SECRET}/" .env
  sed -i "s/^PROXY_PASSWORD=.*/PROXY_PASSWORD=${RANDOM_PROXY_PASS}/" .env
  echo "✅ Сгенерированы мастер-пароли для PostgreSQL, Redis, RustFS S3, WhoDB, Bulwark Webmail и GOST Proxy."
fi

# Подготовка папки для SSH-ключей удаленного бэкапа
mkdir -p backup/ssh
chmod 700 backup/ssh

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
SERVER_DOMAIN=$(grep '^SERVER_DOMAIN=' .env 2>/dev/null | cut -d'=' -f2- || echo "")
PG_PASS=$(grep '^POSTGRES_PASSWORD=' .env 2>/dev/null | cut -d'=' -f2-)
REDIS_PASS=$(grep '^REDIS_PASSWORD=' .env 2>/dev/null | cut -d'=' -f2-)
S3_ACCESS=$(grep '^RUSTFS_ACCESS_KEY=' .env 2>/dev/null | cut -d'=' -f2-)
S3_SECRET=$(grep '^RUSTFS_SECRET_KEY=' .env 2>/dev/null | cut -d'=' -f2-)

echo ""
echo "================================================================================"
echo "🎉 СЕРВЕР ПОЛНОСТЬЮ НАСТРОЕН, ЗАЩИЩЕН И ГОТОВ К РАБОТЕ!"
echo "================================================================================"
echo ""
echo "🖥️ ВЕБ-ПАНЕЛИ УПРАВЛЕНИЯ:"
echo "--------------------------------------------------------------------------------"
echo "🚀 Dokploy (Деплой проектов):     http://${SERVER_IP}:3000"
if [ -n "$SERVER_DOMAIN" ] && [ "$SERVER_DOMAIN" != "example.com" ]; then
  echo "🔍 WhoDB (Админка СУБД):          https://whodb.${SERVER_DOMAIN} (или SSH туннель к 8080)"
  echo "🪣 RustFS Web Console (S3 UI):   https://storage.${SERVER_DOMAIN} (или SSH туннель к 9001)"
  echo "🪣 RustFS S3 API Endpoint:       https://s3.${SERVER_DOMAIN}"
  echo "✉️ Stalwart Web/Admin/JMAP:      https://mail.${SERVER_DOMAIN}"
  echo "🌐 Bulwark Webmail:              https://webmail.${SERVER_DOMAIN}"
else
  echo "🔍 WhoDB (Админка СУБД):          http://127.0.0.1:8080 (через SSH туннель)"
  echo "🪣 RustFS Web Console (S3 UI):   http://127.0.0.1:9001/rustfs/console/ (через SSH туннель)"
  echo "🪣 RustFS S3 API Endpoint:       http://127.0.0.1:9000 (локально или через Traefik)"
  echo "✉️ Stalwart Web/Admin/JMAP:      https://mail.<ваш_домен> (настройте SERVER_DOMAIN в .env)"
  echo "🌐 Bulwark Webmail:              https://webmail.<ваш_домен> (настройте SERVER_DOMAIN в .env)"
fi
PROXY_USER=$(grep '^PROXY_USER=' .env 2>/dev/null | cut -d'=' -f2-)
PROXY_PASS=$(grep '^PROXY_PASSWORD=' .env 2>/dev/null | cut -d'=' -f2-)

echo ""
echo "🔐 СГЕНЕРИРОВАННЫЕ ДОСТУПЫ (сохранены в ${SCRIPT_DIR}/.env):"
echo "--------------------------------------------------------------------------------"
echo "🐘 PostgreSQL Пользователь:       postgres"
echo "🐘 PostgreSQL Пароль:             ${PG_PASS}"
echo "⚡ Redis Пароль:                   ${REDIS_PASS}"
echo "🪣 S3 Access Key:                 ${S3_ACCESS}"
echo "🪣 S3 Secret Key:                 ${S3_SECRET}"
echo "🛡️ Proxy Пользователь:            ${PROXY_USER}"
echo "🛡️ Proxy Пароль:                  ${PROXY_PASS}"
echo ""
echo "📬 ПОЧТОВЫЙ СЕРВЕР (Stalwart + Bulwark):"
echo "--------------------------------------------------------------------------------"
echo "• Порты в файрволе UFW:         25 (SMTP), 465 (SMTPS), 587 (Submission), 993 (IMAPS), 4190 (Sieve)"
echo "• Первичная настройка почты:    Откройте https://mail.${SERVER_DOMAIN:-<домен>} и завершите мастер настройки"
echo "• Веб-интерфейс почты:          https://webmail.${SERVER_DOMAIN:-<домен>}"
echo "⚠️  ВАЖНО: Для отправки почты запросите у хостинга открытие исходящего 25 порта"
echo "    и пропишите DNS-записи: MX, SPF, DKIM, DMARC и PTR (rDNS)."
echo ""
echo "🛡️ ФОРВАРД-ПРОКСИ (GOST v3 — выход в интернет от IP сервера):"
echo "--------------------------------------------------------------------------------"
echo "• SOCKS5 / HTTP (для любых клиентов):  socks5://${PROXY_USER}:${PROXY_PASS}@${SERVER_IP}:1080"
echo "• HTTP CONNECT (для curl / библиотек):  http://${PROXY_USER}:${PROXY_PASS}@${SERVER_IP}:1081"
echo "• Внутри сети Dokploy (без пароля):     http://data-proxy:1082 (или socks5://data-proxy:1082)"
echo ""
echo "🔗 ДЛЯ ВАШИХ ПРИЛОЖЕНИЙ ВНУТРИ DOKPLOY (сеть dokploy-network):"
echo "--------------------------------------------------------------------------------"
echo "Подключение к БД:     postgresql://postgres:${PG_PASS}@data-postgres:5432/postgres"
echo "Подключение к Redis:  redis://:${REDIS_PASS}@data-redis:6379"
echo "Подключение к S3:     http://s3:9000"
echo "Подключение к Прокси: http://data-proxy:1082"
echo ""
echo "🛠️ ПОЛЕЗНЫЕ СКРИПТЫ В ПАПКЕ scripts/:"
echo "--------------------------------------------------------------------------------"
echo "• Создать базу под проект:  ./scripts/create-project-db.sh <имя_базы>"
echo "• Создать S3 бакет:        ./scripts/s3-make-bucket.sh <имя_бакета>"
echo "• Настроить Git Deploy Key: ./scripts/setup-git-ssh.sh"
echo "• Восстановить базу:        ./scripts/restore.sh"
echo "• Диагностика сервера:      ./scripts/doctor.sh"
echo "================================================================================"
