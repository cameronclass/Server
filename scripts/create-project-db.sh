#!/usr/bin/env bash
set -e

# ==============================================================================
# Создание новой изолированной базы данных и пользователя в PostgreSQL
# ==============================================================================

if [ -z "$1" ]; then
  echo "Использование: ./scripts/create-project-db.sh <имя_базы> [имя_пользователя] [пароль]"
  echo "Пример:        ./scripts/create-project-db.sh shop_db"
  echo "Пример с кастомными данными: ./scripts/create-project-db.sh shop_db shop_user my_secret_pass"
  exit 1
fi

PROJECT_DB="$1"
PROJECT_USER="${2:-${PROJECT_DB}_user}"
PROJECT_PASS="${3:-$(openssl rand -hex 12)}"

CONTAINER_NAME="data-postgres"

# Проверяем, запущен ли контейнер PostgreSQL
if ! docker ps --format '{{.Names}}' | grep -q "^${CONTAINER_NAME}$"; then
  echo "❌ Ошибка: Контейнер ${CONTAINER_NAME} не запущен!"
  echo "Сначала запустите стек: docker compose up -d"
  exit 1
fi

echo "🚀 Создание базы данных '${PROJECT_DB}' и пользователя '${PROJECT_USER}'..."

docker exec -i "$CONTAINER_NAME" psql -U postgres <<EOF >/dev/null
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = '${PROJECT_USER}') THEN
    CREATE ROLE "${PROJECT_USER}" WITH LOGIN PASSWORD '${PROJECT_PASS}';
  ELSE
    ALTER ROLE "${PROJECT_USER}" WITH PASSWORD '${PROJECT_PASS}';
  END IF;
END
\$\$;

SELECT 'CREATE DATABASE "${PROJECT_DB}" OWNER "${PROJECT_USER}"'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '${PROJECT_DB}')\gexec

GRANT ALL PRIVILEGES ON DATABASE "${PROJECT_DB}" TO "${PROJECT_USER}";
\c "${PROJECT_DB}"
GRANT ALL ON SCHEMA public TO "${PROJECT_USER}";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO "${PROJECT_USER}";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO "${PROJECT_USER}";
EOF

echo ""
echo "================================================================================"
echo "🎉 База данных и пользователь успешно созданы и изолированы!"
echo "================================================================================"
echo "База данных:    ${PROJECT_DB}"
echo "Пользователь:   ${PROJECT_USER}"
echo "Пароль:         ${PROJECT_PASS}"
echo ""
echo "📋 Строки подключения для ваших приложений:"
echo ""
echo "1. Для приложений внутри Dokploy (в общей сети dokploy-network):"
echo "DATABASE_URL=\"postgresql://${PROJECT_USER}:${PROJECT_PASS}@data-postgres:5432/${PROJECT_DB}?schema=public\""
echo ""
echo "2. Для приложений прямо на хосте VPS (через 127.0.0.1):"
echo "DATABASE_URL=\"postgresql://${PROJECT_USER}:${PROJECT_PASS}@127.0.0.1:5432/${PROJECT_DB}?schema=public\""
echo ""
echo "3. Для Laravel (.env в Dokploy):"
echo "DB_CONNECTION=pgsql"
echo "DB_HOST=data-postgres"
echo "DB_PORT=5432"
echo "DB_DATABASE=${PROJECT_DB}"
echo "DB_USERNAME=${PROJECT_USER}"
echo "DB_PASSWORD=${PROJECT_PASS}"
echo ""
echo "4. Для Python / Django / SQLAlchemy:"
echo "DATABASE_URL=\"postgresql://${PROJECT_USER}:${PROJECT_PASS}@data-postgres:5432/${PROJECT_DB}\""
echo ""
echo "⚡ Redis (кэш и очереди в Dokploy):"
ENV_FILE=""
if [ -f .env ]; then ENV_FILE=".env"; elif [ -f "$(dirname "$0")/../.env" ]; then ENV_FILE="$(dirname "$0")/../.env"; fi
REDIS_PASS=""
if [ -n "$ENV_FILE" ]; then REDIS_PASS=$(grep '^REDIS_PASSWORD=' "$ENV_FILE" 2>/dev/null | cut -d'=' -f2- || true); fi
if [ -n "$REDIS_PASS" ]; then
  echo "REDIS_HOST=data-redis"
  echo "REDIS_PORT=6379"
  echo "REDIS_PASSWORD=${REDIS_PASS}"
  echo "REDIS_URL=\"redis://:${REDIS_PASS}@data-redis:6379\""
else
  echo "REDIS_HOST=data-redis"
  echo "REDIS_PORT=6379"
fi
echo "================================================================================"
