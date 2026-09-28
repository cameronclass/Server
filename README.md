# Шаблон VPS с Dokploy и общими сервисами данных

Шаблон для Ubuntu 22.04 / 24.04 LTS и Debian 12. Перед использованием для важных проектов проверьте внешнюю копию, восстановление и доступность портов с другого узла.

Настраивает SSH, Fail2Ban, UFW, Dokploy с Traefik, PostgreSQL 16, Redis, [RustFS S3](https://github.com/rustfs/rustfs), WhoDB, [Stalwart](https://github.com/stalwartlabs/mail-server), [Bulwark](https://github.com/bulwarkmail/bulwark), [GOST](https://github.com/go-gost/gost) и зашифрованные локальные бэкапы. Все сервисы находятся на одном VPS, поэтому внешнюю копию нужно настроить отдельно.

> 📖 **Подробнейший пошаговый мануал со всеми деталями**: читайте в [GUIDE.md](GUIDE.md).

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
│ ШАГ 4: НАСТРОЙКА СЕРВИСОВ ЧЕРЕЗ setup.sh                                     │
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

# 4. Проверяем конфигурацию и перезапускаем SSH
sshd -t
test "$(sshd -T | awk '$1 == "passwordauthentication" {print $2; exit}')" = no
test "$(sshd -T | awk '$1 == "permitrootlogin" {print $2; exit}')" = no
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
- **Рекомендуется**: Репозиторий `Server` ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key**. Оставьте `Allow write access` выключенным: серверу нужен только `git clone`/`git pull`.
- Если серверу действительно нужен доступ к нескольким приватным репозиториям, настройте отдельные ключи с минимальными правами для каждого.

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

---

### Шаг 4. Настройка сервера

При первом запуске скрипт попросит настоящий `SERVER_DOMAIN` и сохранит его в `.env`. Для запуска без терминала укажите домен и действительные секреты в `.env` заранее; шаблонное `example.com` блокирует запуск стека.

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
6. **UFW Файрвол:** разрешит текущий SSH-порт, `80`, `443` и почтовые порты `25`, `465`, `587`, `993`, `4190`. PostgreSQL, Redis и GOST привязаны к `127.0.0.1`; UFW не фильтрует опубликованные Docker-порты.
7. **Docker Daemon:** настроит ротацию логов контейнеров (`max-size: 10m`, `max-file: 3`) в `/etc/docker/daemon.json`.
8. **Dokploy PaaS + Traefik:** запустит платформу деплоя с авто-выпуском SSL-сертификатов Let's Encrypt.
9. **Стек баз данных, S3, Почты и Прокси:** сгенерирует надежные пароли в `.env` и запустит PostgreSQL 16, Redis, RustFS S3 со встроенной веб-консолью, WhoDB, почтовый сервер Stalwart, веб-почту Bulwark, форвард-прокси GOST v3 и автобэкапы.
10. **Финальный отчёт:** выведет адреса сервисов без мастер-паролей. Секреты остаются в `.env` с правами `600`.

---

## 🖥️ Панели управления и порты

| Сервис | Адрес | Доступ |
| :--- | :--- | :--- |
| Dokploy | Домен, настроенный в Dokploy | Порт `3000` может быть опубликован самим Dokploy. Проверьте `docker service inspect dokploy --format '{{json .Endpoint.Ports}}'` и доступ с внешнего хоста; ограничьте после настройки панели |
| WhoDB | `127.0.0.1:8080` | Только через SSH-туннель; публичного роутера нет |
| RustFS Web Console | `127.0.0.1:9001/rustfs/console/` | Только через SSH-туннель |
| RustFS S3 API | `http://rustfs:9000` из `dokploy-network` или `https://s3.DOMAIN` | Приложению нужен отдельный IAM-ключ на свой бакет |
| PostgreSQL 16 | `data-postgres:5432` | Сеть `data-app` или `127.0.0.1:5432` на хосте |
| PostgreSQL 18 (испытания) | `127.0.0.1:5433` | Отдельный выключенный профиль `pg18`, без данных и бэкапа |
| Redis | `data-redis:6379` | Сеть `data-app`; общий экземпляр только для доверенных проектов |
| GOST | `127.0.0.1:1080`, `:1081` | SSH-туннель или VPN |
| Stalwart и Bulwark | `https://mail.DOMAIN`, `https://webmail.DOMAIN` | Почтовые интерфейсы и порты `25`, `465`, `587`, `993`, `4190` |

Для доступа к WhoDB и консоли RustFS запустите на своём компьютере `ssh -L 8080:127.0.0.1:8080 -L 9001:127.0.0.1:9001 user@SERVER_IP`. Мастер-секреты находятся в `/opt/server/.env`; не передавайте их приложениям и не печатайте в журнал терминала. UFW не закрывает порты, опубликованные Docker: новые `ports:` проверяйте извне.

PostgreSQL 18 подготовлен отдельно от рабочей версии 16. Обычный `docker compose up -d` его не запускает. Для испытания на пустом кластере задайте сильный `POSTGRES18_PASSWORD` в `.env`, затем явно выполните `docker compose --profile pg18 up -d postgres18`. Новый том `data-postgres18-preview` монтируется в `/var/lib/postgresql`, порт `5433` доступен только с хоста. Приложения к этому контейнеру не подключены, текущий бэкап его не охватывает. Не переносите в него рабочие данные до отдельного плана миграции и восстановления.

## 🌐 Подключение доменов и Auto-HTTPS

Направьте DNS A-записи на IP сервера и укажите `SERVER_DOMAIN=yourdomain.com` в `/opt/server/.env`. Traefik и ACME настраивает Dokploy; переменная `LETSENCRYPT_EMAIL` этим репозиторием не читается. Публичные роутеры стека: `s3.DOMAIN`, `mail.DOMAIN` и `webmail.DOMAIN`. WhoDB и RustFS Console открываются только через SSH-туннель. После первичной настройки Dokploy проверьте публикацию порта `3000` с внешнего узла и ограничьте доступ в Dokploy, у провайдера или через VPN.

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

## 🛡️ Форвард-прокси GOST

GOST слушает `127.0.0.1:1080` (SOCKS5/HTTP) и `127.0.0.1:1081` (HTTP CONNECT). Общий порт `1082` без пароля удалён. Передача пароля прокси не защищена TLS, поэтому для удалённого клиента откройте SSH-туннель или VPN:

```bash
ssh -L 1080:127.0.0.1:1080 user@SERVER_IP
```

Для приложений в Dokploy общий анонимный прокси недоступен. Если проекту нужен выход через GOST, настройте для него отдельный защищённый канал; этот шаблон не создаёт отдельных пользователей прокси для проектов.

---

## 🚀 Деплой проектов в Dokploy

Приложения Dokploy по умолчанию не входят в `data-app`. Если проекту нужен PostgreSQL, подключите его контейнер к этой внешней Docker-сети и проверьте соединение из контейнера. `dokploy-network` используется для Traefik и RustFS, но сам по себе не даёт доступа к БД.

Для Compose-приложения задайте сети в его файле. Если S3 не нужен, уберите `dokploy-network` из примера:

```yaml
services:
  app:
    image: your-app:tag
    networks:
      - default
      - data-app
      - dokploy-network
networks:
  data-app:
    external: true
  dokploy-network:
    external: true
```

Проверьте итог через Dokploy Preview Compose и `docker network inspect data-app`. Ручной `docker network connect` не сохраняется при повторном деплое.

Создайте базу и роль отдельным скриптом:

```bash
cd /opt/server
./scripts/create-project-db.sh my_shop
```

Скрипт сохраняет строку `DATABASE_URL` в `credentials/my_shop.env` с правами `600`. Папка исключена из Git. Не передавайте приложению пароль `postgres` из `.env`. Созданная база запрещает `CONNECT` через `PUBLIC`; уже существующие базы надо проверить отдельно.

S3 доступен как `http://rustfs:9000` в `dokploy-network`. `./scripts/s3-make-bucket.sh my-shop` создаёт бакет, но не IAM-права. Выдайте проекту отдельного пользователя RustFS с политикой только на свой бакет. Root-ключи из `.env` приложению не нужны. Общий `data-redis` использует один пароль с широкими правами; недоверенному проекту создайте собственный Redis в Dokploy.

## 💾 Автоматические бэкапы и восстановление

Хостовый `data-backup.timer` запускает `scripts/run-backup.sh` ежедневно в 03:00. Локальные архивы в `backups/` зашифрованы через age; `KEEP_COUNT=7` ограничивает число полных наборов. `setup.sh` создаёт приватный ключ `backups/.age-identity` и пишет публичный `BACKUP_AGE_RECIPIENT` в `.env`. Сохраните приватный ключ вне VPS: без него архивы нельзя восстановить.

Внешнюю копию можно отправлять на другой сервер через `BACKUP_REMOTE_HOST` или в S3-совместимое хранилище (например, R2/B2) через `BACKUP_EXTERNAL_S3_ENDPOINT`, `BACKUP_EXTERNAL_S3_BUCKET` и отдельные ключи. Endpoint должен быть HTTPS. Секреты вводите непосредственно в `.env`, не добавляйте их в Git. После изменения `.env` выполните `docker compose up -d --no-deps --force-recreate backup`, чтобы контейнер получил новые переменные. Пока оба назначения пусты, задача сохраняет локальные архивы, но сообщает о неполной защите. RustFS на этом же VPS не заменяет внешний узел. Telegram получает только статус, дампы туда не отправляются. Состояние запуска смотрите через `systemctl status data-backup.service` и `journalctl -u data-backup.service -n 100 --no-pager`.

```bash
cd /opt/server
sudo ./scripts/run-backup.sh
./scripts/restore.sh
```

Перед использованием для важных данных проверьте восстановление на отдельном окружении. Ночные дампы не обеспечивают восстановление на произвольный момент времени; если потеря данных между копиями неприемлема, потребуется PITR с внешним хранением WAL.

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
