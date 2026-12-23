# Пошаговый запуск нового VPS (Server v2)

Руководство для чистого **Ubuntu 22.04/24.04 LTS** или **Debian 12** (KVM, от 2 vCPU / 4 GB RAM).

---

## Шаг 1. Настройте DNS-записи у регистратора (до запуска `setup.sh`)

Создайте A-записи, указывающие на IP вашего VPS (либо одну wildcard-запись `* → IP_СЕРВЕРА` + `@ → IP_СЕРВЕРА`):

| Поддомен | Сервис |
|---|---|
| `server` | Openship (главная панель деплоя сайтов и проектов) |
| `auth`, `login` | Pocket ID + Tinyauth (вход по Passkeys во все админки) |
| `db` | WhoDB (PostgreSQL 18 + Valkey 9) |
| `backup` | Databasus (автобэкапы БД в S3 / Google Drive / SFTP / Telegram) |
| `s3`, `s3-console` | RustFS S3 API и веб-консоль |
| `monitor`, `logs`, `updates` | Beszel, Dozzle, Cup |
| `mail` | Stalwart Mail + Bulwark Lite (`/webmail/`) |

*(Создавайте только те поддомены, модули которых планируете включать; wildcard `*` закрывает сразу все.)*

---

## Шаг 2. Безопасный вход по SSH (2 этапа)

На сервере под `root`:
```bash
apt-get update && apt-get install -y git
git clone https://github.com/cameronclass/Server.git /opt/server
cd /opt/server

# Этап 1: создаём пользователя admin с вашим публичным SSH-ключом
sudo ./scripts/init-user.sh admin "ssh-ed25519 AAAA...ваш_ключ"
```

Откройте **вторую вкладку терминала** на компьютере и проверьте вход `ssh admin@IP_СЕРВЕРА`. Только убедившись, что вход работает, выполните во второй вкладке:
```bash
cd /opt/server
sudo ./scripts/init-user.sh --harden admin
```
Теперь парольный вход и вход под `root` отключены безопасно.

---

## Шаг 3. Запуск конструктора `setup.sh`

```bash
cd /opt/server
sudo ./setup.sh
```

Мастер установит `just` и `gum`, спросит ваш домен/email, даст выбрать пресет (`default` рекомендуется) или отдельные модули, сгенерирует все секреты в `.env`, включит **zram + 2 GB swap**, **Reaction** (Rust IPS), **UFW + `DOCKER-USER`**, Docker, поднимет контейнеры и выпустит SSL-сертификаты Let's Encrypt.

> Если DNS-записи ещё не успели обновиться во время первого запуска, подождите 5 минут и просто выполните:
> ```bash
> sudo just routes
> ```

---

## Шаг 4. Настройка Passkeys за 2 минуты (Pocket ID + Tinyauth)

1. Откройте `https://auth.ВАШ_ДОМЕН/setup` и зарегистрируйте свой **Passkey** (TouchID / FaceID / пароль-менеджер).
2. В меню **OIDC Clients → Add OIDC Client**:
   - **Name:** `Tinyauth`
   - **Callback URLs:** `https://login.ВАШ_ДОМЕН/api/oauth/callback/pocketid`
3. Скопируйте выданные **Client ID** и **Client Secret** в `/opt/server/.env`:
   ```env
   TINYAUTH_POCKETID_CLIENT_ID=...
   TINYAUTH_POCKETID_CLIENT_SECRET=...
   TINYAUTH_OAUTH_AUTOREDIRECT=pocketid
   ```
4. Примените настройки:
   ```bash
   sudo just up && sudo just routes
   ```
Готово! Теперь `db.`, `backup.`, `s3-console.`, `monitor.`, `logs.`, `updates.` открываются по единому Passkey без паролей и без VPN.

---

## Шаг 5. Быстрая донастройка сервисов (по 1 минуте)

### A. Openship (`https://server.ВАШ_ДОМЕН`)
- Создайте администратора и включите 2FA.
- Подключите GitHub/GitLab — **по умолчанию все проекты собираются прямо на самом сервере** (благодаря 2 GB zram + 2 GB swap обычные сайты и API собираются спокойно и без GitHub Actions).
- **Опционально (если проект тяжёлый — большой Next.js/Rust — и хотите собрать мощностями своего ПК/Mac):** выполните со своего компьютера одну команду:
  ```bash
  just ship ../мой-проект my-site:latest admin@IP_СЕРВЕРА
  ```
  Образ соберётся на вашем компьютере, сожмётся (`zstd`/`gzip`) и напрямую по SSH загрузится в Docker на сервере — без лимитов GitHub Actions и без сторонних registry!

### B. Beszel (`https://monitor.ВАШ_ДОМЕН`)
- Создайте аккаунт → **Add System** → в поле Host укажите `/beszel_socket/beszel.sock` → скопируйте `Public Key` и `Token` в `.env` (`BESZEL_AGENT_KEY`, `BESZEL_AGENT_TOKEN`), допишите `,beszel-agent` в `COMPOSE_PROFILES` и выполните `sudo just up`.
- В настройках Beszel добавьте Telegram-уведомления о нагрузке CPU/RAM/диска.

### C. Databasus (`https://backup.ВАШ_ДОМЕН`)
- Добавьте подключение к PostgreSQL 18: хост `postgres`, порт `5432`, логин/пароль из `.env`.
- Добавьте облачное хранилище (S3 / Timeweb / R2 / Google Drive / SFTP) и Telegram-бота для отчётов.

### D. Почта Stalwart + Bulwark Lite (`https://mail.ВАШ_ДОМЕН`)
1. Откройте `https://mail.ВАШ_ДОМЕН`, пройдите стартовый мастер и создайте почтовый домен + ящики.
2. Включите встроенный вебмейл **Bulwark Lite** (0 MB доп. RAM, без CORS):
   ```bash
   sudo just mail-webmail
   ```
   После этого веб-почта откроется на `https://mail.ВАШ_ДОМЕН/webmail/`.
3. Для доставки писем добавьте DNS-записи `MX`, `SPF`, `DKIM`, `DMARC` (значения покажет сам Stalwart), задайте `PTR` (rDNS) у хостинга и настройте в Stalwart TLS-сертификат для SMTP/IMAP через ACME DNS-01.

---

## Шаг 6. Проверка здоровья сервера

```bash
sudo just doctor
```
Команда проверит только те модули, которые вы реально включили, и покажет `0 failed check(s)`.
