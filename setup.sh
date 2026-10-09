#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server template bootstrap
# ==============================================================================
# Автоматическая настройка чистого VPS-сервера (Ubuntu 22.04 / 24.04, Debian 12):
# 1. Настройка часового пояса (Europe/Moscow), Swap 4GB и оптимизация ядра
# 2. Увеличение системных лимитов (limits.conf) и sysctl hardening
# 3. Установка утилит, Fail2Ban, автообновлений и защита файрволом UFW
# 4. Настройка Docker Daemon с ротацией логов (max-size 10m)
# 5. Установка Dokploy PaaS и Traefik (Auto-SSL)
# 6. Развёртывание стека данных (Postgres 16, Redis, RustFS S3, WhoDB, Backup)
# 7. Генерация секретов и локального ключа шифрования бэкапов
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

# Fail before changing services, firewall or kernel settings.
[[ "$(uname -s)" = Linux && -f /etc/os-release ]] || { echo 'Supported Linux host required.' >&2; exit 1; }
. /etc/os-release
case "${ID}:${VERSION_ID}" in
  ubuntu:22.04|ubuntu:24.04|debian:12) ;;
  *) echo 'Supported hosts: Ubuntu 22.04/24.04 or Debian 12.' >&2; exit 1 ;;
esac
for dependency in systemctl sshd ss openssl; do
  command -v "$dependency" >/dev/null || { echo "Missing prerequisite: $dependency" >&2; exit 1; }
done
sshd -t
SSH_CONFIG=$(sshd -T) || { echo 'Cannot read SSH configuration.' >&2; exit 1; }
SSH_PORTS=$(awk '$1 == "port" {print $2}' <<< "$SSH_CONFIG")
[[ -n "$SSH_PORTS" ]] || { echo 'No SSH ports found; firewall unchanged.' >&2; exit 1; }
for SSH_PORT in $SSH_PORTS; do
  [[ "$SSH_PORT" =~ ^[0-9]+$ ]] && ((SSH_PORT >= 1 && SSH_PORT <= 65535)) || { echo 'Invalid SSH port.' >&2; exit 1; }
done
DOKPLOY_INSTALLED=false
if command -v docker >/dev/null 2>&1; then
  SWARM_STATE=$(docker info --format '{{.Swarm.LocalNodeState}}') || { echo 'Docker is unavailable; inspect it before bootstrap.' >&2; exit 1; }
  if [ "$SWARM_STATE" = active ]; then
    docker service inspect dokploy >/dev/null 2>&1 || { echo 'Existing Swarm without Dokploy; installer must not reset it.' >&2; exit 1; }
    docker network inspect dokploy-network >/dev/null
    DOKPLOY_INSTALLED=true
  else
    DOCKER_CONTAINERS=$(docker ps -aq)
    DOCKER_VOLUMES=$(docker volume ls -q)
    if [ "$SWARM_STATE" != inactive ] || [ -n "$DOCKER_CONTAINERS" ] || [ -n "$DOCKER_VOLUMES" ]; then
      echo 'Existing Docker state requires manual review; installer not run.' >&2
      exit 1
    fi
  fi
elif [ -d /var/lib/docker ] && [ -n "$(find /var/lib/docker -mindepth 1 -maxdepth 1 -print -quit)" ]; then
  echo 'Docker data exists without a working Docker CLI; restore Docker manually first.' >&2
  exit 1
fi
if [ "$DOKPLOY_INSTALLED" = false ]; then
  for service in nginx apache2; do
    if systemctl is-active --quiet "$service"; then
      echo "$service is active; migrate or stop it deliberately before bootstrap." >&2
      exit 1
    fi
  done
  LISTENERS=$(ss -H -ltn)
  if awk '{print $4}' <<< "$LISTENERS" | grep -Eq ':(80|443|3000)$'; then
    echo 'Dokploy requires free ports 80, 443 and 3000; no services stopped.' >&2
    exit 1
  fi
fi
[[ "$SCRIPT_DIR" != *[[:space:]]* ]] || { echo 'Install path must not contain whitespace (systemd units).' >&2; exit 1; }

if [ ! -f .env ]; then
  echo "Создание файла .env со сгенерированными надёжными паролями..."
  umask 077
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
chmod 600 .env

CURRENT_DOMAIN=$(sed -n 's/^SERVER_DOMAIN=//p' .env | tail -n 1)
if [ -z "$CURRENT_DOMAIN" ] || [ "$CURRENT_DOMAIN" = example.com ]; then
  if [ ! -t 0 ]; then
    echo "❌ Укажите SERVER_DOMAIN в .env и запустите setup.sh повторно." >&2
    exit 1
  fi
  read -r -p "Домен сервера (например, example.org): " CURRENT_DOMAIN
  if [[ ! "$CURRENT_DOMAIN" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}$ ]]; then
    echo "❌ Некорректный SERVER_DOMAIN." >&2
    exit 1
  fi
  sed -i "s/^SERVER_DOMAIN=.*/SERVER_DOMAIN=${CURRENT_DOMAIN}/" .env
fi

[[ "$CURRENT_DOMAIN" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}$ ]] || { echo 'SERVER_DOMAIN must be an unquoted hostname.' >&2; exit 1; }

# Stop before system changes if an existing .env still contains template values.
for key in SERVER_DOMAIN POSTGRES_USER POSTGRES_PASSWORD REDIS_PASSWORD RUSTFS_ACCESS_KEY RUSTFS_SECRET_KEY WHODB_ENCRYPTION_KEY BULWARK_SESSION_SECRET PROXY_USER PROXY_PASSWORD; do
  value=$(sed -n "s/^${key}=//p" .env | tail -n 1)
  case "$value" in
    ''|CHANGE_*|\"CHANGE_*|\'CHANGE_*)
      echo "❌ Укажите действительное значение ${key} в .env перед запуском стека." >&2
      exit 1
      ;;
  esac
  if [ "$key" = SERVER_DOMAIN ]; then
    case "$value" in
      example.com|\"example.com\"|\'example.com\')
        echo "❌ Укажите действительный SERVER_DOMAIN в .env перед запуском стека." >&2
        exit 1
        ;;
    esac
  fi
done

if [ "$DOKPLOY_INSTALLED" = true ]; then docker compose config -q; fi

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
if [ "${SWAP_SIZE_KB:-0}" -eq 0 ]; then
  if [ -e /swapfile ]; then
    echo '/swapfile already exists but no swap is active; inspect it before retrying.' >&2
    exit 1
  fi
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

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y sudo ufw nano vim curl wget git htop net-tools fail2ban python3-systemd age unattended-upgrades ca-certificates gnupg lsb-release software-properties-common apt-transport-https
if [ ! -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
fi
systemctl enable --now unattended-upgrades

# Настройка Fail2Ban
mkdir -p /etc/fail2ban/jail.d
cat > /etc/fail2ban/jail.d/99-server-template.local <<EOF
[sshd]
enabled = true
bantime = 3600
findtime = 600
maxretry = 5
port = $(tr '\n' ',' <<< "$SSH_PORTS" | sed 's/,$//')
backend = systemd
EOF
fail2ban-client -t
systemctl enable fail2ban
systemctl restart fail2ban
for ((attempt = 0; attempt < 15; attempt++)); do
  fail2ban-client status sshd >/dev/null 2>&1 && break
  sleep 1
done
fail2ban-client status sshd >/dev/null

# Настройка UFW
for SSH_PORT in $SSH_PORTS; do
  ufw allow "${SSH_PORT}/tcp" comment 'SSH'
done
ufw default deny incoming
ufw default allow outgoing
ufw allow 80/tcp comment 'HTTP (Traefik)'
ufw allow 443/tcp comment 'HTTPS (Traefik)'
ufw allow 25/tcp comment 'SMTP'
ufw allow 465/tcp comment 'SMTPS'
ufw allow 587/tcp comment 'Submission'
ufw allow 993/tcp comment 'IMAPS'
ufw allow 4190/tcp comment 'ManageSieve'
for OBSOLETE_PORT in 3000 1080 1081; do
  ufw --force delete allow "${OBSOLETE_PORT}/tcp" >/dev/null 2>&1 || true
done
ufw --force enable
echo "✅ UFW активирован. Проверьте отдельно опубликованные Docker-порты: UFW их не фильтрует."

# 6. Настройка Docker Daemon (ротация логов) и установка Dokploy
echo ""
echo "🐳 [5/8] Настройка Docker Daemon и установка Dokploy PaaS..."
mkdir -p /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json << 'EOF'
{
  "live-restore": true,
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF
fi

if [ "$DOKPLOY_INSTALLED" = false ]; then
  echo "Загрузка и запуск официального инсталлятора Dokploy..."
  DOKPLOY_INSTALLER=$(mktemp)
  trap 'rm -f -- "$DOKPLOY_INSTALLER"' EXIT
  curl -fsSL --connect-timeout 10 --max-time 60 -A 'Mozilla/5.0' https://dokploy.com/install.sh -o "$DOKPLOY_INSTALLER"
  printf '%s  %s\n' '92749e5fe1678d1a2dc1e5bad193a1e113fcdbee3cf24193fc14ab85765b6b8a' "$DOKPLOY_INSTALLER" | sha256sum -c -
  DOKPLOY_VERSION=v0.30.8 bash "$DOKPLOY_INSTALLER"
  rm -f -- "$DOKPLOY_INSTALLER"
  trap - EXIT
  echo "Ожидание инициализации Docker и сети Dokploy..."
  sleep 5
else
  echo "✅ Dokploy уже установлен."
fi

# Не перезапускаем работающий Docker: новый daemon.json вступит в силу при плановом обслуживании.
docker service inspect dokploy >/dev/null
[ "$(docker network inspect dokploy-network --format '{{.Driver}} {{.Attachable}}')" = 'overlay true' ] || { echo 'Dokploy overlay network is missing or incompatible.' >&2; exit 1; }
docker compose config -q

# 7. Конфигурация и запуск стека данных
echo ""
echo "🗄️ [6/8] Инициализация стека данных и хранилища (Postgres, Redis, S3, WhoDB, Mail)..."
# Подготовка папки для SSH-ключей удаленного бэкапа
mkdir -p backup/ssh
chmod 700 backup/ssh

# Старый профиль содержал Telegram-токен и был доступен всем локальным пользователям.
rm -f /etc/profile.d/ssh-telegram-alert.sh

mkdir -p backups credentials
chmod 700 backups credentials
chown root:root credentials
BACKUP_AGE_RECIPIENT=$(sed -n 's/^BACKUP_AGE_RECIPIENT=//p' .env | head -n 1)
if [ -z "$BACKUP_AGE_RECIPIENT" ]; then
  if [ ! -f backups/.age-identity ]; then
    age-keygen -o backups/.age-identity >/dev/null 2>&1
  fi
  chmod 600 backups/.age-identity
  BACKUP_AGE_RECIPIENT=$(age-keygen -y backups/.age-identity)
  [[ "$BACKUP_AGE_RECIPIENT" =~ ^age1[0-9a-z]+$ ]] || { echo "Не удалось создать age-ключ бэкапа" >&2; exit 1; }
  if grep -q '^BACKUP_AGE_RECIPIENT=' .env; then
    sed -i "s/^BACKUP_AGE_RECIPIENT=.*/BACKUP_AGE_RECIPIENT=${BACKUP_AGE_RECIPIENT}/" .env
  else
    printf 'BACKUP_AGE_RECIPIENT=%s\n' "$BACKUP_AGE_RECIPIENT" >> .env
  fi
elif [ ! -f backups/.age-identity ]; then
  echo "⚠️ Локальный age-ключ отсутствует. Для восстановления потребуется сохранённый внешний приватный ключ."
fi

# Сборка и запуск контейнеров
echo ""
echo "📦 [8/8] Запуск контейнеров баз данных и хранилища..."
docker compose up -d --build --wait --wait-timeout 300
if ! grep -qE '^BACKUP_REMOTE_HOST=.+$' .env && ! grep -qE '^BACKUP_EXTERNAL_S3_BUCKET=.+$' .env; then
  echo "⚠️ Внешняя копия не настроена: бэкапы останутся на этом VPS."
fi
if [ -f backups/.age-identity ]; then
  echo "Сохраните backups/.age-identity вне VPS: без этого ключа архивы нельзя расшифровать."
fi

cat > /etc/systemd/system/data-backup.service <<EOF
[Unit]
Description=Encrypted offsite backup for Server stack
OnFailure=data-backup-failure.service
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/scripts/run-backup.sh
TimeoutStartSec=6h
EOF
cat > /etc/systemd/system/data-backup-failure.service <<EOF
[Unit]
Description=Report failed Server stack backup

[Service]
Type=oneshot
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/scripts/backup-failure.py
EOF
cat > /etc/systemd/system/data-backup.timer <<'EOF'
[Unit]
Description=Daily Server stack backup

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
Unit=data-backup.service

[Install]
WantedBy=timers.target
EOF
chmod +x "${SCRIPT_DIR}/scripts/run-backup.sh" "${SCRIPT_DIR}/scripts/backup-failure.py"
systemctl daemon-reload
systemctl enable --now data-backup.timer

# Финальный отчёт
SERVER_DOMAIN=$(grep '^SERVER_DOMAIN=' .env 2>/dev/null | cut -d'=' -f2- || echo "")

echo ""
echo "================================================================================"
echo "✅ Стек запущен. Проверьте доступ, внешний бэкап и восстановление перед использованием."
echo "================================================================================"
echo ""
echo "🖥️ ВЕБ-ПАНЕЛИ УПРАВЛЕНИЯ:"
echo "--------------------------------------------------------------------------------"
echo "🚀 Dokploy:                      настройте домен и ограничьте доступ к панели; порт 3000 проверьте снаружи"
if [ -n "$SERVER_DOMAIN" ] && [ "$SERVER_DOMAIN" != "example.com" ]; then
  echo "🔍 WhoDB:                         SSH-туннель к 127.0.0.1:8080"
  echo "🪣 RustFS Web Console:            SSH-туннель к 127.0.0.1:9001"
  echo "🪣 RustFS S3 API Endpoint:       https://s3.${SERVER_DOMAIN}"
  echo "✉️ Stalwart Web/Admin/JMAP:      https://mail.${SERVER_DOMAIN}"
  echo "🌐 Bulwark Webmail:              https://webmail.${SERVER_DOMAIN}"
else
  echo "🔍 WhoDB (Админка СУБД):          http://127.0.0.1:8080 (через SSH туннель)"
  echo "🪣 RustFS Web Console (S3 UI):   http://127.0.0.1:9001/rustfs/console/ (через SSH туннель)"
  echo "🪣 RustFS S3 API Endpoint:       http://127.0.0.1:9000 (локально)"
  echo "✉️ Stalwart Web/Admin/JMAP:      https://mail.<ваш_домен> (настройте SERVER_DOMAIN в .env)"
  echo "🌐 Bulwark Webmail:              https://webmail.<ваш_домен> (настройте SERVER_DOMAIN в .env)"
fi
echo ""
echo "🔐 Мастер-секреты сохранены в ${SCRIPT_DIR}/.env (режим 600)."
echo "--------------------------------------------------------------------------------"
echo "Создайте отдельную роль PostgreSQL через sudo ./scripts/create-project-db.sh <имя_базы>."
echo ""
echo "📬 ПОЧТОВЫЙ СЕРВЕР (Stalwart + Bulwark):"
echo "--------------------------------------------------------------------------------"
echo "• Почтовые порты:              25 (SMTP), 465 (SMTPS), 587 (Submission), 993 (IMAPS), 4190 (Sieve)"
echo "• Первичная настройка почты:    Откройте https://mail.${SERVER_DOMAIN:-<домен>} и завершите мастер настройки"
echo "• Веб-интерфейс почты:          https://webmail.${SERVER_DOMAIN:-<домен>}"
echo "⚠️  ВАЖНО: Для отправки почты запросите у хостинга открытие исходящего 25 порта"
echo "    и пропишите DNS-записи: MX, SPF, DKIM, DMARC и PTR (rDNS)."
echo ""
echo "🛡️ ФОРВАРД-ПРОКСИ (GOST v3 — выход в интернет от IP сервера):"
echo "--------------------------------------------------------------------------------"
echo "• SOCKS5 / HTTP: SSH-туннель к 127.0.0.1:1080 (учётные данные в .env)"
echo "• HTTP CONNECT: SSH-туннель к 127.0.0.1:1081 (учётные данные в .env)"
echo ""
echo "🔗 ДЛЯ ПРИЛОЖЕНИЙ:"
echo "--------------------------------------------------------------------------------"
echo "PostgreSQL: сеть data-app и отдельная роль для проекта."
echo "Redis data-redis: только для доверенных приложений; остальным нужен свой Redis."
echo "S3 из dokploy-network: http://rustfs:9000 с отдельным ключом на бакет."
echo ""
echo "🛠️ ПОЛЕЗНЫЕ СКРИПТЫ В ПАПКЕ scripts/:"
echo "--------------------------------------------------------------------------------"
echo "• Создать базу под проект:  sudo ./scripts/create-project-db.sh <имя_базы>"
echo "• Создать S3 бакет:        sudo ./scripts/s3-make-bucket.sh <имя_бакета>"
echo "• Настроить Git Deploy Key: ./scripts/setup-git-ssh.sh"
echo "• Восстановить базу:        sudo ./scripts/restore.sh"
echo "• Диагностика сервера:      sudo ./scripts/doctor.sh"
echo "================================================================================"
