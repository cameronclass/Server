#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Генерация SSH-ключа сервера для Git (GitHub / GitLab Deploy Key)
# ==============================================================================

KEY_NAME="${1:-server}"
[[ "$KEY_NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$ ]] || { echo 'Invalid key name.' >&2; exit 1; }
KEY_PATH="$HOME/.ssh/${KEY_NAME}"
GIT_HOST="github-${KEY_NAME}"
for path in "$KEY_PATH" "${KEY_PATH}.pub" "$HOME/.ssh/${KEY_NAME}.config"; do
  [[ ! -L "$path" ]] || { echo "Refusing SSH symlink: $path" >&2; exit 1; }
done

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

# Use a dedicated config so an earlier github.com key cannot mask this one.
SSH_CONFIG="$HOME/.ssh/${KEY_NAME}.config"
if [ -e "$SSH_CONFIG" ]; then
  echo "Using existing $SSH_CONFIG; verify its IdentityFile before cloning."
else
  (umask 077; cat > "$SSH_CONFIG" <<CONFIG
Host ${GIT_HOST}
    HostName github.com
    User git
    IdentityFile ${KEY_PATH}
    IdentitiesOnly yes
CONFIG
  )
fi
chmod 600 "$KEY_PATH" "$SSH_CONFIG"
PUBLIC_KEY=$(ssh-keygen -y -P '' -f "$KEY_PATH")
printf '%s\n' "$PUBLIC_KEY" > "${KEY_PATH}.pub"
EFFECTIVE_CONFIG=$(ssh -G -F "$SSH_CONFIG" "$GIT_HOST")
[ "$(awk '$1 == "identityfile" {print $2}' <<< "$EFFECTIVE_CONFIG")" = "$KEY_PATH" ] &&
  grep -Fxq 'hostname github.com' <<< "$EFFECTIVE_CONFIG" || { echo 'Existing key config selects an unexpected identity/host; review manually.' >&2; exit 1; }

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
echo "   • Добавьте ключ в нужный репозиторий: Settings ➔ Deploy Keys ➔ Add deploy key"
echo "   • Оставьте 'Allow write access' выключенным для git clone и git pull"
echo ""
read -r -p "Нажмите [ENTER] после того, как добавите ключ на GitHub, для проверки связи..."

echo ""
echo "📡 Проверка соединения с GitHub..."
set +e
GITHUB_OUTPUT=$(ssh -T -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -F "$SSH_CONFIG" -i "$KEY_PATH" -o BatchMode=yes "git@$GIT_HOST" 2>&1)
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
  echo "4. Попробуйте повторить проверку вручную: ssh -F ${SSH_CONFIG} -Tv -i ${KEY_PATH} git@${GIT_HOST}"
  exit 1
fi

echo "================================================================================"

printf 'Clone with this repository key: GIT_SSH_COMMAND="ssh -F %s" git clone git@%s:OWNER/REPO.git\n' "$SSH_CONFIG" "$GIT_HOST"
