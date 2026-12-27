<div align="center">

# serverup

**Настраивает пустой Linux VPS за 5 минут — через одно интерактивное меню.**

[English](README.md) · Русский

[![Checks](https://github.com/cameronclass/Server/actions/workflows/check.yml/badge.svg)](https://github.com/cameronclass/Server/actions/workflows/check.yml)
![OS](https://img.shields.io/badge/OS-Ubuntu%2022%2F24%20%7C%20Debian%2012%2F13-blue)
![Deps](https://img.shields.io/badge/CLI-Python%203%20(0%20зависимостей)-2ea44f)
![License](https://img.shields.io/badge/License-MIT-gray)

</div>

---

## Быстрый старт

Зайди на новый VPS под `root` и выполни одну команду:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

> Если на чистом образе нет `curl`, сначала выполни `apt update && apt install -y curl`. Остальное (`git`, `python3`, сертификаты) скрипт поставит сам и сразу откроет мастер.

Если у тебя **несколько серверов** и хочешь управлять ими со своего Mac или Linux-ПК, поставь один раз на компьютер:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Вернуться в меню позже: `sudo serverup` на сервере (или `serverup` на компьютере).

---

## Как это работает

```text
┌  serverup v3.0.0
│  ● SSH ── ◆ Стек ── ○ Домен ── ○ Установка
│
◇  Выбери тип сервера
│  ❯ 1. Сервер под сайты  (4+ ГБ RAM)
│         Openship, PG18, Valkey, WhoDB, RustFS S3, Databasus, мониторинг (~1 ГБ)
│    2. Лёгкий сервер  (2 ГБ RAM)
│         Openship, PG18, Valkey, WhoDB, мониторинг — без RustFS и Databasus (~650 МБ)
│    3. Базовый VPS  (без домена)
│         Только защита ОС, файрвол UFW/DOCKER-USER, BBR, zram и Docker (~300 МБ)
```

1. **Язык (`Русский` / `English`)** — выбираешь один раз, программа запоминает.
2. **Защита SSH** — создаёт `admin`, забирает твои публичные ключи с `github.com/<ник>.keys`, проверяет по журналу сервера, что ты реально вошёл по ключу (`Accepted publickey`), и только после этого отключает `root` и пароли (при ошибке конфиг откатывается сам).
3. **Стек и проверка RAM** — видит объём памяти сервера (на 2 ГБ сам предложит пресет `Лёгкий`), даёт выбрать готовый пресет или отметить модули галочками.
4. **Мгновенный HTTPS** — можно выбрать бесплатный временный домен по IP (`1-2-3-4.sslip.io`, при лимите сам переключится на `nip.io`), свой домен или режим без домена. Скрипт выпускает один общий SSL-сертификат на все поддомены и показывает карточку со ссылками и паролем общей двери.

---

## Что включено

### Готовые пресеты

| Пресет | Для какого VPS | Память в простое | Состав |
|---|---|---|---|
| **Базовый** | Боты, агенты, VPN, чистый Docker | ~300 МБ | Защита ОС + UFW/`DOCKER-USER` + BBR + `zram`/swap + Reaction + Docker |
| **Лёгкий** | Маленький VPS на 2 ГБ RAM | ~650 МБ | Базовый + Openship + Tinyauth + PostgreSQL 18 + Valkey 9 + WhoDB + Мониторинг |
| **Сервер под сайты** *(по умолчанию)* | 4+ ГБ RAM под рабочие проекты | ~1.0 ГБ | Лёгкий + RustFS (S3) + Databasus (бэкапы БД) |
| **Полный** | 4+ ГБ RAM со своей почтой и DR | ~1.1 ГБ | Сервер под сайты + почта Stalwart + ночные шифрованные бэкапы |

### Модули

| Роль | Инструмент | Зачем нужен | Память (факт) |
|---|---|---|---|
| **Деплой сайтов** | [Openship](https://github.com/oblien/openship) v2.1 | Деплой из Git и Docker Compose + OpenResty Edge | ~460 МБ |
| **Общая дверь** | [Tinyauth](https://github.com/steveiliop56/tinyauth) v5.2 | Единый экран входа для всех админок (авто-пароль сразу) | ~26 МБ |
| **FaceID / TouchID** *(опция)* | [Pocket ID](https://github.com/pocket-id/pocket-id) v3.3 | Вход в админки по Passkeys вместо пароля | ~53 МБ |
| **Базы и кэш** | PostgreSQL 18 + Valkey 9 + WhoDB | Общая БД, кэш (замена Redis) и веб-админка 2-в-1 | ~11–100 МБ |
| **S3-хранилище** | [RustFS](https://github.com/rustfs/rustfs) 1.1 | S3-хранилище на Rust с веб-консолью | ~176 МБ |
| **Бэкапы** | Databasus + `backup-cli` | Веб-бэкапы БД + ночное `age`-шифрование на внешний S3/SSH и изолированное восстановление | ~150 МБ / ~5 МБ |
| **Мониторинг** | Beszel + Dozzle + Cup | Метрики и Telegram-алерты, живые логи контейнеров, проверка обновлений | ~99 МБ |
| **Почта** *(опция)* | Stalwart v1.3 + Bulwark Lite | Почтовый сервер на Rust + веб-почта на `/webmail/` *(нужен свой домен)* | ~16 МБ |
| **VPN и прокси** *(опция)* | Tailscale, wg-easy v15, GOST v3 | Приватная сеть, веб-панель WireGuard, SOCKS5/HTTP прокси | ~15–35 МБ |

---

## Безопасность из коробки

- **SSH:** валидация публичных ключей GitHub через `ssh-keygen`, починка прав домашней папки, доказательство входа по `Accepted publickey` в логах, запрет на скрытые `Match`-блоки, автооткат при сбое.
- **Файрвол:** UFW и цепочка `DOCKER-USER` (контейнеры Docker не открывают порты в обход правил), отключение конфликтующих служб автозапуска, проверка реальных правил прямо в ядре `iptables`.
- **Запас прочности:** ускорение сети TCP BBR, сжатая память `zram` (35% `zstd`) + 2 ГБ swap (с проверкой свободного диска), автообновления безопасности, `Reaction` на Rust от перебора паролей (~6 МБ RAM, запасной вариант — Fail2Ban), ротация логов и еженедельная безопасная чистка кэша Docker.
- **Изоляция:** базы живут во внутренних сетях Docker (`data-internal` / `data-app`); админки закрываются кодом `503`, если вход не настроен.

---

## Частые задачи (всё через меню `sudo serverup`)

<details>
<summary><b>Добавить публичный SSH-ключ в GitHub (один раз)</b></summary>

1. Создай ключ на компьютере, если его ещё нет: `ssh-keygen -t ed25519`.
2. Добавь содержимое `~/.ssh/id_ed25519.pub` в [настройки GitHub](https://github.com/settings/keys). Приватный файл без `.pub` никуда не загружай.
3. GitHub публикует ключи по адресу `https://github.com/<ник>.keys` — `serverup` сам подтягивает их на каждый новый VPS.

</details>

<details>
<summary><b>Переехать со временного <code>sslip.io</code> на свой домен</b></summary>

1. У регистратора или в Cloudflare добавь запись DNS: `* → IP_СЕРВЕРА` (и `@ → IP_СЕРВЕРА`, если домен корневой).
2. Открой `sudo serverup` → **Домен** → введи свой домен.
3. Скрипт обновит `.env`, перезапустит сервисы и выпустит один общий SSL-сертификат на все поддомены.

</details>

<details>
<summary><b>Переключить вход в админки на FaceID / TouchID (Passkeys)</b></summary>

1. Открой `sudo serverup` → **Вход по FaceID / TouchID (Passkeys)**.
2. Зайди на `https://auth.<домен>/setup`, зарегистрируй Passkey и создай OIDC-клиент `Tinyauth` с адресом `https://login.<домен>/api/oauth/callback/pocketid`.
3. Вставь `Client ID` и `Client Secret` в мастер и подтверди отключение временного пароля.

</details>

<details>
<summary><b>Подключить сайт к PostgreSQL, Valkey и RustFS S3</b></summary>

1. Создай изолированную БД: `sudo serverup` → **Создать базу данных для проекта** (строка `DATABASE_URL` сохранится в `credentials/<имя>.env`, права `600`).
2. Создай бакет S3: `sudo serverup` → **Создать S3-бакет**, затем создай отдельный ключ доступа к этому бакету в `https://s3-console.<домен>`.
3. Подключи контейнер сайта к внешней сети Docker `data-app`:
   - PostgreSQL: `data-postgres:5432`
   - Valkey: `data-valkey:6379`
   - RustFS S3: `http://rustfs:9000`

</details>

<details>
<summary><b>Бэкапы, изолированное восстановление и почта</b></summary>

- **Веб-бэкапы БД (`https://backup.<домен>`):** подключи `postgres:5432` и выбери **внешнее** облако (Cloudflare R2, Timeweb S3, B2, Google Drive, SFTP), а не локальный `s3.<домен>`.
- **Ночные шифрованные бэкапы (`backup-cli`):** `sudo serverup` → **Бэкапы и восстановление**. Обязательно скопируй `/opt/serverup/.age-identity` себе на ПК — без него архивы не расшифровать. Восстановление всегда идёт в отдельный контейнер без сети (`--network none`).
- **Почта (`mail`):** включается в **Модули** (нужен свой домен и открытый порт 25). После настройки DNS (`MX`, `SPF`, `DKIM`, `DMARC`, `PTR`) включи веб-почту через **Почта: подключить веб-почту Bulwark** (`/webmail/`).

</details>

<details>
<summary><b>Проверка здоровья, безопасный отчёт и сборка на своём ПК</b></summary>

- `sudo serverup doctor` — проверит UFW, автозапуск, цепочку `DOCKER-USER` в ядре, Reaction/Fail2Ban, Docker и каждый активный модуль.
- `sudo serverup report` — сохранит отчёт в `reports/` с правами `600` без IP, доменов, паролей и сырых логов.
- **Тяжёлые сборки:** запусти `serverup` на ПК → **Собрать проект на ПК и отправить образ на сервер** (собирается на твоём ПК и уезжает по SSH без GitHub Actions).

</details>

---

## Устройство репозитория

```text
cli/       Двуязычный интерактивный CLI (чистый Python 3, 0 внешних пакетов)
system/    4 системных скрипта ОС (ssh.sh, harden.sh, docker.sh, routes.sh)
stack/     8 модульных Docker Compose конфигов + Dockerfile и скрипты DR-бэкапов
tests/     Тесты CLI, compose, безопасности ОС и восстановления PG18/Valkey9
```

Лицензия: **[MIT](LICENSE)**
