#!/usr/bin/env bash
set -e

# ==============================================================================
# Генерация SSH-ключа сервера для Git (GitHub / GitLab Deploy Key)
# ==============================================================================

KEY_NAME="${1:-server}"
KEY_PATH="$HOME/.ssh/${KEY_NAME}"

echo "================================================================================"
echo "🐙 НАСТРОЙКА СВЯЗИ С GIT (GITHUB / GITLAB ПО SSH)"
echo "================================================================================"
echo "Имя ключа: ${KEY_NAME} (${KEY_PATH}.pub)"

mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"

if [ -f "$KEY_PATH" ]; then
  echo "ℹ️ Ключ '${KEY_PATH}' уже существует, использую его."
else
  echo "🗝️ Генерация нового SSH-ключа ed25519: ${KEY_PATH}..."
  ssh-keygen -t ed25519 -C "vps-${KEY_NAME}-key-$(hostname)" -f "$KEY_PATH" -N ""
  chmod 600 "$KEY_PATH"
  echo "✅ Ключ успешно создан."
fi

# Настройка ~/.ssh/config, чтобы Git автоматически использовал этот ключ для github.com
SSH_CONFIG="$HOME/.ssh/config"
touch "$SSH_CONFIG"
chmod 600 "$SSH_CONFIG"

if ! grep -q "IdentityFile.*${KEY_PATH}" "$SSH_CONFIG" 2>/dev/null; then
  echo "Настройка ~/.ssh/config для автоматического использования ключа ${KEY_PATH}..."
  cat >> "$SSH_CONFIG" << EOF

Host github.com
    HostName github.com
    User git
    IdentityFile ${KEY_PATH}
    IdentitiesOnly yes
EOF
  echo "✅ Конфиг ~/.ssh/config обновлен."
fi

PUB_KEY=$(cat "${KEY_PATH}.pub")

echo ""
echo "📋 ВАШ ПУБЛИЧНЫЙ КЛЮЧ СЕРВЕРА ДЛЯ GIT (${KEY_NAME}.pub):"
echo "--------------------------------------------------------------------------------"
echo -e "\033[1;32m${PUB_KEY}\033[0m"
echo "--------------------------------------------------------------------------------"
echo ""
echo "👉 СЛЕДУЮЩИЙ ШАГ:"
echo "1. Скопируйте зелёную строчку ключа выше."
echo "2. Добавьте его на GitHub:"
echo "   • Вариант А (Доступ ко всем вашим репозиториям): https://github.com/settings/keys"
echo "   • Вариант Б (Только для одного репозитория): Настройки репозитория ➔ Deploy Keys ➔ Add deploy key"
echo "     (если планируете делать git push с сервера, отметьте галочку 'Allow write access')"
echo ""
read -r -p "Нажмите [ENTER] после того, как добавите ключ на GitHub, для проверки связи..."

echo ""
echo "📡 Проверка соединения с GitHub..."
set +e
GITHUB_OUTPUT=$(ssh -T -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 git@github.com 2>&1)
EXIT_CODE=$?
set -e

if echo "$GITHUB_OUTPUT" | grep -qi "successfully authenticated"; then
  echo "🎉 УСПЕХ! Связь с GitHub установлена:"
  echo "$GITHUB_OUTPUT"
elif [ $EXIT_CODE -eq 1 ] && echo "$GITHUB_OUTPUT" | grep -qi "authenticated"; then
  echo "🎉 УСПЕХ! Связь с GitHub установлена:"
  echo "$GITHUB_OUTPUT"
else
  echo ""
  echo "❌ ОШИБКА АВТОРИЗАЦИИ В GITHUB:"
  echo "$GITHUB_OUTPUT"
  echo ""
  echo "🔍 ЧТО ПРОВЕРИТЬ И КАК ИСПРАВИТЬ:"
  echo "1. Убедитесь, что скопировали строку ключа ПОЛНОСТЬЮ от 'ssh-ed25519' до конца."
  echo "2. Если добавляли в Deploy Keys конкретного репозитория, убедитесь, что клонируете именно этот репозиторий."
  echo "3. Проверьте права на сервере: chmod 600 ${KEY_PATH} && chmod 600 ~/.ssh/config"
  echo "4. Попробуйте повторить проверку вручную: ssh -Tv -i ${KEY_PATH} git@github.com"
  exit 1
fi

echo "================================================================================"
