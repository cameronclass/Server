# 🛡️ Universal Production Server Template (Ubuntu LTS + Dokploy + Data Stack)

Ультимативное руководство и готовый шаблон для настройки чистого арендованного VPS-сервера (Ubuntu 22.04 / 24.04 LTS, Debian 12) с нуля до боевого production.

Объединяет в себе полную безопасность хоста (хард-настройка SSH, Fail2Ban, Sysctl, UFW, лимиты), персональный PaaS **Dokploy** с Traefik (Auto-SSL, деплой из GitHub по пушу), изолированный **стек баз данных и S3** (PostgreSQL 16, Redis, SeaweedFS S3, WhoDB, Filestash) и **автобэкапы в S3 и Telegram**.

---

## 🧭 Что делать вручную, а что делает скрипт?

Когда вы только арендовали чистый сервер, на нём есть только базовый Linux и временный пароль `root`. Чтобы не запутаться, процесс чётко разделён на 4 логических этапа:

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│ ЭТАП 1: ВРУЧНУЮ НА ЛОКАЛЬНОМ ПК (2 минуты)                                   │
│ • Генерация SSH-ключа ed25519                                              │
│ • Настройка удобного алиаса в ~/.ssh/config                                 │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ЭТАП 2: ПЕРВЫЙ ВХОД И СОЗДАНИЕ АДМИНИСТРАТОРА (1 минута)                     │
│ • Вход по временному паролю root                                            │
│ • Клонирование репозитория Server                                           │
│ • Запуск ./scripts/init-user.sh (создаёт юзера, ставит ключ, отключает root) │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ЭТАП 3: АВТОМАТИЧЕСКАЯ НАСТРОЙКА СЕРВЕРА ЗА 1 КЛИК (3 минуты)                │
│ • Запуск sudo ./setup.sh:                                                   │
│   Swap 4GB + Limits + Sysctl + Fail2Ban + UFW + Docker + Dokploy + Базы БД  │
│   (или пошагово вручную по инструкции ниже)                                 │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ЭТАП 4: ПОДКЛЮЧЕНИЕ К GIT ПО SSH (1 минута)                                 │
│ • Запуск ./scripts/setup-git-ssh.sh (Deploy Key для GitHub / GitLab)        │
│ • Добавление ключа в профиль и клонирование приватных проектов              │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 📋 Пошаговый сценарий от аренды до первого деплоя

### Этап 1. Подготовка ключей (Выполняется на вашем компьютере)

Никаких паролей для SSH. Используем современные надёжные ключи `ed25519`.

**1. Генерация ключа на вашем компьютере:**
```bash
ssh-keygen -t ed25519 -f ~/.ssh/server_key -C "admin@vps"
```

**2. Настройка быстрого доступа (`~/.ssh/config`):**
Чтобы не вводить длинные IP-адреса, откройте файл:
```bash
nano ~/.ssh/config
```
Добавьте блок:
```text
Host my_vps
    HostName IP_ВАШЕГО_СЕРВЕРА
    User deploy
    IdentityFile ~/.ssh/server_key
```

**3. Скопируйте публичный ключ в буфер обмена:**
```bash
cat ~/.ssh/server_key.pub
```
*(Скопируйте строку, начинающуюся на `ssh-ed25519 AAAA...`)*

---

### Этап 2. Первый вход и защита SSH

Подключитесь к серверу по временному паролю `root`, выданному хостингом:
```bash
ssh root@IP_ВАШЕГО_СЕРВЕРА
```

Установите `git` и склонируйте шаблон в системную папку `/opt/server`:
```bash
apt update && apt install -y git
git clone https://github.com/cameronclass/Server.git /opt/server
cd /opt/server
```

Запустите скрипт создания администратора:
```bash
chmod +x setup.sh scripts/*.sh backup/*.sh
./scripts/init-user.sh deploy "ВАШ_СКОПИРОВАННЫЙ_ПУБЛИЧНЫЙ_КЛЮЧ"
```

**Что сделает скрипт:**
1. Создаст пользователя `deploy` с полными правами `sudo`.
2. Установит ваш SSH-ключ в `~/.ssh/authorized_keys` со строгими правами (700/600).
3. Отключит вход по паролям (`PasswordAuthentication no`) и вход под root (`PermitRootLogin no`).
4. Перезапустит службу SSH.

> ⚠️ **Критическая проверка:** НЕ ЗАКРЫВАЯ текущее окно консоли, откройте **новую вкладку терминала** на своём компьютере и проверьте вход:
> ```bash
> ssh my_vps
> ```
> Если вход по ключу произошел без запроса пароля — старое окно `root` можно закрыть. Все дальнейшие действия выполняются под новым пользователем `deploy`.

---

### Этап 3. Полная настройка сервера (Выбирайте вариант А или Б)

#### Вариант А: Запуск в 1 клик через `setup.sh` (Рекомендуется)
Под вашим пользователем выполните:
```bash
cd /opt/server
sudo ./setup.sh
```

Скрипт автоматически выполнит всю рутину за 3–4 минуты:
- Установит часовой пояс `Europe/Moscow`.
- Создаст **Swap 4GB** и оптимизирует `vm.swappiness=10`.
- Увеличит системные лимиты файлов (`limits.conf: nofile 65536`).
- Настроит защиту ядра (`sysctl`: syncookies, rp_filter).
- Установит утилиты, настроит **Fail2Ban** (бан за брутфорс SSH).
- Настроит файрвол **UFW** (открыты только порты 22, 80, 443, 3000; порты БД надёжно закрыты).
- Настроит Docker с ротацией логов (`daemon.json: max-size 10m`).
- Установит **Dokploy PaaS** и **Traefik**.
- Сгенерирует стойкие мастер-пароли в `.env` и поднимет весь стек данных (Postgres 16, Redis, SeaweedFS S3, WhoDB, Filestash, Backup).
- При наличии токенов в `.env` настроит Telegram-оповещения при входе по SSH.

---

#### Вариант Б: Ручная пошаговая установка (Для полного контроля)

Если вы хотите выполнить каждый шаг вручную:

**1. Часовой пояс и лимиты файлов:**
```bash
sudo timedatectl set-timezone Europe/Moscow

sudo bash -c 'cat >> /etc/security/limits.conf << EOF
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
EOF'
```

**2. Защита ядра (Sysctl) и Swap 4GB:**
```bash
sudo bash -c 'cat > /etc/sysctl.d/99-hardening.conf << EOF
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
vm.swappiness = 10
vm.vfs_cache_pressure = 50
EOF'
sudo sysctl --system

# Swap 4GB
sudo fallocate -l 4G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=4096
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

**3. Пакеты, Fail2Ban и UFW:**
```bash
sudo apt update && sudo apt install -y ufw fail2ban unattended-upgrades htop jq net-tools

# Конфигурация Fail2Ban
sudo bash -c 'cat > /etc/fail2ban/jail.local << EOF
[DEFAULT]
bantime = 3600
findtime = 600
maxretry = 5

[sshd]
enabled = true
port = ssh
logpath = /var/log/auth.log
EOF'
sudo systemctl enable --now fail2ban

# Настройка UFW
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 3000/tcp
sudo ufw enable
```

**4. Настройка ротации логов Docker и установка Dokploy:**
```bash
sudo mkdir -p /etc/docker
sudo bash -c 'cat > /etc/docker/daemon.json << EOF
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF'

# Установка Dokploy
curl -sSL https://dokploy.com/install.sh | sh
sudo usermod -aG docker $USER
```

**5. Запуск стека баз данных и S3:**
```bash
cd /opt/server
cp .env.example .env
nano .env  # задайте свои пароли

docker compose up -d --build
```

---

### Этап 4. Настройка Git по SSH (Deploy Keys)

Чтобы сервер мог клонировать закрытые репозитории без ввода паролей:

```bash
./scripts/setup-git-ssh.sh
```

**Что делает скрипт:**
1. Генерирует ключ `~/.ssh/id_ed25519` для сервера (если ещё нет).
2. Выводит публичный ключ зелёным цветом в консоль.
3. Вы добавляете его на GitHub:
   - Для всех репозиториев: [github.com/settings/keys](https://github.com/settings/keys)
   - Или в настройках конкретного репозитория: **Settings ➔ Deploy Keys ➔ Add deploy key** (поставьте галочку `Allow write access`, если нужен push).
4. Скрипт проверяет подключение командой `ssh -T git@github.com` и рапортует об успехе.

---

## 🖥️ Панели управления и порты

| Сервис | Адрес | Назначение |
| :--- | :--- | :--- |
| **Dokploy** | `http://<IP>:3000` | Деплой сайтов и API из GitHub, авто-SSL Traefik |
| **WhoDB** | `http://<IP>:8080` | Визуальная админка PostgreSQL и Redis |
| **Filestash** | `http://<IP>:8334` | Файловый веб-диск для S3 (картинки, файлы) |
| **SeaweedFS S3** | `http://<IP>:9000` | S3 API эндпоинт для приложений |
| **PostgreSQL** | `127.0.0.1:5432` | Доступен локально и внутри `dokploy-network` |
| **Redis** | `127.0.0.1:6379` | Доступен локально и внутри `dokploy-network` |

---

## 🌐 Подключение доменов и Auto-HTTPS

Направьте DNS A-записи вашего домена (например, `yourdomain.com` и `*.yourdomain.com`) на IP сервера.

В файле `/opt/server/.env` укажите домен:
```env
SERVER_DOMAIN=yourdomain.com
LETSENCRYPT_EMAIL=admin@yourdomain.com
```

После перезапуска `docker compose up -d` Traefik автоматически выпустит SSL-сертификаты и откроет сервисы:
- `https://db.yourdomain.com` ➔ панель **WhoDB**
- `https://files.yourdomain.com` ➔ веб-диск **Filestash**
- `https://s3.yourdomain.com` ➔ **S3 API**

---

## 🚀 Деплой проектов в Dokploy (Изоляция портов)

Все новые сайты и сервисы деплоятся через Dokploy и работают в изолированной сети `dokploy-network`. Публиковать их порты наружу через блок `ports` **НЕ НУЖНО**!

1. В Dokploy нажмите **Create Application** ➔ выберите репозиторий GitHub.
2. В разделе **Environment** укажите подключение к базе данных:
   ```env
   DATABASE_URL="postgresql://user:password@data-postgres:5432/my_project?schema=public"
   REDIS_HOST="data-redis"
   REDIS_PORT=6379
   S3_ENDPOINT="http://data-s3:9000"
   ```
3. В разделе **Domains** укажите домен (например, `api.yourdomain.com`).
4. Нажмите **Deploy**. Traefik сам подключит SSL, а контейнер свяжется с базой по внутренней сети.

---

## 🔐 Изоляция баз данных под проекты

Для каждого сайта создавайте отдельную изолированную базу в 1 клик:
```bash
./scripts/create-project-db.sh my_shop
```
Скрипт автоматически создаст базу `my_shop`, пользователя `my_shop_user` со стойким паролем и распечатает готовые строчки для вставки в `.env`.

---

## 💾 Автоматические бэкапы и восстановление

- **Расписание**: каждую ночь в 03:00 (переменная `BACKUP_CRON` в `.env`).
- **Куда сохраняется**: в локальную папку `./backups/` + в S3-бакет `backups` + отправка архива/отчёта в Telegram.
- **Защита Telegram**: при размере архива > 48 МБ бот отправляет информационный алерт со статусом и ссылкой на S3 вместо файла.

**Восстановление из бэкапа в 1 клик:**
```bash
./scripts/restore.sh
```
Скрипт покажет список всех дампов, размеры и восстановит базу после подтверждения `yes`.

---

## 🩺 Диагностика сервера

В любой момент вы можете проверить состояние сервера:
```bash
./scripts/doctor.sh
```
Скрипт проверит память, Swap, UFW, статус Fail2Ban, статус каждого Docker-контейнера и пинг к базам данных.

---

## ❓ FAQ и решение частых проблем

- **Ошибка:** `Permission denied (publickey)` при входе по SSH.  
  **Решение:** Проверьте права доступа на сервере (`chmod 700 ~/.ssh` и `chmod 600 ~/.ssh/authorized_keys`). Убедитесь, что в локальном `~/.ssh/config` указан верный путь к приватному ключу.

- **Ошибка:** Случайно заблокировали себя в UFW.  
  **Решение:** Зайдите в веб-консоль хостинга (VNC/KVM в панели Timeweb/Hetzner), залогиньтесь и выполните `sudo ufw allow 22/tcp`.

- **Ошибка:** `permission denied while trying to connect to the Docker daemon socket`.  
  **Решение:** Пользователь не успел обновить группы сессии. Выполните `newgrp docker` или переподключитесь по SSH.

---

## 📜 Лицензия
MIT — свободно используйте для всех своих серверов и проектов.
