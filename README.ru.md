<div align="center">

# serverup

**Настраивает Linux VPS за 5 минут: защита сервера, одна панель управления проектами, ИИ-агенты — через одно понятное меню.**

[English](README.md) · Русский

[![Checks](https://github.com/cameronclass/Server/actions/workflows/check.yml/badge.svg)](https://github.com/cameronclass/Server/actions/workflows/check.yml)
![OS](https://img.shields.io/badge/OS-Ubuntu%2022%2F24%20%7C%20Debian%2012%2F13-blue)
![Deps](https://img.shields.io/badge/CLI-Python%203%20(0%20зависимостей)-2ea44f)
![License](https://img.shields.io/badge/License-MIT-gray)

</div>

---

## Быстрый старт

Зайдите на VPS под `root` (или с правами `sudo`) и выполните команду:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

Установка конкретной версии:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/v5.1.1/install.sh | sudo bash -s -- --version v5.1.1
```

Управление **несколькими серверами с Mac или Linux-ПК**:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Открыть меню позже: `sudo serverup` на сервере или `serverup` на компьютере.

---

## Как это работает

```text
┌  serverup v5.1.1
│
│  ╭─ Паспорт сервера ────────────────────────────────────────╮
│  │ ◆ Система  Ubuntu 24.04 · 6.8.0 (x86_64 · kvm)           │
│  │ ◆ CPU      2 vCPU · Intel Xeon                           │
│  │ ◆ Память   4.0 ГБ (свободно 3.4 ГБ) · Swap 2.0 ГБ        │
│  │ ◆ Диск     40 ГБ (свободно 34 ГБ · занято 15%)           │
│  │ ◆ Сеть     IPv4 203.0.113.10 · IPv6 нет                  │
│  ╰──────────────────────────────────────────────────────────╯
│
◇  Что настраиваем на этом сервере?
│  ❯ 1. Только базовая защита
│         Вход по SSH-ключу, свой пользователь, фаервол, своп. Без лишних программ.
│    2. Сайты и проекты
│         Защита, красивый терминал, ~/Server и папка проектов, одна панель управления.
│    3. Сервер для ИИ-агентов
│         Защита, терминал, проекты и ~/Workspace, агенты, пульты с телефона и защита памяти.
│    4. Всё вместе (панель хостинга + ИИ-агенты)
│         Защита, терминал, все папки, одна панель для проектов и среда для ИИ-агентов.
```

1. **Язык, паспорт сервера и проверка до старта.** Мастер показывает железо и заранее ищет уже запущенные сервисы (занятые порты, `nginx`/`apache2`/`caddy`, Docker-контейнеры, `firewalld`/`nftables`, нестандартный SSH, Btrfs/LXC). При конфликте сначала спрашивает вас.
2. **Цель сервера.** Можно остановиться на защите или добавить панель для проектов, ИИ-агентов либо всё вместе.
3. **Гибкий SSH и фаервол.** 4 способа входа (ключи GitHub, создание ключа за 30 секунд, Tailscale SSH, усиленный пароль), смена порта SSH с проверкой входа во втором окне, фаервол `UFW + DOCKER-USER` и `Fail2Ban` по умолчанию (или `CrowdSec` по выбору).
4. **Одна панель вместо десятка ручных контейнеров.** Вы выбираете ОДНУ платформу (**Openship** по умолчанию, **Dokploy**, **Coolify**, **Caddy** или **Чистый Docker**). Базы данных, бэкапы, почта, мониторинг, S3 и шаблоны приложений ставятся внутри выбранной панели.
5. **Порядок в папках.** Код программы живёт в `/opt/serverup`, настройки и доступы в `~/Server`, репозитории в `~/Github` (или `~/Gitlab` / `~/Projects` / своей папке), общие навыки агентов в `~/Workspace`.

---

## Платформы для проектов (выберите одну)

| Платформа | Для чего подходит | Память | Как работает в `serverup` |
|---|---|---|---|
| **Openship** *(по умолчанию)* | Сайты, базы, встроенная почта, бэкапы и MCP в одном окне | ~350 МБ | Ставится через официальный установщик (`get.openship.io`), сама обновляется (`openship update`), даёт бесплатный HTTPS на `<IP>.sslip.io` или ваш домен |
| **Dokploy** | Популярный PaaS с Traefik | ~450 МБ | Официальный установщик; Docker Swarm привязан к `127.0.0.1`; панель `:3000` закрыта снаружи по умолчанию |
| **Coolify** | Мощный self-hosted PaaS (от 4 ГБ RAM) | ~1.2 ГБ | Официальный установщик + отдельный `coolify-ssh` (вход `root` остаётся закрыт); порт `:8000` закрыт снаружи |
| **Caddy + Docker** | Небольшие VPS 1–2 ГБ и свои `docker compose` | ~20 МБ | Минимальный `compose.yml` (`stack/caddy.yml`) с авто-HTTPS (`~/Server/caddy/sites/*.caddy`) |
| **Чистый Docker** | Только свои контейнеры без веб-панелей | ~150 МБ | Защита ОС + Docker и Compose; порты `80` и `443` остаются закрыты |

- **Нет своего домена?** Бесплатные поддомены `*.opsh.io` работают только в облаке Openship Cloud. На автономном VPS `serverup` сразу предлагает бесплатный HTTPS-адрес `<IP>.sslip.io` (с автопереключением на `<IP>.nip.io` при лимите Let's Encrypt). Панель открывается в браузере сразу, а свой домен подключите в любой момент в меню **Панель управления проектами -> Сменить домен Openship**.
- **Встроенная почта Openship.** Когда решите поднять почту внутри Openship, откройте почтовые порты (`25/465/587/993/4190`) одной кнопкой в **Настройки -> Безопасность и SSH**.
- **Смена платформы без потери данных.** Пункт **Сменить платформу хостинга** останавливает старую платформу, сохраняет все тома Docker, проверяет свободные порты и сам откатывается при ошибке.
- **Tailscale только по желанию.** Обычный HTTPS работает без него. Если подключите Tailscale в разделе **Добавить или убрать возможности -> Tailscale**, сможете одной кнопкой открывать приватные HTTPS-ссылки `*.ts.net` (`tailscale serve`) на локальные панели и ИИ-службы.

---

## Среда для ИИ-агентов и терминал

| Слой | Инструменты | Зачем нужны |
|---|---|---|
| **Агенты в терминале** | Claude Code, OpenAI Codex, Antigravity CLI (`agy`), OpenCode, [OMP](https://github.com/can1357/oh-my-pi), [Command Code](https://commandcode.ai) | Пишут и правят код прямо на сервере |
| **Оболочки для ПК и телефона** | [Orca](https://github.com/stablyai/orca), [Paseo](https://github.com/getpaseo/paseo), [CloudCLI](https://github.com/siteboon/claudecodeui), [T3 Code](https://github.com/pingdotgg/t3code), [Happy](https://github.com/slopus/happy) | 100% бесплатные открытые приложения для Mac, Windows, Linux, iOS, Android и веба + инструкции подключения |
| **Свой голос на сервере** | [Telegram TinyASR](https://github.com/dkaraush/tinyasr) (`127.0.0.1:8765`) | Бесплатная локальная транскрибация (RU/EN/UK, ~100 МБ памяти) — автоподключение в Paseo и CloudCLI, готово для Orca |
| **Ассистенты 24/7** | [Hermes Agent](https://github.com/NousResearch/hermes-agent), [OpenClaw](https://openclaw.ai) | Круглосуточный помощник в Telegram, WhatsApp, Discord и Slack |
| **Навыки и экономия** | [skillshare](https://github.com/runkids/skillshare), [RTK](https://github.com/rtk-ai/rtk), `~/Workspace` | Общие скиллы для 45+ агентов и сжатие логов на 60–90% |

- Ставит Node.js 22 LTS, `uv`, GitHub CLI (`gh`), `jq` и `ripgrep`.
- Автоматически ограничивает память через `systemd` и `earlyoom`, оставляя ~500 МБ системе и SSH.
- По желанию ставит чистый терминал `zsh` + `Starship` (~15 МБ) с проверкой шрифта и опциональным Паспортом сервера при входе по SSH.

---

## Управление с ПК и ежедневная работа

- **С компьютера (`serverup`):** настройка нового VPS по локальному ключу `~/.ssh/id_ed25519` (GitHub не нужен), ключам GitHub или паролю; добавление уже настроенного сервера; удалённые `status`, `doctor`, `update`, SSH-туннель к локальной панели (`ssh -N -L`), сборка и отправка Docker-образа.
- **Безопасность после установки (`sudo serverup` -> Настройки -> Безопасность и SSH):** переключение `Fail2Ban` ↔ `CrowdSec`, безопасная смена порта SSH с перепривязкой Openship/Coolify, включение почтовых портов, переключение приветствия MOTD.
- **Обновление:** `sudo serverup update` (или `serverup update --to v5.1.1`) обновляет код на VPS и ПК, не трогая `~/Server`, ваши проекты и `~/Workspace`.

---

## Структура репозитория

```text
cli/             Двуязычный CLI без сторонних зависимостей (preflight, engines, tailscale, security, agents, remote)
system/          Системные скрипты (ssh.sh, harden.sh, docker.sh, engines.sh, shell.sh, agents.sh)
stack/caddy.yml  Минимальный стек Caddy (используется только для варианта «Caddy + Docker»)
tests/           Тесты CLI, pre-flight, Tailscale, Compose и защиты ОС
ADR.md           Журнал архитектурных решений
CHANGELOG.md     История версий
CONTRIBUTING.md  Правила участия и запуска проверок
```

Лицензия: **[MIT](LICENSE)**
