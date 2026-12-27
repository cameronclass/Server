# Server v2 — Модульный конструктор VPS (2 vCPU / 4 GB RAM)

Шаблон для быстрого, красивого и безопасного запуска чистого Linux VPS (Ubuntu 22.04/24.04, Debian 12) с современным минималистичным UI, защитой админок через **Passkeys** и возможностью включать/отключать любой модуль одной командой.

## Что включено по умолчанию (рекомендуемый стек)

| Слот | Модуль по умолчанию | Поддомен | Альтернативы в конструкторе |
|---|---|---|---|
| **Платформа деплоя** | **Openship `v2.1.2`** (Git, Docker, Compose, OpenResty Auto-SSL) | `https://server.DOMAIN` | `caddy,arcane` (Go + Svelte 5), `caddy,komodo` (Rust), `just install-dokploy` (для 8+ GB) |
| **Вход по Passkeys (SSO)** | **Pocket ID `v3.3.0`** + **Tinyauth `v5.2.0`** (TouchID/FaceID, без Google OAuth) | `https://auth.DOMAIN`, `https://login.DOMAIN` | Опционально отключается; приватный VPN: `just install-tailscale` или `wg-easy` |
| **База данных + Кэш** | **PostgreSQL 18** + **Valkey 9** (BSD-3 замена Redis) | *(внутренняя сеть `data-app`)* | Отключаются по отдельности (`postgres`, `valkey`) |
| **Админка БД (2-в-1)** | **WhoDB `0.144.0`** (PostgreSQL + Valkey в одном UI) | `https://db.DOMAIN` *[Passkey]* | Отключается (`whodb`) |
| **Бэкапы БД** | **Databasus `v3.84.0`** (S3 / Google Drive / SFTP / Telegram) | `https://backup.DOMAIN` *[Passkey]* | `backrest` (Go + Restic/Rustic), `zerobyte`, `backup-cli` (`age` + SSH/S3) |
| **S3-хранилище** | **RustFS `1.1.0`** (Rust S3 + встроенная консоль) | `https://s3.DOMAIN`, `https://s3-console.DOMAIN` *[Passkey]* | `garage` (Garage v2.6 + Garage UI), `filebrowser` (FileBrowser Quantum) |
| **Мониторинг и логи** | **Beszel** (метрики + Telegram) + **Dozzle** (логи) + **Cup** (Rust, обновления) | `monitor.`, `logs.`, `updates.` *[Passkey]* | Отключается профилем `monitoring` |
| **Почта + Webmail** | **Stalwart `v1.3.2`** (Rust) + **Bulwark Lite** (на `/webmail/`, 0 MB доп. RAM) | `https://mail.DOMAIN` и `/webmail/` | Отключается профилем `mail` |
| **Защита ОС** | **zram + 2 GB swap**, **UFW + `DOCKER-USER`**, **Reaction** (Rust IPS, ~6 MiB) | *(хост)* | Автоматический fallback на Fail2Ban; опц. прокси `proxy` (GOST v3) |

---

## Быстрый старт (3 шага)

### 1. Подготовьте SSH и скачайте шаблон на сервер
Подробный пошаговый чеклист (DNS, клонирование приватного репо, SSH-ключ, Passkeys, почта): **[GUIDE.md](GUIDE.md)**.

```bash
apt-get update && apt-get install -y git sudo curl ca-certificates python3
git clone git@github.com:cameronclass/Server.git /opt/server   # через ssh -A или Deploy Key / PAT
cd /opt/server
./scripts/init-user.sh admin   # 2-этапный безопасный SSH (опционально)
```

### 2. Запустите интерактивный конструктор
```bash
sudo ./setup.sh
```
Мастер спросит домен, email для SSL и предложит выбрать **пресет** (по умолчанию — Openship + весь стек) или **свой набор модулей галочками**, сам сгенерирует секреты в `.env`, настроит файрвол (`UFW + DOCKER-USER`), zram/swap, Docker, запустит контейнеры и выпустит HTTPS-сертификаты (админки до привязки Passkeys закрыты статусом `503`).

### 3. Включите вход по Passkeys (за 2 минуты)
1. Откройте `https://auth.ВАШ_ДОМЕН/setup` → создайте первый Passkey (TouchID / FaceID / ключ браузера).
2. В Pocket ID создайте **OIDC Client** (`Tinyauth`) с Callback URL:
   `https://login.ВАШ_ДОМЕН/api/oauth/callback/pocketid`
3. Вставьте `Client ID` и `Client Secret` в `.env` (`TINYAUTH_POCKETID_CLIENT_ID`, `TINYAUTH_POCKETID_CLIENT_SECRET`; по желанию задайте `TINYAUTH_OAUTH_AUTOREDIRECT=pocketid`).
4. Активируйте защиту всех админок одной командой:
   ```bash
   sudo just up && sudo just routes
   ```

---

## Ежедневные команды (`just`)

```bash
just                  # список всех команд
just modules          # включить/выключить любые модули в мастере
just urls             # показать все активные поддомены
just status           # контейнеры и реальное потребление RAM/CPU
just doctor           # диагностика ТОЛЬКО активных модулей
just routes           # перегенерировать HTTPS-роуты и сертификаты
just db my_shop       # создать изолированную БД + роль PostgreSQL 18
just s3-bucket media  # создать бакет в RustFS или Garage
just mail-webmail     # подключить Bulwark Lite на https://mail.DOMAIN/webmail/
just hygiene          # безопасная очистка неиспользуемых слоёв Docker и BuildKit
just ship ../app app:v1 admin@IP # опционально: собрать тяжёлый проект на ПК и отправить по SSH
just test             # прогнать все проверки шаблона локально (0 минут GitHub Actions)
just install-tailscale # опционально: приватный VPN Tailscale
just install-dokploy   # опционально (для VPS 8+ GB): установить Dokploy v0.31+
```

Подробности по подключению проектов, почте, бэкапам и восстановлению: **[OPERATIONS.md](OPERATIONS.md)**.
