# 📖 Полный путеводитель: От чистого VPS до работающего продакшена

> **Ситуация**: Вы только что арендовали чистый сервер (Ubuntu 22.04 / 24.04 LTS на Timeweb, Hetzner, Selectel и др.).  
> У вас есть только **IP-адрес** и временный пароль **`root`** из письма хостинга.  
> Репозиторий **`cameronclass/Server` — приватный**, поэтому сервер не может скачать его без авторизации по SSH-ключу.  
> Ниже приведён строгий хронологический порядок действий без единого разрыва логики.

---

## 🗺️ Карта действий (Хронология)

```text
ШАГ 0 (Локальный ПК)       Генерируем SSH-ключ для входа и настраиваем ~/.ssh/config
       │
       ▼
ШАГ 1 (Сервер под root)    Входим по паролю root, создаем юзера deploy, 
                           прописываем ключ и намертво отключаем root и пароли
       │
       ▼
ШАГ 2 (Сервер под deploy)  Генерируем SSH-ключ сервера (Deploy Key) 
                           и добавляем его в GitHub для доступа к репозиторию
       │
       ▼
ШАГ 3 (Сервер под deploy)  Клонируем приватный репозиторий:
                           git clone git@github.com:cameronclass/Server.git /opt/server
       │
       ▼
ШАГ 4 (Сервер под deploy)  Запускаем 1-click автоматизацию: sudo ./setup.sh
                           (Swap 4G, Sysctl, Limits, Fail2Ban, UFW, Docker, Dokploy, Стек БД, S3)
       │
       ▼
ШАГ 5 (Браузер)            Привязываем домены, деплоим проекты и пользуемся WhoDB / Filestash
```

---

## ШАГ 0. Подготовка на вашем компьютере (2 минуты)

Все команды этого шага выполняются в терминале вашего локального компьютера (Mac / Linux / WSL).

### 1. Генерация ключа для доступа к серверу
```bash
ssh-keygen -t ed25519 -f ~/.ssh/server_key -C "admin@vps"
```
*(Нажмите Enter на все вопросы, чтобы сохранить без пароля на ключ)*

### 2. Настройка быстрого алиаса в `~/.ssh/config`
Откройте конфигурационный файл SSH:
```bash
nano ~/.ssh/config
```
Добавьте блок (замените `IP_СЕРВЕРА` на реальный IP из письма):
```text
Host my_vps
    HostName IP_СЕРВЕРА
    User deploy
    IdentityFile ~/.ssh/server_key
```

### 3. Копирование публичного ключа
Выведите ключ на экран и скопируйте его:
```bash
cat ~/.ssh/server_key.pub
```
*(Строка вида: `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI... admin@vps`)*

---

## ШАГ 1. Первый вход на сервер и защита SSH (2 минуты)

### 1. Вход под root по паролю хостинга
```bash
ssh root@IP_СЕРВЕРА
```
*(Введите временный пароль из письма провайдера)*

### 2. Создание пользователя `deploy`, установка ключа и блокировка root
Выполните в консоли сервера следующий готовый блок команд (вместо `ВСТАВЬТЕ_ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ` подставьте строку, скопированную на Шаге 0):

```bash
# 1. Создание пользователя deploy с правами sudo
useradd -m -s /bin/bash -G sudo deploy
echo "deploy ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-deploy

# 2. Добавление вашего SSH-ключа
mkdir -p /home/deploy/.ssh
echo "ВСТАВЬТЕ_ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ" > /home/deploy/.ssh/authorized_keys
chmod 700 /home/deploy/.ssh
chmod 600 /home/deploy/.ssh/authorized_keys
chown -R deploy:deploy /home/deploy/.ssh

# 3. Отключение входа по паролям и отключение root
sed -i 's/PasswordAuthentication yes/PasswordAuthentication no/g' /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true
sed -i -E 's/^[#]*\s*PermitRootLogin\s+.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*PasswordAuthentication\s+.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i -E 's/^[#]*\s*KbdInteractiveAuthentication\s+.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config

# 4. Перезапуск службы SSH
systemctl restart ssh || systemctl restart sshd
```

### 3. Критическая проверка входа
> ⚠️ **ВНИМАНИЕ:** НЕ ЗАКРЫВАЙТЕ текущее окно консоли `root`!
> Откройте **новую вкладку терминала на вашем компьютере** и проверьте вход:
> ```bash
> ssh my_vps
> ```
> Если вы вошли сразу под пользователем `deploy` без запроса пароля — сервер надёжно защищён.  
> Теперь старую вкладку `root` можно закрыть. Все дальнейшие действия выполняются в сессии `deploy`.

---

## ШАГ 2. Авторизация сервера в GitHub (Deploy Key) (2 минуты)

Так как репозиторий `cameronclass/Server` **приватный**, сервер должен иметь право скачать его с GitHub по SSH.

### 1. Генерация ключа сервера для GitHub
В терминале сервера под пользователем `deploy` выполните:
```bash
ssh-keygen -t ed25519 -C "vps-deploy-key" -f ~/.ssh/id_ed25519 -N ""
```

### 2. Вывод публичного ключа сервера
```bash
cat ~/.ssh/id_ed25519.pub
```
Скопируйте полученную строку.

### 3. Добавление ключа на GitHub
Выберите один из двух вариантов:
- **Вариант А (Рекомендуется — доступ ко всем вашим репозиториям):**  
  Перейдите в [github.com/settings/keys](https://github.com/settings/keys) ➔ нажмите **New SSH key** ➔ в поле Title напишите `My VPS Server` ➔ в поле Key вставьте скопированный ключ ➔ нажмите **Add SSH key**.
- **Вариант Б (Только для этого репозитория):**  
  Перейдите в репозиторий `cameronclass/Server` ➔ **Settings** ➔ **Deploy Keys** ➔ **Add deploy key** ➔ вставьте ключ, отметьте галочку `Allow write access` (если нужен git push) ➔ сохраните.

### 4. Проверка связи с GitHub
В терминале сервера выполните:
```bash
ssh -T -o StrictHostKeyChecking=accept-new git@github.com
```
*(На вопрос `Are you sure you want to continue connecting (yes/no/[fingerprint])?` напишите `yes` и нажмите Enter).*

Ответ GitHub должен быть:
```text
Hi cameronclass! You've successfully authenticated, but GitHub does not provide shell access.
```
Связь установлена! Теперь сервер имеет полный доступ к вашим приватным репозиториям.

---

## ШАГ 3. Клонирование репозитория на сервер (30 секунд)

Установите `git` (если ещё не установлен) и склонируйте шаблон в папку `/opt/server`:

```bash
sudo apt update && sudo apt install -y git

# Создаем системную папку и отдаем права пользователю deploy
sudo mkdir -p /opt/server
sudo chown -R deploy:deploy /opt/server

# Клонируем приватный репозиторий по SSH
git clone git@github.com:cameronclass/Server.git /opt/server
cd /opt/server
```

---

## ШАГ 4. Запуск полной настройки сервера (`setup.sh`) (3 минуты)

Сделайте скрипты исполняемыми и запустите мастер-скрипт:

```bash
chmod +x setup.sh scripts/*.sh backup/*.sh
sudo ./setup.sh
```

### Что скрипт делает полностью автоматически:
1. **Часовой пояс**: выставляет `Europe/Moscow`.
2. **Лимиты дескрипторов**: прописывает `nofile 65536` в `/etc/security/limits.conf` (защита от ошибки `too many open files` при большом числе контейнеров).
3. **Оптимизация ядра (Sysctl)**: включает защиту от SYN-flood атак (`tcp_syncookies = 1`, `rp_filter = 1`), настраивает `vm.swappiness = 10` и `vm.vfs_cache_pressure = 50`.
4. **Файл подкачки (Swap 4GB)**: создаёт `/swapfile` на 4 ГБ и прописывает в `/etc/fstab` (сервер никогда не зависнет при сборке тяжелых проектов `npm run build` или Docker-образов).
5. **Fail2Ban**: настраивает автоматический бан на 1 час для IP-адресов, совершивших 5 неудачных попыток входа по SSH.
6. **Сетевая броня (UFW)**: закрывает все входящие порты. Открывает только:
   - `22/tcp` — SSH
   - `80/tcp` — HTTP (Traefik)
   - `443/tcp` — HTTPS (Traefik)
   - `3000/tcp` — веб-панель Dokploy
   *Порты баз данных `5432` и `6379` надёжно запечатаны внутри сервера и недоступны из интернета.*
7. **Docker Daemon**: настраивает автоматическую ротацию логов контейнеров (`max-size: 10m`, `max-file: 3`) в `/etc/docker/daemon.json` (контейнеры физически не смогут переполнить диск).
8. **Dokploy PaaS + Traefik**: устанавливает Dokploy и запускает обратный прокси Traefik с поддержкой автоматического выпуска SSL-сертификатов Let's Encrypt.
9. **Стек баз данных и хранилища**:
   - Генерирует надёжные случайные мастер-пароли в `.env`.
   - Запускает **PostgreSQL 16**, **Redis Alpine**, **SeaweedFS S3**, админку **WhoDB**, файловый веб-диск **Filestash** и фоновый сервис автобэкапов.
10. **Финальный отчёт**: выводит в консоль готовые ссылки на панели и мастер-пароли.

---

## ШАГ 5. Доступ к панелям управления

После завершения работы скрипта вам доступны:

| Сервис | Адрес | Назначение |
| :--- | :--- | :--- |
| **Dokploy** | `http://IP_СЕРВЕРА:3000` | Персональный PaaS: привязка GitHub, деплой сайтов и ботов |
| **WhoDB** | `http://IP_СЕРВЕРА:8080` | Визуальная веб-админка для PostgreSQL и Redis |
| **Filestash** | `http://IP_СЕРВЕРА:8334` | Файловый веб-диск для S3 (просмотр и загрузка картинок) |
| **SeaweedFS S3** | `http://IP_СЕРВЕРА:9000` | S3 API эндпоинт для приложений |

> 🔑 **Где хранятся пароли**: Все сгенерированные пароли сохранены в файле `/opt/server/.env`. Вы всегда можете посмотреть их командой `cat /opt/server/.env`.

---

## ШАГ 6. Настройка доменов и автоматического HTTPS (Traefik)

Чтобы админки и сайты открывались по красивым доменам с зелёным замочком HTTPS:

1. В DNS-панели вашего регистратора доменов (Reg.ru, Cloudflare, Beget и др.) направьте A-записи на IP вашего сервера:
   - `yourdomain.com` ➔ `IP_СЕРВЕРА`
   - `*.yourdomain.com` ➔ `IP_СЕРВЕРА`
2. Откройте `/opt/server/.env`:
   ```bash
   nano /opt/server/.env
   ```
   Укажите ваш домен и email для сертификатов:
   ```env
   SERVER_DOMAIN=yourdomain.com
   LETSENCRYPT_EMAIL=admin@yourdomain.com
   ```
3. Перезапустите контейнеры:
   ```bash
   docker compose up -d
   ```
4. Traefik автоматически выпустит сертификаты Let's Encrypt:
   - `https://db.yourdomain.com` ➔ панель **WhoDB**
   - `https://files.yourdomain.com` ➔ веб-диск **Filestash**
   - `https://s3.yourdomain.com` ➔ **S3 API**

А в самой панели Dokploy (`http://IP_СЕРВЕРА:3000`) вы можете в настройках указать домен `deploy.yourdomain.com`, и панель деплоя также перейдёт на безопасный HTTPS.

---

## ШАГ 7. Деплой проектов и изоляция баз данных

### 1. Создание отдельной базы под проект
Никогда не используйте пользователя `postgres` в боевых сайтах! Для каждого отдельного сайта создавайте изолированную базу в 1 секунду:

```bash
cd /opt/server
./scripts/create-project-db.sh my_shop
```

Скрипт создаст:
- Базу данных `my_shop`.
- Пользователя `my_shop_user` со случайным сильным паролем.
- Изолированные права (нет доступа к другим базам).
- Распечатает готовую строчку `DATABASE_URL` для копирования.

### 2. Деплой сайта в Dokploy
1. Откройте панель Dokploy в браузере.
2. Нажмите **Create Application** ➔ выберите **GitHub** ➔ укажите нужный репозиторий и ветку (например, `main`).
3. В разделе **Environment** укажите переменные:
   ```env
   DATABASE_URL="postgresql://my_shop_user:ПАРОЛЬ@data-postgres:5432/my_shop?schema=public"
   REDIS_HOST="data-redis"
   REDIS_PORT=6379
   S3_ENDPOINT="http://data-s3:9000"
   ```
4. В разделе **Domains** укажите домен сайта (например, `shop.yourdomain.com`).
5. Нажмите **Deploy**. Приложение соберётся, Traefik подключит SSL, а контейнер свяжется с базой данных внутри закрытой сети `dokploy-network`.

---

## ШАГ 8. Автоматические бэкапы и восстановление

- **Расписание**: каждую ночь в 03:00 сервис `data-backup` создаёт полный дамп всех баз (`pg_all_databases_*.sql.gz`) и точечные дампы каждой базы (`db_<name>_*.sql.gz`).
- **Хранение**: локально в папке `/opt/server/backups/` + в S3-бакете `backups`.
- **Telegram**: если в `.env` заполнены `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`, бэкап прилетает прямо в чат. Если дамп больше 48 МБ (лимит Telegram Bot API 50 МБ), бот отправляет информационный алерт со статусом и ссылкой на S3.

### Восстановление базы данных за 1 команду:
```bash
cd /opt/server
./scripts/restore.sh
```
Скрипт покажет список всех дампов, размеры и восстановит базу после подтверждения `yes`.

---

## ШАГ 9. Проверка здоровья сервера (Doctor)

В любой момент состояние всех компонентов сервера проверяется командой:
```bash
cd /opt/server
./scripts/doctor.sh
```
Скрипт проверяет:
- Свободную память, Swap и диск.
- Статус файрвола UFW и баны Fail2Ban.
- Docker-сеть `dokploy-network` и потребление памяти каждым контейнером.
- Доступность PostgreSQL, Redis, S3 и Dokploy.

---

## ❓ FAQ и решение проблем

1. **Ошибка при клонировании: `Permission denied (publickey)`**  
   *Причина*: Серверный ключ не добавлен в GitHub или связь не проверена.  
   *Решение*: Выполните `cat ~/.ssh/id_ed25519.pub`, добавьте ключ на [github.com/settings/keys](https://github.com/settings/keys), затем выполните `ssh -T -o StrictHostKeyChecking=accept-new git@github.com`.

2. **Ошибка при первом входе по SSH: `Permission denied (publickey)`**  
   *Причина*: Ошибка в правах на папку ключей или неверный приватный ключ на локальном ПК.  
   *Решение*: Подключитесь через веб-консоль хостинга (VNC/KVM) и проверьте `chmod 700 /home/deploy/.ssh` и `chmod 600 /home/deploy/.ssh/authorized_keys`.

3. **Случайно заблокировали себя в UFW**  
   *Решение*: Откройте веб-консоль хостинга (VNC/KVM в личном кабинете провайдера), залогиньтесь под `root` или `deploy` и выполните `sudo ufw allow 22/tcp`.

4. **Ошибка `permission denied while trying to connect to the Docker daemon socket`**  
   *Решение*: Пользователь `deploy` ещё не обновил группы в текущей сессии. Выполните команду `newgrp docker` или переподключитесь по SSH.
