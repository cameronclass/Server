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
sed -i 's/PasswordAuthentication yes/PasswordAuthentication no/g' /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true
sed -i -E 's/^[#]*\s*PermitRootLogin\s+.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*PasswordAuthentication\s+.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*KbdInteractiveAuthentication\s+.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config

# 4. Перезапуск службы SSH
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
   - *Исправление*: Выполните `rm -f /etc/ssh/sshd_config.d/*.conf && systemctl restart ssh`.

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
- **Вариант А (Доступ ко всем вашим репозиториям — Рекомендуется):**  
  [github.com/settings/keys](https://github.com/settings/keys) ➔ **New SSH key** ➔ Title: `My VPS Server` ➔ вставьте ключ ➔ **Add SSH key**.
- **Вариант Б (Только для репозитория Server):**  
  Перейдите в репозиторий `cameronclass/Server` ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key** ➔ вставьте ключ ➔ отметьте галочку `Allow write access` ➔ **Add key**.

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

## ШАГ 4. Настройка сервера: Автоматическая или Ручная

Вы можете выбрать: запустить всё за 1 клик скриптом `setup.sh` или выполнить каждый шаг вручную.

---

### Вариант 1: Запуск автоматизации в 1 клик (`setup.sh`)

```bash
cd /opt/server
chmod +x setup.sh scripts/*.sh backup/*.sh
sudo ./setup.sh
```

Скрипт выполнит все 8 этапов настройки системы за 3–4 минуты и выведет финальную таблицу доступов.

---

### Вариант 2: Полная ручная пошаговая настройка

Если вы хотите выполнить всё своими руками:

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

sudo apt update && sudo apt install -y ufw fail2ban unattended-upgrades htop jq net-tools

# Настройка Fail2Ban (бан на 1 час при 5 неверных попытках входа)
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
```

#### 5. Сетевой файрвол (UFW)
Оставляем открытыми только необходимые порты:
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp comment 'SSH'
sudo ufw allow 80/tcp comment 'HTTP Traefik'
sudo ufw allow 443/tcp comment 'HTTPS Traefik'
sudo ufw allow 3000/tcp comment 'Dokploy UI'
sudo ufw allow 25/tcp comment 'SMTP'
sudo ufw allow 465/tcp comment 'SMTPS'
sudo ufw allow 587/tcp comment 'Submission'
sudo ufw allow 993/tcp comment 'IMAPS'
sudo ufw allow 4190/tcp comment 'ManageSieve'
sudo ufw allow 1080/tcp comment 'GOST Proxy (Auto SOCKS5/HTTP)'
sudo ufw allow 1081/tcp comment 'GOST HTTP Proxy'
sudo ufw enable
```
*Порты баз данных `5432`, `6379`, `8080`, `9000` и `9001` наружу не открываются: доступ к ним идет только через защищенную сеть Docker, Traefik или SSH-туннель!*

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
```bash
cd /opt/server
cp .env.example .env

# Генерация надежных случайных паролей
PG_PASS=$(openssl rand -hex 16)
REDIS_PASS=$(openssl rand -hex 16)
S3_SECRET=$(openssl rand -hex 16)
WHODB_KEY=$(openssl rand -hex 32)
BULWARK_SECRET=$(openssl rand -hex 32)
PROXY_PASS=$(openssl rand -hex 16)

sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=${PG_PASS}/" .env
sed -i "s/^REDIS_PASSWORD=.*/REDIS_PASSWORD=${REDIS_PASS}/" .env
sed -i "s/^RUSTFS_SECRET_KEY=.*/RUSTFS_SECRET_KEY=${S3_SECRET}/" .env
sed -i "s/^WHODB_ENCRYPTION_KEY=.*/WHODB_ENCRYPTION_KEY=${WHODB_KEY}/" .env
sed -i "s/^BULWARK_SESSION_SECRET=.*/BULWARK_SESSION_SECRET=${BULWARK_SECRET}/" .env
sed -i "s/^PROXY_PASSWORD=.*/PROXY_PASSWORD=${PROXY_PASS}/" .env

# Подготовка папки для SSH-ключей удаленного бэкапа
mkdir -p backup/ssh
chmod 700 backup/ssh

# Запуск контейнеров
docker compose up -d --build
```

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

После запуска сервисов вам доступны:

| Сервис | URL | Назначение |
| :--- | :--- | :--- |
| **Dokploy** | `http://IP_СЕРВЕРА:3000` | Персональный PaaS: сборка сайтов из GitHub, авто-SSL Traefik |
| **WhoDB** | `http://IP_СЕРВЕРА:8080` *(SSH туннель)* или `https://whodb.DOMAIN` | Визуальная админка PostgreSQL и Redis (пароли не требует, преднастроена) |
| **RustFS Web Console** | `http://IP_СЕРВЕРА:9001/rustfs/console/` или `https://storage.DOMAIN` | Встроенная веб-консоль управления S3 бакетами и файлами |
| **RustFS S3 API** | `http://IP_СЕРВЕРА:9000` или `https://s3.DOMAIN` | Эндпоинт S3 API для приложений (совместим с MinIO / AWS SDK) |
| **Stalwart Web & Admin** | `https://mail.DOMAIN` | Веб-админка Stalwart, JMAP, автоконфигурация почты |
| **Bulwark Webmail** | `https://webmail.DOMAIN` | Пользовательский веб-интерфейс почты (Next.js JMAP клиент) |
| **GOST Proxy (Auto)** | `IP_СЕРВЕРА:1080` | SOCKS5 / HTTP прокси с паролем (выход в сеть от IP сервера) |
| **GOST Proxy (HTTP)** | `IP_СЕРВЕРА:1081` | Выделенный HTTP CONNECT прокси с авторизацией |
| **GOST Proxy (Internal)** | `data-proxy:1082` | Внутренний прокси без пароля для контейнеров в сети `dokploy-network` |

> 🔑 Пароли суперпользователя базы данных, Redis, S3 и Прокси хранятся в файле `/opt/server/.env` (`cat /opt/server/.env`).

---

## ШАГ 6. Настройка доменов и Auto-HTTPS через Traefik

Чтобы веб-панели и сайты открывались по доменам с безопасным HTTPS:

1. В панели регистратора вашего домена направьте A-записи на IP сервера:
   - `yourdomain.com` ➔ `IP_СЕРВЕРА`
   - `*.yourdomain.com` ➔ `IP_СЕРВЕРА`
2. В файле `/opt/server/.env` пропишите домен:
   ```env
   SERVER_DOMAIN=yourdomain.com
   LETSENCRYPT_EMAIL=admin@yourdomain.com
   ```
3. Перезапустите контейнеры:
   ```bash
   docker compose up -d
   ```
4. Traefik автоматически выпустит сертификаты Let's Encrypt:
   - `https://whodb.yourdomain.com` ➔ **WhoDB** (админка баз данных)
   - `https://storage.yourdomain.com` ➔ **RustFS Web Console** (панель управления S3)
   - `https://s3.yourdomain.com` ➔ **RustFS S3 API** (эндпоинт для загрузок)
   - `https://mail.yourdomain.com` ➔ **Stalwart Web / Admin / JMAP**
   - `https://webmail.yourdomain.com` ➔ **Bulwark Webmail**

А в настройках Dokploy (`http://IP_СЕРВЕРА:3000`) укажите `deploy.yourdomain.com` для защиты самой панели.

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

## ШАГ 6.2. Настройка и использование форвард-прокси (GOST v3)

В стек включен легковесный прокси-сервер [GOST v3](https://github.com/go-gost/gost) (`gogost/gost:3.3.0`, потребление памяти ~10–12 МБ). Он позволяет вашим приложениям, ботам, парсерам или личным устройствам делать запросы в интернет от имени чистого статического IP-адреса сервера.

### Порты и схема работы

| Порт / Адрес | Протокол | Авторизация | Сфера применения |
| :--- | :--- | :--- | :--- |
| **`1080`** (внешний) | `auto` (SOCKS5 + HTTP) | `PROXY_USER` / `PROXY_PASSWORD` | Telegram, мобильные клиенты, браузеры |
| **`1081`** (внешний) | `http` (HTTP CONNECT) | `PROXY_USER` / `PROXY_PASSWORD` | Утилита curl, внешние интеграции, библиотеки с поддержкой HTTP-прокси |
| **`1082`** (внутренний) | `auto` (SOCKS5 + HTTP) | Без пароля | Контейнеры внутри сети `dokploy-network` (`http://data-proxy:1082`) |

> 🔒 **Безопасность**: Порты `1080` и `1081` защищены файрволом UFW и требуют ввода логина/пароля. Внутренний порт `1082` не доступен из интернета, к нему могут подключаться только контейнеры из внутренней Docker-сети `dokploy-network`.

### Примеры подключения

#### 1. Проверка через curl с вашего компьютера:
```bash
# Через SOCKS5 (порт 1080)
curl -s --socks5-hostname "user:password@IP_СЕРВЕРА:1080" https://api.ipify.org

# Через HTTP CONNECT (порт 1081)
curl -s -x "http://user:password@IP_СЕРВЕРА:1081" https://api.ipify.org
```
*(В ответе должен вернуться внешний IP-адрес вашего VPS)*

#### 2. Внутри проектов и ботов в Dokploy:
Контейнеры внутри сети `dokploy-network` обращаются к `data-proxy:1082` напрямую без логина и пароля:
```env
HTTP_PROXY="http://data-proxy:1082"
HTTPS_PROXY="http://data-proxy:1082"
ALL_PROXY="socks5://data-proxy:1082"
```

#### 3. В клиенте Telegram (Desktop / Mobile):
- Откройте: **Настройки ➔ Продвинутые настройки ➔ Тип соединения (Прокси)**.
- Выберите **SOCKS5**.
- Сервер: `IP_СЕРВЕРА`, Порт: `1080`.
- Имя пользователя: `PROXY_USER` из `.env`.
- Пароль: `PROXY_PASSWORD` из `.env`.

#### 4. В браузере (через ZeroOmega / FoxyProxy):
- Настройте прокси-профиль **SOCKS5** или **HTTP** с адресом `IP_СЕРВЕРА:1080` и авторизацией.

---

## ШАГ 7. Деплой проектов и изоляция баз данных

### 1. Создание отдельной базы под проект в 1 клик
```bash
cd /opt/server
./scripts/create-project-db.sh my_shop
```
Скрипт создаст базу `my_shop`, отдельного пользователя `my_shop_user` со случайным надежным паролем и распечатает строку `DATABASE_URL`.

### 2. Деплой приложения в Dokploy
1. В Dokploy нажмите **Create Application** ➔ выберите GitHub-репозиторий и ветку `main`.
2. В разделе **Environment** укажите переменные:
   ```env
   DATABASE_URL="postgresql://my_shop_user:ПАРОЛЬ@data-postgres:5432/my_shop?schema=public"
   REDIS_HOST="data-redis"
   REDIS_PORT=6379
   REDIS_PASSWORD="ВАШ_REDIS_PASSWORD"
   S3_ENDPOINT="http://s3:9000"
   ```
3. В разделе **Domains** введите домен сайта (например, `shop.yourdomain.com`).
4. Нажмите **Deploy**. Приложение развернется в закрытой сети `dokploy-network` с автоматическим HTTPS.

---

## ШАГ 8. Автоматические бэкапы и восстановление

Сервис `data-backup` изолирован в сетях `data-internal` (доступ к Postgres/S3) и `backup-egress` (выход в интернет без доступа к сайтам Dokploy) и реализует 5-фазный надежный конвейер:
1. **Дамп и двойная верификация PostgreSQL**: `pg_dumpall` для кластера + раздельные дампы баз. Проверка gzip-целостности (`gzip -t`) и проверка обязательного итогового маркера окончания дампа (защита от неполных/оборванных дампов) с вычислением чексумм `.sha256`.
2. **Архивация файлов RustFS S3**: Автоматическое обнаружение пользовательских бакетов S3 (загруженные пользователями файлы, аватары, документы) и упаковка их в `s3_bucket_<name>_*.tar.gz` с верификацией целостности tar.
3. **Почтовый стек (Stalwart + Bulwark)**: Архивация конфигурации `/etc/stalwart`, базы RocksDB с письмами `/var/lib/stalwart` и пользовательских настроек Bulwark в tar.gz с расчетом `.sha256`.
4. **Локальный S3 (RustFS) + проверка размера**: Выгрузка дампов и архивов в бакет `s3://backups/` с обязательной верификацией соответствия байтового размера в S3 локальному файлу.
5. **Удаленный Offsite-бэкап (SSH/SCP) + проверка sha256**: Передача всех дампов и S3/почтовых архивов на внешний сервер (если задан `BACKUP_REMOTE_HOST`) с удаленным запуском `sha256sum -c` прямо на целевом сервере.
6. **Оповещения в Telegram**: При сбое бот сообщает точную стадию ошибки (PostgreSQL, S3, S3 Files, Mail или Remote). При успехе — отчет со списком баз и архивов (дамп прикрепляется файлом, если размер <= 48 МБ).
7. **Ротация**: Автоматическая чистка локальных и удаленных файлов старше `KEEP_DAYS` (7 дней).

### Быстрое восстановление базы, S3 файлов или почты в случае сбоя:
```bash
cd /opt/server
./scripts/restore.sh
```
Скрипт выведет список доступных точек восстановления (дампы PostgreSQL, архивы S3 бакетов и почтовые базы) и безопасно восстановит данные после ввода `yes`.

---

## ШАГ 9. Проверка здоровья системы (Doctor)

В любой момент состояние сервера и всех контейнеров проверяется командой:
```bash
cd /opt/server
./scripts/doctor.sh
```
Скрипт выведет статус CPU/RAM/Swap, статус Fail2Ban, открытые порты UFW, список контейнеров и пинг ко всем базам.
