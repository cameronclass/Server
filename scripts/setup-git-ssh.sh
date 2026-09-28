#!/usr/bin/env bash
set -e

# ==============================================================================
# Генерация SSH-ключа сервера для Git (GitHub / GitLab Deploy Key)
# ==============================================================================

KEY_PATH="$HOME/.ssh/id_ed25519"

echo "================================================================================"
echo "🐙 НАСТРОЙКА СВЯЗИ С GIT (GITHUB / GITLAB ПО SSH)"
echo "================================================================================"

mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"

if [ -f "$KEY_PATH" ]; then
  echo "ℹ️ SSH-ключ уже существует: ${KEY_PATH}"
else
  echo "🗝️ Генерация нового SSH-ключа ed25519 для сервера..."
  ssh-keygen -t ed25519 -C "server-deploy-key-$(hostname)" -f "$KEY_PATH" -N ""
  echo "✅ Ключ успешно создан."
fi

PUB_KEY=$(cat "${KEY_PATH}.pub")

echo ""
echo "📋 ВАШ ПУБЛИЧНЫЙ КЛЮЧ СЕРВЕРА ДЛЯ GIT:"
echo "--------------------------------------------------------------------------------"
echo -e "\033[1;32m${PUB_KEY}\033[0m"
echo "--------------------------------------------------------------------------------"
echo ""
echo "👉 СЛЕДУЮЩИЙ ШАГ:"
echo "1. Скопируйте зеленую строчку ключа выше."
echo "2. Добавьте его на GitHub:"
echo "   • Для всех репозиториев профиля: https://github.com/settings/keys"
echo "   • Либо только для одного проекта: Настройки репозитория ➔ Deploy Keys ➔ Add deploy key"
echo ""
read -r -p "Нажмите [ENTER] после того, как добавите ключ на GitHub, для проверки связи..."

echo ""
echo "📡 Проверка соединения с GitHub..."
set +e
GITHUB_OUTPUT=$(ssh -T -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 git@github.com 2>&1)
EXIT_CODE=$?
set -e

if echo "$GITHUB_OUTPUT" | grep -q "successfully authenticated"; then
  echo "🎉 УСПЕХ! Связь с GitHub установлена:"
  echo "$GITHUB_OUTPUT"
elif [ $EXIT_CODE -eq 1 ]; then
  # GitHub returns exit code 1 on success because it denies shell access, but message says 'successfully authenticated'
  if echo "$GITHUB_OUTPUT" | grep -qi "authenticated"; then
    echo "🎉 УСПЕХ! Связь с GitHub установлена:"
    echo "$GITHUB_OUTPUT"
  else
    echo "⚠️ Ответ от GitHub:"
    echo "$GITHUB_OUTPUT"
  fi
else
  echo "⚠️ Ответ от сервера Git:"
  echo "$GITHUB_OUTPUT"
  echo "Если пишет 'Permission denied', проверьте, правильно ли скопирован ключ в Deploy Keys."
fi

echo "================================================================================"
