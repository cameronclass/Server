# 🛡️ Universal Production Server Template (Ubuntu LTS + Dokploy + Data Stack + Mail Server + Proxy)

Ультимативное руководство и готовый шаблон для настройки чистого арендованного VPS-сервера (Ubuntu 22.04 / 24.04 LTS, Debian 12) с нуля до боевого production.

Объединяет в себе полную безопасность хоста (хард-настройка SSH, Fail2Ban, Sysctl, UFW, лимиты), персональный PaaS **Dokploy** с Traefik (Auto-SSL, деплой из GitHub по пушу), изолированный **стек баз данных и S3** (PostgreSQL 16, Redis, [RustFS S3](https://github.com/rustfs/rustfs) со встроенной Web Console, WhoDB), автономный **почтовый сервер** ([Stalwart](https://github.com/stalwartlabs/mail-server) + [Bulwark Webmail](https://github.com/bulwarkmail/bulwark)), ультралегкий **форвард-прокси** ([GOST v3](https://github.com/go-gost/gost) SOCKS5/HTTP) и **автобэкапы в S3 и Telegram**.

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
│ ШАГ 1: ПЕРВЫЙ ВХОД И ЗАЩИТА SSH (1-2 минуты)                                │
│ • Вход под root (Вариант А) ИЛИ под ubuntu / debian (Вариант Б)             │
│ • Создание администратора admin и добавление локального ключа               │
│ • Полное отключение входа по паролям и отключение прямого входа root        │
│ • Проверка входа в новой вкладке: ssh my_vps                                │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 2: АВТОРИЗАЦИЯ СЕРВЕРА В GITHUB (1-2 минуты)                            │
│ • На сервере под admin: генерация ключа ~/.ssh/server (server.pub)          │
│ • Привязка ключа в ~/.ssh/config для Host github.com                        │
│ • Добавление server.pub в GitHub (Deploy Keys / SSH Keys)                   │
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
│ • sudo ./setup.sh (или ручное пошаговое выполнение по GUIDE.md):            │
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
    User admin
    IdentityFile ~/.ssh/server_key
```

Выведите и скопируйте публичный ключ:
```bash
cat ~/.ssh/server_key.pub
```
*(Скопируйте строку вида: `ssh-ed25519 AAAA... admin@vps`)*

---

### Шаг 1. Первый вход и защита SSH (2 минуты)

Хостинг-провайдеры при аренде VPS выдают один из двух вариантов доступа:
- **Вариант А**: Пользователь `root` и пароль (Timeweb, Hetzner, FirstVDS и др.).
- **Вариант Б**: Не-root пользователь (`ubuntu`, `debian`) с `sudo` (AWS, GCP, облачные образы Ubuntu).

#### Если выдан `root` (Вариант А):
Подключитесь: `ssh root@IP_СЕРВЕРА` и вставьте блок (заменив `ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ`):
```bash
# 1. Создаем пользователя admin с правами sudo без пароля
useradd -m -s /bin/bash -G sudo admin
echo "admin ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-admin

# 2. Добавляем ваш SSH-ключ
mkdir -p /home/admin/.ssh
echo "ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ" > /home/admin/.ssh/authorized_keys
chmod 700 /home/admin/.ssh && chmod 600 /home/admin/.ssh/authorized_keys
chown -R admin:admin /home/admin/.ssh

# 3. Отключаем вход по паролям и вход root
sed -i 's/PasswordAuthentication yes/PasswordAuthentication no/g' /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true
sed -i -E 's/^[#]*\s*PermitRootLogin\s+.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*PasswordAuthentication\s+.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*KbdInteractiveAuthentication\s+.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config

# 4. Перезапускаем SSH
systemctl restart ssh || systemctl restart sshd
```

#### Если выдан `ubuntu` или `debian` (Вариант Б):
Подключитесь `ssh ubuntu@IP_СЕРВЕРА`, введите `sudo -i` и выполните команды из Варианта А выше. (Либо просто добавьте ключ в `~/.ssh/authorized_keys` существующего пользователя `ubuntu` и укажите `User ubuntu` в локальном `~/.ssh/config`).

> ⚠️ **Критическая проверка:** НЕ ЗАКРЫВАЯ текущее окно консоли, откройте **новую вкладку терминала на вашем компьютере** и проверьте:
> ```bash
> ssh my_vps
> ```
> Если вход произошел по ключу без пароля — сервер защищен, старое окно закрываем. Все дальнейшие действия выполняются под `admin`.

---

### Шаг 2. Авторизация сервера в GitHub (Deploy Key) (1-2 минуты)

В терминале сервера под пользователем `admin`:

```bash
# 1. Генерируем ключ самого сервера с понятным именем server
ssh-keygen -t ed25519 -C "vps-server-key" -f ~/.ssh/server -N ""
chmod 600 ~/.ssh/server

# 2. Настраиваем ~/.ssh/config для автоматического использования ключа server
cat >> ~/.ssh/config << 'EOF'

Host github.com
    HostName github.com
    User git
    IdentityFile ~/.ssh/server
    IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config

# 3. Выводим публичный ключ
cat ~/.ssh/server.pub
```

Скопируйте выведенную строчку и добавьте её на GitHub:
- **Для всех ваших репозиториев (Рекомендуется)**: [github.com/settings/keys](https://github.com/settings/keys) ➔ **New SSH key**.
- **Либо только для репозитория Server**: Репозиторий ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key** ➔ галочка `Allow write access`.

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
sudo chown -R admin:admin /opt/server

git clone git@github.com:cameronclass/Server.git /opt/server
cd /opt/server
```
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
6. **UFW Файрвол:** закроет все входящие порты, оставив только `22` (SSH), `80` (HTTP), `443` (HTTPS), `3000` (Dokploy), почтовые порты (`25`, `465`, `587`, `993`, `4190`) и прокси-порты с авторизацией (`1080`, `1081`). Порты БД `5432` и `6379` надёжно закрыты снаружи.
7. **Docker Daemon:** настроит ротацию логов контейнеров (`max-size: 10m`, `max-file: 3`) в `/etc/docker/daemon.json`.
8. **Dokploy PaaS + Traefik:** запустит платформу деплоя с авто-выпуском SSL-сертификатов Let's Encrypt.
9. **Стек баз данных, S3, Почты и Прокси:** сгенерирует надежные пароли в `.env` и запустит PostgreSQL 16, Redis, RustFS S3 со встроенной веб-консолью, WhoDB, почтовый сервер Stalwart, веб-почту Bulwark, форвард-прокси GOST v3 и автобэкапы.
10. **Финальный отчёт:** выведет в консоль готовые ссылки на панели и мастер-пароли.

---

## 🖥️ Панели управления и порты

| Сервис | Адрес | Назначение |
| :--- | :--- | :--- |
| **Dokploy** | `http://<IP>:3000` | Деплой сайтов и API из GitHub, авто-SSL Traefik |
| **WhoDB** | `http://<IP>:8080` *(SSH туннель)* или `https://whodb.DOMAIN` | Визуальная админка PostgreSQL и Redis (без ввода паролей) |
| **RustFS Web Console** | `http://<IP>:9001/rustfs/console/` или `https://storage.DOMAIN` | Встроенная веб-консоль управления S3 бакетами и файлами |
| **RustFS S3 API** | `http://<IP>:9000` или `https://s3.DOMAIN` | Эндпоинт S3 API для приложений (MinIO / AWS SDK) |
| **Stalwart Web & Admin** | `https://mail.DOMAIN` | Веб-админка Stalwart, JMAP, автоконфигурация |
| **Bulwark Webmail** | `https://webmail.DOMAIN` | Пользовательский веб-интерфейс почты (клиент JMAP) |
| **GOST Proxy (Auto)** | `<IP>:1080` | SOCKS5 / HTTP прокси с логином и паролем (выход в сеть от IP сервера) |
| **GOST Proxy (HTTP)** | `<IP>:1081` | Выделенный HTTP CONNECT прокси с авторизацией |
| **GOST Proxy (Internal)** | `data-proxy:1082` | Внутренний прокси без пароля для контейнеров в сети `dokploy-network` |
| **PostgreSQL 16** | `127.0.0.1:5432` | Доступен локально и внутри сети `dokploy-network` |
| **Redis 8** | `127.0.0.1:6379` | Защищен паролем, доступен внутри `dokploy-network` |
| **Mail Ports** | `25, 465, 587, 993, 4190` | SMTP, SMTPS, Submission, IMAPS, ManageSieve |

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
- `https://whodb.yourdomain.com` ➔ панель **WhoDB**
- `https://storage.yourdomain.com` ➔ **RustFS Web Console** (управление бакетами и файлами)
- `https://s3.yourdomain.com` ➔ **RustFS S3 API**
- `https://mail.yourdomain.com` ➔ **Stalwart Web / Admin / JMAP**
- `https://webmail.yourdomain.com` ➔ **Bulwark Webmail**

---

## 📬 Почтовый сервер (Stalwart + Bulwark)

Шаблон включает автономный почтовый стек корпоративного уровня:
- **Stalwart `v0.16.24`**: единый бинарник почтового сервера (SMTP, IMAPS, JMAP, CalDAV/CardDAV, DKIM/SPF/DMARC, спам-фильтрация). Работает на собственном независимом томе RocksDB (`stalwart_data`), не нагружая основную базу PostgreSQL.
- **Bulwark Webmail `1.11.2`**: современный веб-клиент на Next.js, работающий со Stalwart по протоколу JMAP.

### 1. Необходимые DNS-записи для вашего домена:

| Тип | Имя / Хост | Значение | Назначение |
| :--- | :--- | :--- | :--- |
| **A** | `mail` | `IP_СЕРВЕРА` | Хост почтового сервера |
| **A** | `webmail` | `IP_СЕРВЕРА` | Адрес веб-интерфейса почты |
| **MX** | `@` *(корневой)* | `mail.yourdomain.com` *(приоритет 10)* | Маршрутизация входящей почты |
| **TXT** | `@` | `"v=spf1 mx ~all"` | SPF: авторизация отправки с сервера |
| **TXT** | `default._domainkey` | *(публичный DKIM ключ из Stalwart)* | Подпись писем DKIM |
| **TXT** | `_dmarc` | `"v=DMARC1; p=quarantine; rua=mailto:admin@yourdomain.com"` | Политика DMARC |

### 2. Важные требования для надежной доставки:
1. **PTR-запись (Reverse DNS)**: В панели управления хостинга (Timeweb, Hetzner, Selectel и др.) задайте для IP вашего сервера Reverse DNS: `mail.yourdomain.com`. Без PTR почтовые сервисы (Gmail, Яндекс) отклоняют входящие письма.
2. **Разблокировка 25 порта**: Большинство облачных провайдеров блокируют исходящий TCP-порт 25 по умолчанию для защиты от спама. Чтобы ваш сервер мог отправлять письма на внешние почтовики, напишите в тикет поддержки хостинга просьбу открыть исходящий 25 порт.
3. **Первичный мастер настройки**: Перейдите по адресу `https://mail.yourdomain.com`, задайте пароль администратора и подтвердите домен. После этого входите в веб-интерфейс `https://webmail.yourdomain.com`.

---

## 🛡️ Универсальный форвард-прокси (GOST v3)

В стек встроен легковесный прокси-сервер [GOST v3](https://github.com/go-gost/gost) (`gogost/gost:3.3.0`, потребление всего ~10–12 МБ RAM). Он позволяет вашим приложениям, ботам, скриптам парсинга или личным устройствам выходить в интернет через чистый статический IP-адрес вашего VPS.

### Порты и схема работы

| Порт / Адрес | Протокол | Авторизация | Где используется |
| :--- | :--- | :--- | :--- |
| **`1080`** (внешний) | `auto` (SOCKS5 + HTTP) | `PROXY_USER` / `PROXY_PASSWORD` | Telegram, браузеры, мобильные устройства, внешние скрипты |
| **`1081`** (внешний) | `http` (HTTP CONNECT) | `PROXY_USER` / `PROXY_PASSWORD` | Строгие HTTP-клиенты, консольный `curl`, сторонние сервисы |
| **`1082`** (внутренний) | `auto` (SOCKS5 + HTTP) | Без пароля | Только внутри Docker-сети `dokploy-network` (`http://data-proxy:1082`) |

> 🔒 **Безопасность**: Внешние порты `1080` и `1081` строго защищены связкой логина и случайного пароля из `.env`. Внутренний порт `1082` наружу не публикуется и доступен только доверенным контейнерам ваших проектов.

### Примеры подключения

#### 1. Проверка через curl (с вашего ПК):
```bash
# Через SOCKS5 (порт 1080)
curl -s --socks5-hostname "user:password@IP_СЕРВЕРА:1080" https://api.ipify.org

# Через HTTP CONNECT (порт 1081)
curl -s -x "http://user:password@IP_СЕРВЕРА:1081" https://api.ipify.org
```
*(Команда вернет внешний IP-адрес вашего сервера)*

#### 2. Внутри ваших сайтов и ботов в Dokploy:
Контейнеры в сети `dokploy-network` могут ходить через прокси без указания логина и пароля:
```env
HTTP_PROXY="http://data-proxy:1082"
HTTPS_PROXY="http://data-proxy:1082"
ALL_PROXY="socks5://data-proxy:1082"
```

#### 3. В Telegram (Desktop или смартфон):
- Откройте: **Настройки ➔ Продвинутые настройки ➔ Тип соединения (Прокси)**.
- Выберите **SOCKS5**.
- Хост: `IP_СЕРВЕРА`, Порт: `1080`.
- Введите `PROXY_USER` и `PROXY_PASSWORD` из вашего `.env`.

#### 4. В браузере (расширения ZeroOmega / FoxyProxy):
- Создайте профиль **SOCKS5** или **HTTP** с адресом `IP_СЕРВЕРА:1080` и реквизитами из `.env`.

---

## 🚀 Деплой проектов в Dokploy (Изоляция портов)

Все новые сайты и сервисы деплоятся через Dokploy и работают в изолированной сети `dokploy-network`. Публиковать их порты наружу через блок `ports` **НЕ НУЖНО**!

1. В Dokploy нажмите **Create Application** ➔ выберите репозиторий GitHub.
2. В разделе **Environment** укажите подключение к базе данных:
   ```env
   DATABASE_URL="postgresql://user:password@data-postgres:5432/my_project?schema=public"
   REDIS_HOST="data-redis"
   REDIS_PORT=6379
   REDIS_PASSWORD="ВАШ_REDIS_PASSWORD"
   S3_ENDPOINT="http://s3:9000"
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

Сервис `data-backup` изолирован в сетях `data-internal` и `backup-egress` (не пересекается с Dokploy) и выполняет надежный 5-фазный пайплайн резервного копирования:
- **Расписание**: каждую ночь в 03:00 (переменная `BACKUP_CRON` в `.env`).
- **1. Дампы PostgreSQL**: Полный кластер (`pg_all_databases_*.sql.gz`) + раздельные дампы баз данных с проверкой целостности gzip, проверкой маркера окончания дампа и расчетом `.sha256`.
- **2. Файлы S3 (RustFS)**: Автоматическая архивация пользовательских бакетов S3 в `s3_bucket_<name>_*.tar.gz` с верификацией целостности tar.
- **3. Почтовый стек (Stalwart + Bulwark)**: Архивация конфигурации `/etc/stalwart`, базы RocksDB с письмами `/var/lib/stalwart` и пользовательских настроек Bulwark в tar.gz с расчетом `.sha256`.
- **4. RustFS S3**: Выгрузка всех дампов и архивов в бакет `s3://backups/` с проверкой размера в S3.
- **5. Offsite Backup (SSH/SCP)**: Резервная копия на удаленный сервер (при указании `BACKUP_REMOTE_HOST`) с удаленной проверкой sha256 на стороне получателя.
- **6. Telegram**: Детальный отчет о статусе каждой стадии или файл дампа (если размер <= 48 МБ).
- **7. Ротация**: Удаление локальных и удаленных копий старше `KEEP_DAYS` (7 дней).

**Восстановление из бэкапа в 1 клик (БД, файлы S3 или почта):**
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
  *Причина*: Ключ сервера `~/.ssh/server.pub` не добавлен в GitHub Deploy Keys или не настроен `~/.ssh/config` (проверьте связь через `ssh -T git@github.com`).
- **Ошибка при первом входе по SSH: `Permission denied (publickey)`**  
  *Причина*: Ошибка в правах доступа (`chmod 700 /home/admin/.ssh` и `chmod 600 /home/admin/.ssh/authorized_keys`).
- **Случайно заблокировали себя в UFW**  
  *Решение*: Зайдите в веб-консоль хостинга (VNC/KVM в личном кабинете провайдера) и выполните `sudo ufw allow 22/tcp`.

---

## 📜 Лицензия
MIT — свободно используйте для всех своих серверов и проектов.
