#!/usr/bin/env bash
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [ -f "${ROOT_DIR}/.env" ]; then
    ENV_FILE="${ROOT_DIR}/.env"
elif [ -f "${HOME}/Server/.env" ]; then
    ENV_FILE="${HOME}/Server/.env"
else
    echo "❌ Ошибка: файл .env не найден!"
    exit 1
fi

echo "🔄 Считываем учетные данные из $ENV_FILE..."

# Load variables safely
set -a
source <(grep -E '^[A-Za-z0-9_]+=' "$ENV_FILE")
set +a

echo "---------------------------------------------------------"

# 1. Dokploy
if [ -n "$DOKPLOY_ADMIN_PASSWORD" ] || [ -n "$DOKPLOY_ADMIN_EMAIL" ]; then
    echo "⚙️  1. Применяем учетные данные Dokploy (${DOKPLOY_ADMIN_EMAIL:-kamrankutumov@gmail.com})..."
    DOKPLOY_CONTAINER=$(docker ps -q -f name=dokploy.1 | head -n 1)
    DOKPLOY_PG=$(docker ps -q -f name=dokploy-postgres | head -n 1)
    if [ -n "$DOKPLOY_CONTAINER" ] && [ -n "$DOKPLOY_PG" ]; then
        if [ -n "$DOKPLOY_ADMIN_EMAIL" ]; then
            docker exec -i "$DOKPLOY_PG" psql -U dokploy -d dokploy -c "UPDATE \"user\" SET email = '$DOKPLOY_ADMIN_EMAIL' WHERE id = '7EoFKQzBapnwcFY5z9Bl5B8R4C9GWny9';" > /dev/null
            echo "   ✅ Email Dokploy обновлен на: $DOKPLOY_ADMIN_EMAIL"
        fi
        if [ -n "$DOKPLOY_ADMIN_PASSWORD" ]; then
            BCRYPT_HASH=$(docker exec "$DOKPLOY_CONTAINER" node -e "const b = require('bcrypt'); console.log(b.hashSync(process.argv[1], 10));" "$DOKPLOY_ADMIN_PASSWORD")
            docker exec -i "$DOKPLOY_PG" psql -U dokploy -d dokploy -c "UPDATE \"account\" SET password = '$BCRYPT_HASH' WHERE user_id = '7EoFKQzBapnwcFY5z9Bl5B8R4C9GWny9';" > /dev/null
            echo "   ✅ Пароль Dokploy обновлен в базе данных."
        fi
    else
        echo "   ⚠️ Контейнеры Dokploy не найдены, пропускаем."
    fi
fi

# 2. WhoDB (Traefik BasicAuth for data.gamebis.ru)
if [ -n "$WHODB_PASSWORD" ]; then
    echo "⚙️  2. Применяем пароль WhoDB (data.gamebis.ru, логин: ${WHODB_USER:-admin})..."
    export WHODB_USER_NAME="${WHODB_USER:-admin}"
    export APR1_HASH=$(openssl passwd -apr1 "$WHODB_PASSWORD")
    
    python3 -c "
import os
user = os.environ.get('WHODB_USER_NAME', 'admin')
pwd_hash = os.environ.get('APR1_HASH', '')

with open('/etc/dokploy/traefik/dynamic/gamebis-platform.yml', 'r') as f:
    lines = f.readlines()
new_lines = []
skip = False
for line in lines:
    if 'whodb-auth:' in line:
        new_lines.append(line)
        new_lines.append('      basicAuth:\n')
        new_lines.append('        users:\n')
        new_lines.append(f'          - \"{user}:{pwd_hash}\"\n')
        skip = True
    elif skip:
        if 'routers:' in line:
            skip = False
            new_lines.append('\n  routers:\n')
    else:
        new_lines.append(line)

with open('/tmp/gamebis-platform.yml', 'w') as f:
    f.writelines(new_lines)
"
    docker run --rm -v /tmp:/src -v /etc/dokploy/traefik/dynamic:/dst alpine cp /src/gamebis-platform.yml /dst/gamebis-platform.yml
    rm -f /tmp/gamebis-platform.yml
    echo "   ✅ Traefik BasicAuth для data.gamebis.ru обновлен (применяется мгновенно)."
fi

# 3. Stalwart Mail & Bulwark Webmail
if [ -n "$STALWART_ADMIN_PASSWORD" ]; then
    echo "⚙️  3. Применяем пароль почты Stalwart & Webmail (логин: ${STALWART_ADMIN_USER:-admin})..."
    STALWART_USER_NAME="${STALWART_ADMIN_USER:-admin}"
    MAIL_ENV="/etc/dokploy/compose/infrastructure-mail-to1190/code/.env"
    if [ -f "$MAIL_ENV" ]; then
        docker run --rm -v /etc/dokploy/compose/infrastructure-mail-to1190/code:/mail alpine sh -c "
sed -i '/STALWART_RECOVERY_ADMIN/d' /mail/.env
echo 'STALWART_RECOVERY_ADMIN=\"${STALWART_USER_NAME}:${STALWART_ADMIN_PASSWORD}\"' >> /mail/.env
"
        cd /etc/dokploy/compose/infrastructure-mail-to1190/code && docker compose up -d stalwart > /dev/null 2>&1
        echo "   ✅ Stalwart recovery admin обновлен и перезапущен."
    else
        echo "   ⚠️ Файл $MAIL_ENV не найден."
    fi
fi

echo "---------------------------------------------------------"
echo "🎉 Готово! Все изменения из .env применены во всех сервисах."
