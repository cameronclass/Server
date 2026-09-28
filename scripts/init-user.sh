#!/usr/bin/env bash
set -e

# ==============================================================================
# Создание администратора и хард-настройка SSH (init-user.sh)
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "❌ Этот скрипт должен быть запущен с правами root!"
  exit 1
fi

USERNAME="${1:-}"
SSH_PUB_KEY="${2:-}"

if [ -z "$USERNAME" ]; then
  read -r -p "Введите имя нового администратора [по умолчанию: admin]: " USERNAME
  USERNAME="${USERNAME:-admin}"
fi

if [ -z "$SSH_PUB_KEY" ]; then
  echo ""
  echo "Вставьте ваш публичный ключ SSH (начинается с ssh-ed25519 или ssh-rsa):"
  read -r SSH_PUB_KEY
fi
if [ "$USERNAME" = root ] || ! [[ "$USERNAME" =~ ^[a-z_][a-z0-9_-]*$ ]] || ! [[ "$SSH_PUB_KEY" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256)[[:space:]]+[A-Za-z0-9+/=]+([[:space:]].*)?$ ]]; then
  echo "❌ Неверное имя пользователя или формат публичного SSH-ключа."
  exit 1
fi

echo ""
echo "🚀 Создание пользователя '${USERNAME}'..."

# 1. Создание пользователя
if id "$USERNAME" >/dev/null 2>&1; then
  echo "ℹ️ Пользователь '${USERNAME}' уже существует, обновляю права..."
else
  adduser --disabled-password --gecos "" "$USERNAME"
  echo "✅ Пользователь '${USERNAME}' создан."
fi

# 2. Добавление в группу sudo
usermod -aG sudo "$USERNAME"

# Настройка sudo без постоянного ввода пароля (для удобства деплоя и автоматизации)
echo "$USERNAME ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/90-${USERNAME}"
chmod 440 "/etc/sudoers.d/90-${USERNAME}"

# 3. Установка SSH ключа
USER_HOME=$(getent passwd "$USERNAME" | cut -d: -f6)
USER_SSH_DIR="${USER_HOME}/.ssh"
mkdir -p "$USER_SSH_DIR"
touch "${USER_SSH_DIR}/authorized_keys"
grep -Fqx -- "$SSH_PUB_KEY" "${USER_SSH_DIR}/authorized_keys" || printf '%s\n' "$SSH_PUB_KEY" >> "${USER_SSH_DIR}/authorized_keys"
chmod 700 "$USER_SSH_DIR"
chmod 600 "${USER_SSH_DIR}/authorized_keys"
chown -R "${USERNAME}:${USERNAME}" "$USER_SSH_DIR"

echo "✅ SSH-ключ успешно установлен для '${USERNAME}'."

# 4. Харденинг SSH конфигурации
echo ""
echo "🔒 Защита SSH-сервера (отключение входа по паролям и root)..."

SSHD_CONFIG="/etc/ssh/sshd_config"
# Бэкап конфига
cp "$SSHD_CONFIG" "${SSHD_CONFIG}.backup_$(date +%Y%m%d%H%M%S)"

# Настройка параметров
ensure_sshd_param() {
  local param="$1"
  local val="$2"
  if grep -qE "^[#]*\s*${param}\s+" "$SSHD_CONFIG"; then
    sed -i -E "s/^[#]*\s*${param}\s+.*/${param} ${val}/" "$SSHD_CONFIG"
  else
    echo "${param} ${val}" >> "$SSHD_CONFIG"
  fi
}

ensure_sshd_param "PermitRootLogin" "no"
ensure_sshd_param "PasswordAuthentication" "no"
ensure_sshd_param "KbdInteractiveAuthentication" "no"
ensure_sshd_param "PubkeyAuthentication" "yes"
ensure_sshd_param "X11Forwarding" "no"
ensure_sshd_param "MaxAuthTries" "4"

# sshd_config.d загружается до основных правил на Ubuntu. Проверяем итоговую конфигурацию.
if ! sshd -t || [ "$(sshd -T | awk '$1 == "passwordauthentication" {print $2; exit}')" != "no" ] || [ "$(sshd -T | awk '$1 == "permitrootlogin" {print $2; exit}')" != "no" ]; then
  echo "❌ SSH-конфигурация не прошла проверку; служба не перезапущена."
  exit 1
fi

# 5. Перезапуск SSH
if systemctl is-active --quiet ssh; then
  systemctl restart ssh
elif systemctl is-active --quiet sshd; then
  systemctl restart sshd
else
  service ssh restart || service sshd restart
fi

SERVER_IP=$(curl -s --connect-timeout 3 https://api.ipify.org || hostname -I | awk '{print $1}')

echo ""
echo "================================================================================"
echo "🎉 ПОЛЬЗОВАТЕЛЬ '${USERNAME}' НАСТРОЕН, SSH ЗАЩИЩЕН!"
echo "================================================================================"
echo ""
echo "⚠️  КРИТИЧЕСКИ ВАЖНО: НЕ ЗАКРЫВАЙТЕ ЭТО ОКНО ТЕРМИНАЛА!"
echo ""
echo "Откройте НОВУЮ вкладку на вашем компьютере и проверьте вход:"
echo "👉 ssh ${USERNAME}@${SERVER_IP}"
echo ""
echo "Если вход по ключу прошел успешно — сервер защищен, старое окно можно закрыть."
echo "Все дальнейшие действия выполняйте под пользователем: ${USERNAME}"
echo "================================================================================"
