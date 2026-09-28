# 📖 Полный путеводитель: От чистого VPS до боевого продакшена

> **Ситуация**: Вы только что арендовали чистый сервер (Ubuntu 22.04 / 24.04 LTS, Debian 12 на Timeweb, Hetzner, Selectel, DigitalOcean и др.).  
> Репозиторий **`cameronclass/Server` — приватный**, поэтому сервер не может скачать его без авторизации по SSH-ключу.  
> Ниже приведено исчерпывающее руководство: и в виде быстрых команд, и в виде **полной пошаговой ручной настройки**, с разбором всех возможных ошибок на каждом этапе.

---

## 🗺️ Хронологическая карта (Без логических разрывов)

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 0: НА ВАШЕМ ЛОКАЛЬНОМ ПК (2 минуты)                                     │
│ • Генерация SSH-ключа server_key для личного входа                          │
│ • Настройка алиаса my_vps в ~/.ssh/config                                   │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 1: ПЕРВЫЙ ВХОД НА СЕРВЕР И ЗАЩИТА SSH (2 минуты)                        │
│ • Вход под root ИЛИ под выданным пользователем (ubuntu / debian)            │
│ • Создание основного администратора admin (или настройка текущего)          │
│ • Установка ключа, отключение паролей и root-доступа                        │
│ • Проверка входа в новой вкладке                                            │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 2: АВТОРИЗАЦИЯ СЕРВЕРА В GITHUB (2 минуты)                              │
│ • Генерация персонального ключа сервера ~/.ssh/server (server.pub)          │
│ • Настройка ~/.ssh/config для хоста github.com                              │
│ • Добавление server.pub в GitHub (Deploy Keys или SSH Keys)                 │
│ • Проверка соединения: ssh -T git@github.com                                │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 3: КЛОНИРОВАНИЕ ПРИВАТНОГО РЕПОЗИТОРИЯ (30 секунд)                      │
│ • Клонирование по SSH: git clone git@github.com:cameronclass/Server.git     │
│ • Переход в папку /opt/server                                               │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ ШАГ 4: ЗАПУСК ПОЛНОЙ АВТОМАТИЗАЦИИ СЕРВЕРА (3-4 минуты)                     │
│ • sudo ./setup.sh (или ручное выполнение каждого шага)                      │
│   (Swap 4G, Sysctl, Limits, Fail2Ban, UFW, Docker, Dokploy, Стек БД, S3)    │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## ШАГ 0. Подготовка на вашем компьютере (2 минуты)

Все команды этого шага выполняются в терминале вашего локального компьютера (Mac / Linux / Windows WSL).

### 1. Генерация ключа для личного входа
```bash
ssh-keygen -t ed25519 -f ~/.ssh/server_key -C "admin@vps"
```
*(Нажмите Enter на все вопросы, чтобы сохранить без парольной фразы)*

### 2. Настройка быстрого алиаса в `~/.ssh/config`
Откройте конфигурационный файл SSH на локальном ПК:
```bash
nano ~/.ssh/config
```
Добавьте блок (замените `IP_СЕРВЕРА` на реальный IP из письма хостинга):
```text
Host my_vps
    HostName IP_СЕРВЕРА
    User admin
    IdentityFile ~/.ssh/server_key
```

### 3. Копирование публичного ключа
Выведите ключ на экран и скопируйте его целиком:
```bash
cat ~/.ssh/server_key.pub
```
*(Строка формата: `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI... admin@vps`)*

---

## ШАГ 1. Первый вход на сервер и защита SSH (2 минуты)

Хостинг-провайдеры при аренде VPS выдают один из двух вариантов доступа:
- **Вариант А**: Пользователь `root` и временный пароль (Timeweb, Hetzner, FirstVDS и др.).
- **Вариант Б**: Не-root пользователь (`ubuntu`, `debian`, `cloud-user`) с `sudo` (AWS, GCP, облачные образы Ubuntu).

---

### Если вам выдали пользователя `root` (Вариант А)

Подключитесь к серверу:
```bash
ssh root@IP_СЕРВЕРА
```

Выполните блок команд (заменив `ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ` на ключ, скопированный на Шаге 0):

```bash
# 1. Создание администратора admin с правами sudo без постоянного ввода пароля
useradd -m -s /bin/bash -G sudo admin
echo "admin ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-admin

# 2. Установка вашего SSH-ключа
mkdir -p /home/admin/.ssh
echo "ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ" > /home/admin/.ssh/authorized_keys
chmod 700 /home/admin/.ssh && chmod 600 /home/admin/.ssh/authorized_keys
chown -R admin:admin /home/admin/.ssh

# 3. Отключение входа по паролям и отключение прямого входа root
# Убедитесь, что настройки в sshd_config.d не переопределяют эти значения
sed -i -E 's/^[#]*\s*PermitRootLogin\s+.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*PasswordAuthentication\s+.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*KbdInteractiveAuthentication\s+.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config

# 4. Перезапуск службы SSH
sshd -t
test "$(sshd -T | awk '$1 == "passwordauthentication" {print $2; exit}')" = no
test "$(sshd -T | awk '$1 == "permitrootlogin" {print $2; exit}')" = no
systemctl restart ssh || systemctl restart sshd
```

---

### Если вам выдали пользователя `ubuntu` или `debian` (Вариант Б)

Подключитесь к серверу:
```bash
ssh ubuntu@IP_СЕРВЕРА   # или debian@IP_СЕРВЕРА
```

Перейдите в режим суперпользователя:
```bash
sudo -i
```
Далее вы можете либо настроить вход для существующего `ubuntu`:
```bash
echo "ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ" >> /home/ubuntu/.ssh/authorized_keys
chmod 700 /home/ubuntu/.ssh && chmod 600 /home/ubuntu/.ssh/authorized_keys
```
Либо создать отдельного чистого пользователя `admin`, выполнив команды из Варианта А выше. В файле `~/.ssh/config` на локальном ПК в поле `User` укажите выбранное имя пользователя (`admin` или `ubuntu`).

---

### 🔍 Проверка и что может пойти не так на Шаге 1:

> ⚠️ **КРИТИЧЕСКОЕ ПРАВИЛО:** НЕ ЗАКРЫВАЙТЕ текущую сессию терминала!  
> Откройте **НОВУЮ вкладку терминала на локальном ПК** и проверьте вход:
> ```bash
> ssh my_vps
> ```

#### Что может пойти не так:
1. **Ошибка `Permission denied (publickey)` при попытке входа в новой вкладке:**
   - *Причина 1*: Неверные права на папки. На сервере в старой открытой сессии выполните:
     `chmod 700 /home/admin/.ssh && chmod 600 /home/admin/.ssh/authorized_keys && chown -R admin:admin /home/admin/.ssh`.
   - *Причина 2*: Публичный ключ вставился с разрывом строки. Проверьте: `cat /home/admin/.ssh/authorized_keys`. Там должна быть ровно одна непрерывная строка.
2. **SSH продолжает запрашивать пароль:**
   - *Причина*: Провайдерский `cloud-init` переопределил конфиг в `/etc/ssh/sshd_config.d/50-cloud-init.conf`.
   - *Исправление*: Проверьте `sshd -T | grep '^passwordauthentication '`, найдите переопределяющий параметр через `grep -R 'PasswordAuthentication' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/`, измените нужный файл и выполните `sshd -t` перед `systemctl reload ssh`. Не закрывайте текущую сессию, пока вход в новой вкладке не заработает.

После успешного входа без пароля старую вкладку можно закрыть. Все дальнейшие шаги выполняются под пользователем `admin`.

---

## ШАГ 2. Авторизация сервера в GitHub (Deploy Key) (2 минуты)

Теперь вы находитесь на сервере под пользователем `admin`. Чтобы сервер мог скачать **приватный** репозиторий `cameronclass/Server`, создадим ключ сервера `server` (`server.pub`) и свяжем его с GitHub.

### 1. Генерация ключа сервера с понятным именем `server`
```bash
ssh-keygen -t ed25519 -C "vps-server-key" -f ~/.ssh/server -N ""
chmod 600 ~/.ssh/server
```

### 2. Привязка ключа в `~/.ssh/config` на сервере
> 💡 **Почему это важно:** Если ключ назван не стандартным именем `id_ed25519`, а `server`, клиент SSH не догадается использовать его для GitHub, пока мы явно не укажем это в конфиге:

```bash
cat >> ~/.ssh/config << 'EOF'

Host github.com
    HostName github.com
    User git
    IdentityFile ~/.ssh/server
    IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config
```

### 3. Вывод публичного ключа `server.pub`
```bash
cat ~/.ssh/server.pub
```
Скопируйте выведенную строку (начинается на `ssh-ed25519`).

### 4. Добавление ключа на GitHub
Откройте браузер на вашем компьютере:
- **Рекомендуется:** откройте репозиторий `cameronclass/Server` ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key**. Оставьте `Allow write access` выключенным: серверу нужен доступ на чтение.
- Для других приватных репозиториев создавайте отдельные ключи с минимальными правами.

### 5. Проверка связи с GitHub
На сервере выполните:
```bash
ssh -T -o StrictHostKeyChecking=accept-new git@github.com
```
Ответ должен быть:
```text
Hi cameronclass! You've successfully authenticated, but GitHub does not provide shell access.
```

---

### 🔍 Что может пойти не так на Шаге 2:

1. **Ошибка `git@github.com: Permission denied (publickey)`:**
   - *Причина 1*: Вы забыли добавить блок в `~/.ssh/config`, и SSH пытается авторизоваться стандартным отсутствующим `id_rsa`. Проверьте: `ssh -Tv -i ~/.ssh/server git@github.com`.
   - *Причина 2*: При копировании ключа `server.pub` потерялись начальные символы `ssh-ed25519` или добавились пробелы.
2. **Ошибка `fatal: Could not read from remote repository`:**
   - Если ключ добавлен в Deploy Keys репозитория `Server`, сервер сможет клонировать ТОЛЬКО этот репозиторий. Если вы захотите клонировать другой проект, ключ нужно либо добавить и в него, либо добавить ключ в свой личный профиль GitHub (Вариант А).

---

## ШАГ 3. Клонирование репозитория на сервер (30 секунд)

Теперь сервер авторизован в GitHub и скачивает репозиторий по SSH без единой ошибки:

```bash
# Устанавливаем git (если еще не установлен)
sudo apt update && sudo apt install -y git

# Создаем системную директорию и передаем права нашему пользователю
sudo mkdir -p /opt/server
sudo chown -R admin:admin /opt/server

# Клонируем приватный репозиторий по SSH
git clone git@github.com:cameronclass/Server.git /opt/server
cd /opt/server
```

---

## ШАГ 4. Настройка сервера

Для полной настройки используйте `setup.sh`. Ручные команды ниже описывают отдельные шаги, но не создают age-ключ и таймер резервного копирования.

---

### Запуск `setup.sh`

При первом интерактивном запуске скрипт запросит настоящий `SERVER_DOMAIN`. Для запуска без терминала заранее создайте `.env` с доменом и действительными секретами; значения `example.com` и `CHANGE_*` не допускаются.

```bash
cd /opt/server
chmod +x setup.sh scripts/*.sh backup/*.sh
sudo ./setup.sh
```

Время установки зависит от загрузки пакетов и образов. Скрипт выведет адреса сервисов без секретов.

---

### Справочные команды для ручной настройки

После этих команд всё равно запустите `setup.sh` для ключа шифрования, таймера и проверок.

#### 1. Часовой пояс и лимиты открытых файлов
```bash
sudo timedatectl set-timezone Europe/Moscow

sudo bash -c 'cat >> /etc/security/limits.conf << EOF
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
EOF'
```

#### 2. Защита ядра (Sysctl Hardening)
Защита от базовых атак переполнения очереди соединений (SYN-flood) и подмены адресов:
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
```

#### 3. Настройка файла подкачки (Swap 4GB)
Защищает сервер от падения ядра (Kernel Panic) при тяжелых сборках (`npm run build` / Docker):
```bash
sudo fallocate -l 4G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=4096
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

#### 4. Установка пакетов и Fail2Ban
```bash
# Ждем освобождения apt lock, если cloud-init обновляет систему
while sudo fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do sleep 2; done

sudo apt update && sudo apt install -y ufw fail2ban python3-systemd unattended-upgrades htop jq net-tools

# Настройка Fail2Ban (бан на 1 час при 5 неверных попытках входа)
sudo bash -c 'cat > /etc/fail2ban/jail.local << EOF
[DEFAULT]
bantime = 3600
findtime = 600
maxretry = 5

[sshd]
enabled = true
port = ssh
backend = systemd
EOF'
sudo systemctl enable --now fail2ban
```

#### 5. Сетевой файрвол (UFW)
Оставляем открытыми только необходимые порты:
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp comment 'SSH'
sudo ufw allow 80/tcp comment 'HTTP Traefik'
sudo ufw allow 443/tcp comment 'HTTPS Traefik'
sudo ufw allow 25/tcp comment 'SMTP'
sudo ufw allow 465/tcp comment 'SMTPS'
sudo ufw allow 587/tcp comment 'Submission'
sudo ufw allow 993/tcp comment 'IMAPS'
sudo ufw allow 4190/tcp comment 'ManageSieve'
sudo ufw enable
```
*PostgreSQL, Redis и административные панели привязаны к `127.0.0.1`. UFW не фильтрует опубликованные Docker-порты. Проверяйте каждую новую публикацию извне.*

#### 6. Ротация логов Docker и установка Dokploy PaaS
```bash
# Ограничение размера логов контейнеров, чтобы не забить диск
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

# Если на сервере был предустановлен apache2 или nginx, выключаем их
sudo systemctl stop apache2 2>/dev/null || true
sudo systemctl disable apache2 2>/dev/null || true
sudo systemctl stop nginx 2>/dev/null || true
sudo systemctl disable nginx 2>/dev/null || true

# Установка Dokploy (установит Docker Engine и Traefik)
curl -sSL https://dokploy.com/install.sh | sh
sudo usermod -aG docker $USER
```

#### 7. Запуск стека данных, почты и прокси

На этом шаге выполните `sudo ./setup.sh`. Он создаст `.env`, age-ключ и таймер бэкапа. Не копируйте `.env.example` вручную перед запуском: существующий `.env` скрипт сохраняет и не заменяет в нём шаблонные пароли.

---

### 🔍 Что может пойти не так на Шаге 4:

1. **Ошибка `Could not get lock /var/lib/dpkg/lock-frontend`:**
   - *Причина*: Сервер только что загрузился, и облачный установщик хостинга (`unattended-upgrades`) в фоновом режиме обновляет систему.
   - *Решение*: Подождите 1–2 минуты. Можно проверить процесс командой `ps aux | grep apt`. Наш скрипт `setup.sh` делает это ожидание автоматически.
2. **Ошибка Traefik: `bind: address already in use :80`:**
   - *Причина*: Хостинг предустановил веб-сервер Apache2 или Nginx прямо в образ операционной системы.
   - *Решение*: Выполните `sudo systemctl stop apache2 && sudo systemctl disable apache2` (или `nginx`).
3. **Ошибка `docker: permission denied while trying to connect`:**
   - *Решение*: Обновите сессию терминала: выполните `newgrp docker` или переподключитесь по SSH.

---

## ШАГ 5. Доступ к веб-панелям управления

WhoDB (`127.0.0.1:8080`) и RustFS Console (`127.0.0.1:9001`) не имеют публичных роутеров. Откройте SSH-туннель на своём компьютере:

```bash
ssh -L 8080:127.0.0.1:8080 -L 9001:127.0.0.1:9001 user@SERVER_IP
```

После этого откройте `http://127.0.0.1:8080` и `http://127.0.0.1:9001/rustfs/console/`. Публичные адреса `s3.DOMAIN`, `mail.DOMAIN` и `webmail.DOMAIN` обслуживает Traefik. В `.env` укажите `SERVER_DOMAIN`; ACME-контакт задаётся в Dokploy, не через `LETSENCRYPT_EMAIL` этого репозитория.

Dokploy может сам опубликовать `3000`. Проверьте `docker service inspect dokploy --format '{{json .Endpoint.Ports}}'` и доступ к `SERVER_IP:3000` с другого хоста. После настройки домена панели ограничьте этот порт средствами Dokploy, провайдера или VPN. Обычное правило UFW не закрывает Docker-публикацию.

---

## ШАГ 6.1. Настройка почтового сервера (Stalwart + Bulwark)

В шаблон встроен автономный стек корпоративной почты:
- **Stalwart `v0.16.24`**: единый современный почтовый сервер, поддерживающий SMTP (порт 25), SMTPS (465), Submission (587), IMAPS (993), ManageSieve (4190), JMAP, CalDAV/CardDAV и встроенную защиту от спама. Работает на собственном томе RocksDB (`stalwart_data`), не завися от PostgreSQL.
- **Bulwark Webmail `1.11.2`**: быстрый интерфейс веб-почты на Next.js, общающийся со Stalwart через защищенный JMAP.

### 1. Необходимые DNS-записи в панели регистратора:

| Тип | Поддомен (Хост) | Значение | Зачем нужно |
| :--- | :--- | :--- | :--- |
| **A** | `mail` | `IP_СЕРВЕРА` | Точка входа для SMTP/IMAP/JMAP |
| **A** | `webmail` | `IP_СЕРВЕРА` | Доступ к веб-почте Bulwark |
| **MX** | `@` | `mail.yourdomain.com.` (приоритет 10) | Доставка входящих писем |
| **TXT** | `@` | `"v=spf1 mx ~all"` | SPF: разрешение серверу слать почту |
| **TXT** | `default._domainkey` | `v=DKIM1; k=ed25519; p=...` | Публичный ключ DKIM (из панели Stalwart) |
| **TXT** | `_dmarc` | `"v=DMARC1; p=quarantine; rua=mailto:admin@yourdomain.com"` | Политика DMARC |

### 2. Важные требования для успешной отправки:
1. **PTR-запись (rDNS)**: В личном кабинете хостинга (Hetzner, Timeweb, Selectel) укажите обратную DNS-запись для IP вашего сервера: `mail.yourdomain.com`. Без PTR почта на Gmail и Mail.ru будет попадать в спам или отклоняться.
2. **Исходящий порт 25**: Облачные провайдеры блокируют исходящий TCP 25 порт для новых аккаунтов. Напишите в поддержку хостинга тикет: *"Прошу открыть исходящий TCP порт 25 для отправки транзакционных писем моего домена"*.
3. **Первичный запуск**:
   - Перейдите в браузере по адресу `https://mail.yourdomain.com`.
   - Завершите первичную инициализацию администратора Stalwart.
   - Сгенерируйте DKIM-ключи в панели Stalwart и добавьте их в DNS.
   - Откройте `https://webmail.yourdomain.com` и войдите в созданный почтовый ящик.

---

## ШАГ 6.2. Форвард-прокси GOST

Порты `1080` и `1081` привязаны к `127.0.0.1`; порт `1082` без пароля удалён. Для удалённого клиента используйте SSH-туннель или VPN. Прямое соединение передавало бы пароль прокси без TLS.

```bash
ssh -L 1080:127.0.0.1:1080 user@SERVER_IP
```

## ШАГ 7. Подключение проекта

```bash
cd /opt/server
./scripts/create-project-db.sh my_shop
```

Строка PostgreSQL находится в `credentials/my_shop.env` с правами `600`. Подключите контейнер приложения к внешней Docker-сети `data-app`; одного `dokploy-network` для БД недостаточно. Проверьте соединение из контейнера. Пароль `postgres` проекту не выдавайте.

Для Compose-приложения добавьте `data-app` как `external: true` в `networks` и подключите к ней нужный сервис. Если ему нужен RustFS, добавьте также `dokploy-network` как внешнюю сеть. Проверьте Dokploy Preview Compose; ручной `docker network connect` не переживёт новый деплой.

S3 endpoint для приложения в `dokploy-network`: `http://rustfs:9000`. Создайте бакет через `./scripts/s3-make-bucket.sh my-shop` и отдельного IAM-пользователя RustFS с правами только на него. Общий `data-redis` оставьте доверенным приложениям; для недоверенного проекта создайте отдельный Redis в Dokploy.

## ШАГ 8. Бэкап и восстановление

`data-backup.timer` запускает `scripts/run-backup.sh` ежедневно в 03:00. `KEEP_COUNT=7` ограничивает локальные наборы. Архивы шифруются age. При первом запуске `setup.sh` создаёт `backups/.age-identity` и записывает публичный `BACKUP_AGE_RECIPIENT` в `.env`. Сохраните приватный ключ вне VPS: без него копии нельзя расшифровать.

Отдельный PostgreSQL 18 находится в выключенном профиле `pg18`. Он использует новый том `data-postgres18-preview` и порт `127.0.0.1:5433`; обычный запуск стека его не включает. Для испытаний задайте `POSTGRES18_PASSWORD` в `.env` и запустите `docker compose --profile pg18 up -d postgres18`. Это создаст пустой кластер, не перенесёт базы PostgreSQL 16. Текущий бэкап его не защищает, поэтому рабочие данные туда пока не помещайте.

Для внешней копии задайте `BACKUP_REMOTE_HOST` или параметры S3-совместимого хранилища `BACKUP_EXTERNAL_S3_ENDPOINT`, `BACKUP_EXTERNAL_S3_BUCKET`, `BACKUP_EXTERNAL_S3_ACCESS_KEY`, `BACKUP_EXTERNAL_S3_SECRET_KEY`. Для R2/B2 используйте HTTPS endpoint и отдельный ключ только для бэкапов. Вводите секреты в `.env`, не в Git. Затем выполните `docker compose up -d --no-deps --force-recreate backup`. Пока оба назначения пусты, остаётся только локальная копия, а задача сообщает о неполной защите. Telegram получает статус, не архив. Проверьте журнал и испытайте восстановление в отдельном окружении:

```bash
sudo systemctl status data-backup.timer
sudo journalctl -u data-backup.service -n 100 --no-pager
sudo ./scripts/run-backup.sh
./scripts/restore.sh
```

---

## ШАГ 9. Проверка здоровья системы (Doctor)

В любой момент состояние сервера и всех контейнеров проверяется командой:
```bash
cd /opt/server
./scripts/doctor.sh
```
Скрипт выведет статус CPU/RAM/Swap, статус Fail2Ban, открытые порты UFW, список контейнеров и пинг ко всем базам.
