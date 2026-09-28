# 🛡️ Universal Production Server Template (Ubuntu LTS + Dokploy + Data Stack)

Ультимативное руководство и готовый шаблон для настройки чистого арендованного VPS-сервера (Ubuntu 22.04 / 24.04 LTS, Debian 12) с нуля до боевого production.

Объединяет в себе полную безопасность хоста (хард-настройка SSH, Fail2Ban, Sysctl, UFW, лимиты), персональный PaaS **Dokploy** с Traefik (Auto-SSL, деплой из GitHub по пушу), изолированный **стек баз данных и S3** (PostgreSQL 16, Redis, SeaweedFS S3, WhoDB, Filestash) и **автобэкапы в S3 и Telegram**.

> 📖 **Подробнейший пошаговый мануал со всеми деталями**: читайте в [GUIDE.md](file:///Users/cameronclass/Documents/GitHub/Server/GUIDE.md).

---

## 🧭 Почему важен именно такой порядок действий?

Поскольку этот репозиторий **приватный**, чистый сервер не может просто так скачать его без авторизации. Поэтому процесс разбит на логические шаги:

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 0: НА ЛОКАЛЬНОМ ПК (2 минуты)                                           │
│ • Генерация SSH-ключа ed25519 для входа на сервер                           │
│ • Настройка удобного алиаса my_vps в ~/.ssh/config                          │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 1: ПЕРВЫЙ ВХОД ПОД ROOT И ЗАЩИТА SSH (1 минута)                         │
│ • Вход по паролю хостинга: ssh root@IP                                       │
│ • Создание пользователя deploy и добавление локального ключа                │
│ • Полное отключение входа по паролям и отключение root                      │
│ • Проверка входа в новой вкладке: ssh my_vps                                 │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 2: АВТОРИЗАЦИЯ СЕРВЕРА В GITHUB (1 минута)                              │
│ • На сервере под deploy: ssh-keygen -t ed25519                              │
│ • Добавление публичного ключа сервера в GitHub (Deploy Keys / SSH Keys)     │
│ • Проверка связи: ssh -T git@github.com                                     │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 3: КЛОНИРОВАНИЕ ПРИВАТНОГО РЕПОЗИТОРИЯ (30 секунд)                      │
│ • git clone git@github.com:cameronclass/Server.git /opt/server              │
│ • cd /opt/server                                                            │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 4: ЗАПУСК ПОЛНОЙ АВТОМАТИЗАЦИИ ЗА 1 КЛИК (3 минуты)                     │
│ • sudo ./setup.sh:                                                          │
│   Swap 4GB + Limits + Sysctl + Fail2Ban + UFW + Docker + Dokploy + Базы БД  │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 📋 Пошаговый сценарий от аренды до первого деплоя

### Шаг 0. На вашем компьютере (2 минуты)

Выполняется в терминале вашего локального компьютера (Mac / Linux / WSL):

```bash
# 1. Генерация ключа для входа
ssh-keygen -t ed25519 -f ~/.ssh/server_key -C "admin@vps"

# 2. Добавляем алиас в ~/.ssh/config
nano ~/.ssh/config
```

Вставьте блок (замените `IP_СЕРВЕРА` на реальный IP из письма):
```text
Host my_vps
    HostName IP_СЕРВЕРА
    User deploy
    IdentityFile ~/.ssh/server_key
```

Выведите и скопируйте публичный ключ:
```bash
cat ~/.ssh/server_key.pub
```
*(Скопируйте строку вида: `ssh-ed25519 AAAA...`)*

---

### Шаг 1. Первый вход под root и защита SSH (1 минута)

Подключитесь к серверу по временному паролю `root`:
```bash
ssh root@IP_СЕРВЕРА
```

Вставьте в консоль сервера следующий блок команд (заменив `ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ` на скопированный ключ):

```bash
# 1. Создаем пользователя deploy с правами sudo без пароля
useradd -m -s /bin/bash -G sudo deploy
echo "deploy ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-deploy

# 2. Добавляем ваш SSH-ключ
mkdir -p /home/deploy/.ssh
echo "ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ" > /home/deploy/.ssh/authorized_keys
chmod 700 /home/deploy/.ssh && chmod 600 /home/deploy/.ssh/authorized_keys
chown -R deploy:deploy /home/deploy/.ssh

# 3. Отключаем вход по паролям и вход root
sed -i 's/PasswordAuthentication yes/PasswordAuthentication no/g' /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true
sed -i -E 's/^[#]*\s*PermitRootLogin\s+.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*PasswordAuthentication\s+.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*KbdInteractiveAuthentication\s+.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config

# 4. Перезапускаем SSH
systemctl restart ssh || systemctl restart sshd
```

> ⚠️ **Критическая проверка:** НЕ ЗАКРЫВАЯ текущее окно консоли, откройте **новую вкладку терминала на вашем компьютере** и проверьте:
> ```bash
> ssh my_vps
> ```
> Если вход по ключу произошел без пароля — сервер защищен, старое окно `root` закрываем. Все дальнейшие действия выполняются под `deploy`.

---

### Шаг 2. Авторизация сервера в GitHub (Deploy Key) (1 минута)

В терминале сервера под пользователем `deploy`:

```bash
# 1. Генерируем ключ самого сервера
ssh-keygen -t ed25519 -C "vps-deploy-key" -f ~/.ssh/id_ed25519 -N ""

# 2. Выводим публичный ключ
cat ~/.ssh/id_ed25519.pub
```

Скопируйте выведенную строчку и добавьте её на GitHub:
- **Для всех репозиториев (Рекомендуется)**: [github.com/settings/keys](https://github.com/settings/keys) ➔ **New SSH key**.
- **Либо только для репозитория Server**: Репозиторий ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key**.

Проверьте соединение с GitHub:
```bash
ssh -T -o StrictHostKeyChecking=accept-new git@github.com
```
Ответ должен быть: `Hi cameronclass! You've successfully authenticated...`

---

### Шаг 3. Клонирование репозитория (30 секунд)

Теперь сервер авторизован в GitHub и может спокойно клонировать приватный репозиторий по SSH:

```bash
sudo apt update && sudo apt install -y git

sudo mkdir -p /opt/server
sudo chown -R deploy:deploy /opt/server

git clone git@github.com:cameronclass/Server.git /opt/server
cd /opt/server
```

---

### Шаг 4. Полная автоматическая настройка сервера (3 минуты)

```bash
chmod +x setup.sh scripts/*.sh backup/*.sh
sudo ./setup.sh
```

**Что скрипт сделает автоматически:**
1. **Часовой пояс:** выставит `Europe/Moscow`.
2. **Лимиты дескрипторов:** пропишет `nofile 65536` в `/etc/security/limits.conf`.
3. **Защита ядра (Sysctl):** включит `tcp_syncookies = 1`, `rp_filter = 1`, `vm.swappiness = 10`.
4. **Swap 4GB:** создаст `/swapfile` на 4 ГБ (защита от падений памяти при сборках `npm run build`).
5. **Fail2Ban:** установит и запустит `jail.local` с баном брутфорсеров на 1 час при 5 ошибках.
6. **UFW Файрвол:** закроет все входящие порты, оставив только `22` (SSH), `80` (HTTP), `443` (HTTPS) и `3000` (Dokploy). Порты БД `5432` и `6379` останутся закрытыми снаружи.
7. **Docker Daemon:** настроит ротацию логов контейнеров (`max-size: 10m`, `max-file: 3`) в `/etc/docker/daemon.json`.
8. **Dokploy PaaS + Traefik:** запустит платформу деплоя с авто-выпуском SSL-сертификатов Let's Encrypt.
9. **Стек баз данных и S3:** сгенерирует надежные пароли в `.env` и запустит PostgreSQL 16, Redis, SeaweedFS S3, WhoDB, Filestash и автобэкапы.
10. **Финальный отчёт:** выведет в консоль готовые ссылки на панели и мастер-пароли.

---

## 🖥️ Панели управления и порты

| Сервис | Адрес | Назначение |
| :--- | :--- | :--- |
| **Dokploy** | `http://<IP>:3000` | Деплой сайтов и API из GitHub, авто-SSL Traefik |
| **WhoDB** | `http://<IP>:8080` | Визуальная админка PostgreSQL и Redis |
| **Filestash** | `http://<IP>:8334` | Файловый веб-диск для S3 (просмотр и загрузка картинок) |
| **SeaweedFS S3** | `http://<IP>:9000` | S3 API эндпоинт для приложений |
| **PostgreSQL** | `127.0.0.1:5432` | Доступен локально и внутри `dokploy-network` |
| **Redis** | `127.0.0.1:6379` | Доступен локально и внутри `dokploy-network` |

> 🔑 **Где хранятся пароли**: Все сгенерированные пароли сохранены в файле `/opt/server/.env`. Вы всегда можете посмотреть их командой `cat /opt/server/.env`.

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
cd /opt/server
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
cd /opt/server
./scripts/restore.sh
```

---

## 🩺 Диагностика сервера

В любой момент вы можете проверить состояние сервера:
```bash
cd /opt/server
./scripts/doctor.sh
```

---

## ❓ FAQ и решение проблем

- **Ошибка при клонировании: `Permission denied (publickey)`**  
  *Причина*: Ключ сервера `~/.ssh/id_ed25519.pub` не добавлен в GitHub Deploy Keys или не проверена связь через `ssh -T git@github.com`.
- **Ошибка при первом входе по SSH: `Permission denied (publickey)`**  
  *Причина*: Ошибка в правах доступа (`chmod 700 /home/deploy/.ssh` и `chmod 600 /home/deploy/.ssh/authorized_keys`).
- **Случайно заблокировали себя в UFW**  
  *Решение*: Зайдите в веб-консоль хостинга (VNC/KVM в личном кабинете провайдера) и выполните `sudo ufw allow 22/tcp`.

---

## 📜 Лицензия
MIT — свободно используйте для всех своих серверов и проектов.
