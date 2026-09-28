# 🚀 All-in-One VPS Production Server Template

Готовый шаблон для настройки чистого VPS-сервера (Ubuntu 22.04 / 24.04, Debian 12) под ключ.

Объединяет в единую экосистему собственный **PaaS Dokploy** (сборка и деплой приложений из GitHub, Traefik, автоматический выпуск SSL Let's Encrypt), изолированный **стек баз данных и объектного хранилища** (PostgreSQL 16, Redis, SeaweedFS S3, WhoDB, Filestash) и **систему автоматических бэкапов в S3 и Telegram**.

---

## 💡 Что входит в шаблон

1. **Системный уровень (OS & Security)**:
   - Автоматическое создание **Swap 4GB** (защищает сервер от зависаний при тяжёлой сборке проектов `npm run build` / Docker).
   - Настройка файрвола **UFW**: открыты только порты `22` (SSH), `80` (HTTP), `443` (HTTPS) и временный `3000` (Dokploy). Порты баз данных закрыты от внешних сканеров в интернете.
2. **Уровень управления и деплоя (Dokploy + Traefik)**:
   - Полноценный персональный PaaS (альтернатива Vercel / Heroku / Coolify).
   - Автоматический деплой проектов по пушу в GitHub.
   - Traefik под капотом: динамическая маршрутизация доменов и поддоменов с мгновенным выпуском бесплатных SSL-сертификатов.
3. **Уровень данных и хранилища (Postgres + Redis + S3)**:
   - **PostgreSQL 16 Alpine**: оптимизирован для стабильной работы и низкого потребления памяти.
   - **Redis Alpine**: кэш и очереди задач (BullMQ) с постоянным сохранением данных на диск (AOF) и защитой памяти.
   - **SeaweedFS S3**: современная замена MinIO. Совместим со стандартным AWS S3 SDK, сверхбыстрый и лёгкий.
   - **WhoDB**: современная веб-панель для работы с PostgreSQL и Redis прямо из браузера.
   - **Filestash**: визуальный веб-диск в стиле Google Drive / Яндекс Диск для просмотра картинок, предпросмотра файлов и загрузки drag-and-drop.
4. **Уровень автоматизации и бэкапов**:
   - Автоматический cron (каждую ночь в 03:00).
   - Создание полных дампов кластера и точечных дампов по каждой базе данных.
   - Сохранение локально в `./backups/` и выгрузка в S3-бакет `backups`.
   - Уведомления и отправка архивов в Telegram с умной защитой от лимита в 50 МБ.
   - Скрипт восстановления данных в 1 клик (`./scripts/restore.sh`).

---

## 🏗️ Архитектура системы

```mermaid
flowchart TD
    subgraph Host["VPS Сервер (Ubuntu 22.04 / 24.04)"]
        subgraph Ingress["Входной трафик (Traefik)"]
            Ports["Порты 80 / 443 + Auto-SSL"]
        end

        subgraph PaaS["Платформа Dokploy (:3000)"]
            DP["Dokploy Core"]
            App1["Next.js / Frontend"]
            App2["API / Node.js / Laravel"]
            App3["Telegram-боты"]
        end

        subgraph DataStack["Стек данных (dokploy-network)"]
            PG[("PostgreSQL 16<br/>127.0.0.1:5432")]
            RD[("Redis (Кэш & Очереди)<br/>127.0.0.1:6379")]
            S3["SeaweedFS S3<br/>:9000"]
            WhoDB["WhoDB (Админка БД)<br/>:8080"]
            Files["Filestash (Веб-диск)<br/>:8334"]
            Backup["Backup Service (Cron 03:00)"]
        end
    end

    subgraph Internet["Внешний мир"]
        Users["Пользователи сайта"]
        Admin["Администратор"]
        GH["GitHub (Webhooks)"]
        TG["Telegram Бот"]
    end

    Users -->|HTTPS: yourdomain.com| Ports
    Admin -->|HTTPS: db.yourdomain.com| Ports
    Admin -->|HTTPS: files.yourdomain.com| Ports
    GH -->|Git Push Deploy| DP

    Ports --> App1
    Ports --> App2
    Ports --> WhoDB
    Ports --> Files

    App1 & App2 & App3 -.->|Внутренняя сеть| PG
    App1 & App2 & App3 -.->|Внутренняя сеть| RD
    App1 & App2 & App3 -.->|Внутренняя сеть| S3

    Backup -->|Дамп| PG
    Backup -->|Репликация| S3
    Backup -->|Отчёт / Дамп| TG
```

### Потребление оперативной памяти

| Компонент | Назначение | Потребление RAM |
| :--- | :--- | :--- |
| **ОС Linux + Ядро** | Базовая система (Ubuntu) | ~120–150 МБ |
| **Dokploy + Traefik** | PaaS + Прокси + SSL | ~200–250 МБ |
| **PostgreSQL 16** | Основная СУБД | ~60–100 МБ |
| **Redis** | Кэш и очереди | ~20–30 МБ |
| **SeaweedFS S3** | Объектное хранилище | ~80–100 МБ |
| **WhoDB** | Веб-админка БД | ~90–120 МБ |
| **Filestash** | Веб-диск для S3 | ~130–160 МБ |
| **Backup** | Фоновый бэкапер | ~5–10 МБ |
| **ИТОГО НА ВСЮ ИНФРАСТРУКТУРУ** | **Полная серверная экосистема** | **~700–850 МБ** |

На сервере с **2 ГБ RAM** свободно остаётся более **1.1 ГБ чистой памяти** под сами проекты.

---

## ⚡ Вариант 1: Быстрый запуск за 1 клик (Рекомендуется)

На чистом арендованном сервере выполните:

```bash
# 1. Перейдите в системную папку /opt
cd /opt

# 2. Склонируйте репозиторий
git clone https://github.com/cameronclass/Server.git
cd Server

# 3. Запустите мастер-скрипт настройки
chmod +x setup.sh
sudo ./setup.sh
```

### Что сделает скрипт автоматически:
1. Проверит и активирует Swap 4GB и настроит ядро Linux.
2. Установит необходимые пакеты и настроит UFW файрвол.
3. Установит Dokploy и запустит Traefik.
4. Создаст `.env` с надёжными случайными мастер-паролями для PostgreSQL и S3.
5. Соберёт и запустит стек баз данных в общей сети `dokploy-network`.
6. Выведет в консоль готовые ссылки и пароли для подключения.

---

## 🛠️ Вариант 2: Пошаговая ручная установка

Если вы хотите полностью контролировать каждый шаг или настраивать сервер вручную:

### Шаг 1. Настройка Swap (Защита от OOM)
```bash
# Создание swapfile на 4 ГБ
fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab

# Оптимизация параметров ядра
sysctl vm.swappiness=10
sysctl vm.vfs_cache_pressure=50
```

### Шаг 2. Обновление пакетов и файрвол (UFW)
```bash
apt-get update -y && apt-get upgrade -y
apt-get install -y curl git ufw jq htop ca-certificates gnupg

# Настройка правил файрвола
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 3000/tcp
ufw enable
```

### Шаг 3. Установка Dokploy
```bash
curl -sSL https://dokploy.com/install.sh | sh
```
После завершения Dokploy поднимет Docker, сеть `dokploy-network` и интерфейс на порту 3000.

### Шаг 4. Клонирование шаблона и настройка переменных
```bash
cd /opt
git clone https://github.com/cameronclass/Server.git
cd Server

cp .env.example .env
nano .env
```
Задайте свои пароли для `POSTGRES_PASSWORD`, `S3_ROOT_PASSWORD` и при желании токены Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).

### Шаг 5. Запуск стека данных
```bash
docker compose up -d --build
```

### Шаг 6. Проверка здоровья системы
```bash
./scripts/doctor.sh
```

---

## 🌐 Настройка доменов и Auto-HTTPS через Traefik

Направьте A-записи вашего домена (например, `yourdomain.com` и `*.yourdomain.com`) на IP-адрес вашего сервера.

В `.env` файле укажите ваш домен:
```env
SERVER_DOMAIN=yourdomain.com
LETSENCRYPT_EMAIL=admin@yourdomain.com
```

После перезапуска `docker compose up -d` Traefik автоматически выпустит SSL-сертификаты и откроет сервисы по красивым HTTPS-адресам:
- `https://db.yourdomain.com` ➔ панель **WhoDB**
- `https://files.yourdomain.com` ➔ веб-диск **Filestash**
- `https://s3.yourdomain.com` ➔ **S3 API**

А в самой панели Dokploy (`http://<IP>:3000`) вы можете привязать домен панели управления (например, `deploy.yourdomain.com`).

---

## 🚀 Деплой ваших проектов в Dokploy

Когда вы создаете новый проект в Dokploy (Next.js, Laravel, FastAPI, Telegram-бот):

1. В Dokploy нажмите **Create Application** ➔ выберите **GitHub** ➔ укажите репозиторий и ветку.
2. В разделе **Environment** укажите переменные подключения к нашей базе данных:

```env
# Для Node.js / Prisma:
DATABASE_URL="postgresql://my_user:my_password@data-postgres:5432/my_project?schema=public"

# Для Redis:
REDIS_HOST="data-redis"
REDIS_PORT=6379

# Для S3:
S3_ENDPOINT="http://data-s3:9000"
AWS_ACCESS_KEY_ID="admin"
AWS_SECRET_ACCESS_KEY="ваш_s3_пароль"
```

3. В разделе **Domains** введите домен сайта (например, `api.yourdomain.com`).
4. Нажмите **Deploy**. Traefik сам подключит SSL, а контейнер приложения подключится к БД через быструю внутреннюю сеть `dokploy-network`.

---

## 🔐 Изоляция баз данных под проекты

Никогда не используйте суперпользователя `postgres` в боевых сайтах! Для каждого отдельного сайта создавайте изолированную базу:

```bash
./scripts/create-project-db.sh <имя_базы>
```

Пример:
```bash
./scripts/create-project-db.sh portal_prod
```

Скрипт автоматически:
1. Создаст пользователя `portal_prod_user` со случайным сильным паролем.
2. Создаст базу `portal_prod` и назначит пользователя владельцем.
3. Выведет готовые строки подключения для копирования в настройки Dokploy (Node.js, Laravel, Python, Redis).

---

## 🪣 Работа с S3-хранилищем (SeaweedFS)

### Создание бакетов:
```bash
./scripts/s3-make-bucket.sh uploads
./scripts/s3-make-bucket.sh avatars
```

### Подключение в коде (Node.js AWS SDK v3):
```typescript
import { S3Client, PutObjectCommand } from "@aws-sdk/client-s3";

const s3 = new S3Client({
  endpoint: process.env.S3_ENDPOINT || "http://data-s3:9000",
  region: "us-east-1",
  credentials: {
    accessKeyId: process.env.AWS_ACCESS_KEY_ID!,
    secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY!,
  },
  forcePathStyle: true,
});
```

---

## 💾 Автоматические бэкапы и Disaster Recovery

- **Расписание**: каждую ночь в 03:00 (настраивается в `.env`).
- **Что сохраняется**: полный дамп всех баз (`pg_all_databases_*.sql.gz`) + отдельные дампы каждой пользовательской базы (`db_<name>_*.sql.gz`).
- **Куда летит**: в локальную папку `./backups/` на сервере + в S3-бакет `backups` + файл/алерт в Telegram.
- **Защита Telegram**: если дамп больше 48 МБ (лимит Telegram Bot API 50 МБ), бот не ломается, а присылает структурированное уведомление со статусом и размером.

### Восстановление данных:
```bash
./scripts/restore.sh
```
Скрипт выведет список всех доступных дампов с размерами и датами, запросит подтверждение `yes` и безопасно восстановит данные.

---

## 🩺 Диагностика сервера

В любой момент вы можете проверить здоровье сервера одной командой:
```bash
./scripts/doctor.sh
```
Скрипт покажет свободную память, статус Swap, правила UFW, состояние каждого контейнера и пинг к PostgreSQL, Redis, S3 и Dokploy.

---

## 📜 Лицензия
MIT — свободно используйте для всех своих серверов и проектов.
