"""Declarative catalog of server roles, single deploy engines, and 4-layer AI tools."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
from pathlib import Path
import re
import shutil


_SAFE_KEY_PREFIXES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)


def is_valid_host(value: str) -> bool:
    return bool(value and not any(c.isspace() for c in value) and not value.startswith("-") and re.fullmatch(r"[A-Za-z0-9._:-]{2,253}", value))


def normalize_domain(value: str) -> str:
    """Strip optional http(s):// scheme, trailing slash, and surrounding whitespace."""
    raw = value.strip()
    if raw.lower().startswith("https://"):
        raw = raw[8:]
    elif raw.lower().startswith("http://"):
        raw = raw[7:]
    return raw.rstrip("/").strip().lower()


def is_valid_domain(value: str) -> bool:
    return bool(value and value != "example.com" and len(value) <= 253 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}", value))


def is_temp_domain(value: str) -> bool:
    low = value.lower().strip()
    return low.endswith(".sslip.io") or low.endswith(".nip.io")


def is_opsh_cloud_domain(value: str) -> bool:
    """Return True for Openship Cloud-only *.opsh.io domains (not usable on standalone VPS)."""
    low = normalize_domain(value)
    return low == "opsh.io" or low.endswith(".opsh.io")


def is_valid_github_user(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?", value))


def is_valid_linux_user(value: str) -> bool:
    return value != "root" and bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value))


def is_valid_port(value: str) -> bool:
    return value.isdigit() and 1 <= int(value) <= 65535


def is_valid_custom_ssh_port(value: str) -> bool:
    return value.isdigit() and (int(value) == 22 or 1024 <= int(value) <= 65535)


def is_valid_folder_name(value: str, *, allow_reserved: bool = False) -> bool:
    """Validate single home folder name (no slashes, traversal, spaces, or leading dot/hyphen)."""
    name = value.strip()
    if not name or name in (".", "..") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", name):
        return False
    if not allow_reserved and name.lower() in ("server", "workspace"):
        return False
    return True


_DENYLISTED_EXTRA_PORTS = frozenset({2377, 7946, 4789, 3080, 3773, 4096, 6767, 6768, 8765, 18789})


def is_valid_extra_port_rule(value: str) -> bool:
    """Validate `[<ipv4>:]<port>/<tcp|udp>` for DOCKER_USER_EXTRA_PORTS; rejects unsafe/denylisted ports."""
    raw = value.strip()
    if not raw or any(c.isspace() for c in raw):
        return False
    bind_ip = ""
    rest = raw
    if ":" in raw:
        bind_ip, rest = raw.split(":", 1)
        try:
            parsed_ip = ipaddress.IPv4Address(bind_ip)
        except ValueError:
            return False
        if str(parsed_ip) != bind_ip or parsed_ip.is_loopback or parsed_ip.is_unspecified:
            return False
    if "/" not in rest:
        return False
    port_s, proto = rest.split("/", 1)
    if proto not in ("tcp", "udp") or not is_valid_port(port_s) or str(int(port_s)) != port_s:
        return False
    port = int(port_s)
    if port in _DENYLISTED_EXTRA_PORTS or (port == 8080 and proto == "tcp"):
        return False
    return True


def is_valid_email(value: str) -> bool:
    raw = value.strip()
    if not raw or len(raw) > 254 or ".." in raw or any(c.isspace() for c in raw):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw))


def is_valid_git_ref(value: str) -> bool:
    """Validate git branch or tag ref without option injection or path traversal."""
    ref = value.strip()
    if not ref or ref.startswith("-") or ".." in ref or "//" in ref or ref.endswith("/") or ref.endswith("."):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}", ref))


def is_valid_ssh_pubkey(value: str) -> bool:
    line = value.strip()
    if not line or "\n" in line or "\r" in line:
        return False
    parts = line.split()
    return len(parts) >= 2 and parts[0] in _SAFE_KEY_PREFIXES and bool(re.fullmatch(r"[A-Za-z0-9+/]+={0,3}", parts[1]))


def is_valid_repo_spec(value: str) -> bool:
    """Allow `owner/repo` OR `https://...` / `git@...` without option injection or traversal."""
    spec = value.strip()
    if not spec or spec.startswith("-") or any(c.isspace() for c in spec) or ".." in spec:
        return False
    if any(ch in spec for ch in (";", "&", "|", "`", "$", "<", ">", "'", '"', "\\")):
        return False
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", spec):
        return True
    if spec.startswith("https://") and re.fullmatch(r"https://[A-Za-z0-9._-]+(:[0-9]+)?/[A-Za-z0-9._/-]+", spec):
        return True
    return spec.startswith("git@") and bool(re.fullmatch(r"git@[A-Za-z0-9._-]+:[A-Za-z0-9._/-]+", spec))


def is_valid_avoid_extra(value: str) -> bool:
    if "\n" in value or "\r" in value:
        return False
    raw = value.strip()
    return (not raw) or bool(re.fullmatch(r"[A-Za-z0-9._-]+(,[A-Za-z0-9._-]+)*", raw))


def is_safe_abs_dir(path_str: str) -> bool:
    if not path_str or any(c.isspace() for c in path_str):
        return False
    p = Path(path_str)
    return p.is_absolute() and str(p) != "/" and ".." not in p.parts and not p.is_symlink()


def ip_to_sslip(ip: str, suffix: str = "sslip.io") -> str:
    return f"{ip.strip().replace('.', '-')}.{suffix}"


SERVER_ROLES: tuple[str, ...] = ("security", "web", "agents", "full")

DEPLOY_ENGINES: tuple[str, ...] = ("openship", "dokploy", "coolify", "caddy", "none")


@dataclass(frozen=True)
class EngineSpec:
    """Metadata for a mutually exclusive hosting deploy engine."""

    id: str
    title_en: str
    title_ru: str
    hint_en: str
    hint_ru: str
    min_ram_mb: int = 512
    panel_port: int = 0
    compose_profile: str = ""


ENGINE_SPECS: tuple[EngineSpec, ...] = (
    EngineSpec(
        id="openship",
        title_en="Openship (recommended default — apps, DBs, mail, backups)",
        title_ru="Openship (по умолчанию — сайты, базы, почта, бэкапы)",
        hint_en="Official self-updating dashboard with HTTPS, databases, built-in mail, backups & MCP.",
        hint_ru="Официальная панель с автообновлением: HTTPS, базы данных, почта, бэкапы и шаблоны в одном окне.",
        min_ram_mb=1500,
        panel_port=3001,
        compose_profile="",
    ),
    EngineSpec(
        id="dokploy",
        title_en="Dokploy (Docker Swarm + Traefik, 2 GB+ RAM)",
        title_ru="Dokploy (популярный PaaS с Traefik, от 2 ГБ памяти)",
        hint_en="Open-source Heroku/Vercel alternative with Git deploy, databases & app templates.",
        hint_ru="Популярная панель деплоя из Git, баз и шаблонов (порт 3000 закрыт снаружи по умолчанию).",
        min_ram_mb=1800,
        panel_port=3000,
    ),
    EngineSpec(
        id="coolify",
        title_en="Coolify (full self-hosted PaaS, 4 GB+ RAM)",
        title_ru="Coolify (мощный self-hosted PaaS, от 4 ГБ памяти)",
        hint_en="Feature-rich PaaS with preview deploys, DB backups & multi-server management.",
        hint_ru="Мощный аналог Vercel/Heroku (порт 8000 закрыт снаружи по умолчанию; лучше от 4 ГБ RAM).",
        min_ram_mb=3200,
        panel_port=8000,
    ),
    EngineSpec(
        id="caddy",
        title_en="Caddy + clean Docker (~20 MB RAM)",
        title_ru="Caddy + чистый Docker (~20 МБ памяти)",
        hint_en="Ultra-lightweight reverse proxy with auto-HTTPS for your own docker compose apps.",
        hint_ru="Сверхлёгкий прокси с авто-HTTPS для своих проектов docker compose. Идеален для 1-2 ГБ VPS.",
        min_ram_mb=512,
        panel_port=0,
        compose_profile="caddy",
    ),
    EngineSpec(
        id="none",
        title_en="Clean Docker only (no proxy or panel)",
        title_ru="Только чистый Docker (без прокси и панелей)",
        hint_en="Run your own containers without opening ports 80/443.",
        hint_ru="Только Docker и Compose для своих проектов, порты 80/443 остаются закрыты.",
        min_ram_mb=512,
        panel_port=0,
    ),
)

ENGINE_SPECS_BY_ID: dict[str, EngineSpec] = {e.id: e for e in ENGINE_SPECS}


@dataclass(frozen=True)
class ToolSpec:
    """Single registry entry for an AI agent, remote shell, 24/7 assistant, voice STT, or skill tool."""

    id: str
    layer: str  # cli | ui | assistant | skills
    binary: str
    title_en: str
    title_ru: str
    hint_en: str
    hint_ru: str
    usage_en: str
    usage_ru: str
    connect_en: tuple[str, ...] = ()
    connect_ru: tuple[str, ...] = ()
    requires_node: bool = False
    needs_private_net: bool = False
    conditional_on: str = ""
    extra_bins: tuple[str, ...] = ()
    service_cmd: tuple[str, ...] = ()
    service_port: int = 0
    tailscale_expose: bool = True
    version_cmd: tuple[str, ...] = ("--version",)


AI_TOOLS: tuple[ToolSpec, ...] = (
    # Layer 1 — CLI coding agents (exact curated 6)
    ToolSpec(
        id="claude",
        layer="cli",
        binary="claude",
        title_en="Claude Code (claude)",
        title_ru="Claude Code (claude)",
        hint_en="Anthropic coding agent (Claude Pro/Max or API).",
        hint_ru="Агент от Anthropic (подписка Claude Pro/Max или API).",
        usage_en="claude — sign in with `claude auth login` and start in any project",
        usage_ru="claude — вход: `claude auth login`, запуск в папке проекта: `claude`",
    ),
    ToolSpec(
        id="codex",
        layer="cli",
        binary="codex",
        title_en="OpenAI Codex (codex)",
        title_ru="OpenAI Codex (codex)",
        hint_en="OpenAI coding agent (ChatGPT plan or API).",
        hint_ru="Агент от OpenAI (подписка ChatGPT или API).",
        usage_en="codex — sign in with `codex login` and start Codex CLI",
        usage_ru="codex — вход: `codex login`, запуск: `codex`",
        requires_node=True,
    ),
    ToolSpec(
        id="agy",
        layer="cli",
        binary="agy",
        title_en="Antigravity CLI (agy)",
        title_ru="Antigravity CLI (agy)",
        hint_en="Google coding agent in your terminal.",
        hint_ru="Терминальный агент от Google.",
        usage_en="agy — start Antigravity CLI",
        usage_ru="agy — запустить Antigravity CLI",
    ),
    ToolSpec(
        id="opencode",
        layer="cli",
        binary="opencode",
        title_en="OpenCode (opencode)",
        title_ru="OpenCode (opencode)",
        hint_en="Open-source coding agent supporting many providers & subscriptions.",
        hint_ru="Открытый агент для разных моделей и подписок.",
        usage_en="opencode — start OpenCode in any project folder",
        usage_ru="opencode — запустить OpenCode в папке проекта",
        requires_node=True,
        service_cmd=("serve", "--hostname", "127.0.0.1", "--port", "4096"),
        service_port=4096,
    ),
    ToolSpec(
        id="omp",
        layer="cli",
        binary="omp",
        title_en="OMP / Oh My Pi (omp)",
        title_ru="OMP / Oh My Pi (omp)",
        hint_en="Fast open-source coding agent with LSP, worktrees & ACP support.",
        hint_ru="Быстрый открытый агент с LSP, изолированными ветками и поддержкой ACP.",
        usage_en="omp — start Oh My Pi in any project folder",
        usage_ru="omp — запустить Oh My Pi в папке проекта",
    ),
    ToolSpec(
        id="command-code",
        layer="cli",
        binary="cmd",
        extra_bins=("command-code",),
        title_en="Command Code (cmd)",
        title_ru="Command Code (cmd)",
        hint_en="Adaptive coding agent that learns your style & project taste.",
        hint_ru="Агент, который запоминает ваш стиль кода и предпочтения.",
        usage_en="cmd — sign in with `cmd login` and launch in any project",
        usage_ru="cmd — вход: `cmd login`, запуск в папке проекта: `cmd`",
        requires_node=True,
    ),
    # Layer 2 — 100% free & actively maintained desktop, web & mobile control shells (5 choices)
    ToolSpec(
        id="orca",
        layer="ui",
        binary="orca-ide",
        title_en="Orca (Mac, Win, Linux, iOS, Android · all 6 agents · TinyASR)",
        title_ru="Orca (Mac, Win, Linux, iOS, Android · все 6 агентов · свой голос TinyASR)",
        hint_en="Free MIT workspace: chat/terminal switch, diffs, editor, browser & bots. Uses SSH or Tailscale.",
        hint_ru="Бесплатная среда (MIT): чат/терминал, редактор, браузер, боты. Работает по SSH или через Tailscale.",
        usage_en="orca-ide serve — headless Orca server (pair with desktop & mobile over Tailscale)",
        usage_ru="orca-ide serve — сервер Orca на VPS (подключение с ПК и телефона через Tailscale)",
        connect_en=(
            "Desktop (Mac/Win/Linux): download free at https://orca.dev/download",
            "  Option A (simplest, SSH): Settings -> Remote hosts -> Add SSH host -> this VPS.",
            "  Option B (server + mobile): enable Tailscale, run `orca-ide serve service install` and `orca-ide pair --address <tailscale-IP>` -> paste Access link in Settings -> Remote hosts -> Add server.",
            "Phone (iOS/Android): install free Orca IDE from App Store / Google Play -> scan QR code from Orca.",
            "Voice (TinyASR): Settings -> Voice -> OpenAI-compatible -> URL http://127.0.0.1:8765/v1, model tinyasr-en-ru-uk (mobile inherits automatically).",
        ),
        connect_ru=(
            "Компьютер (Mac/Win/Linux): бесплатно на https://orca.dev/download",
            "  Способ 1 (проще, по SSH): Settings -> Remote hosts -> Add SSH host -> укажите этот VPS.",
            "  Способ 2 (сервер + телефон): включите Tailscale, на VPS выполните `orca-ide serve service install` и `orca-ide pair --address <IP-Tailscale>` -> вставьте ссылку в Settings -> Remote hosts -> Add server.",
            "Телефон (iOS/Android): бесплатное приложение Orca IDE в App Store / Google Play -> отсканируйте QR-код.",
            "Голос (TinyASR): Settings -> Voice -> OpenAI-compatible -> адрес http://127.0.0.1:8765/v1, модель tinyasr-en-ru-uk (подхватится и на телефоне).",
        ),
        needs_private_net=True,
        service_cmd=("serve", "--bind", "127.0.0.1", "--port", "6768", "--pairing-address", "127.0.0.1"),
        service_port=6768,
    ),
    ToolSpec(
        id="paseo",
        layer="ui",
        binary="paseo",
        title_en="Paseo (Mac, Win, Linux, iOS, Android, web · auto TinyASR)",
        title_ru="Paseo (Mac, Win, Linux, iOS, Android, веб · автонастройка TinyASR)",
        hint_en="Free VPS-native daemon with E2E encrypted relay (no Tailscale needed) & shared phone terminals.",
        hint_ru="Бесплатный серверный демон для VPS: шифрованный релей (без Tailscale) и общие терминалы на телефоне.",
        usage_en="paseo daemon pair --relay — pair phone & desktop with QR code (or `paseo daemon start`)",
        usage_ru="paseo daemon pair --relay — подключить телефон и ПК по QR-коду (без Tailscale)",
        connect_en=(
            "Phone (iOS/Android, free, no Tailscale needed): install Paseo (App Store / Google Play) -> on VPS run `paseo daemon start && paseo daemon pair --relay` -> scan QR code.",
            "Desktop (Mac/Win/Linux): download free at https://paseo.sh/download -> Settings -> Add host -> Remote SSH (`ssh://user@VPS`) or paste the pairing link.",
            "Web browser: enable 24/7 service in serverup -> open via Tailscale (`:6767`) or SSH tunnel (`http://127.0.0.1:6767`).",
            "Voice (TinyASR): auto-configured when TinyASR is installed (`http://127.0.0.1:8765/v1`, `tinyasr-en-ru-uk`) — works on PC, web & mobile.",
        ),
        connect_ru=(
            "Телефон (iOS/Android, бесплатно, без Tailscale): поставьте Paseo (App Store / Google Play) -> на VPS выполните `paseo daemon start && paseo daemon pair --relay` -> отсканируйте QR-код.",
            "Компьютер (Mac/Win/Linux): бесплатно на https://paseo.sh/download -> Settings -> Add host -> Remote SSH (`ssh://user@VPS`) или вставьте ссылку подключения.",
            "Браузер (веб): включите службу 24/7 в меню serverup -> откройте через Tailscale (`:6767`) или SSH-туннель (`http://127.0.0.1:6767`).",
            "Голос (TinyASR): если выбран TinyASR, настраивается автоматически — диктовка сразу работает на ПК, в вебе и в телефоне.",
        ),
        requires_node=True,
        needs_private_net=False,
        service_cmd=("daemon", "run"),
        service_port=6767,
    ),
    ToolSpec(
        id="cloudcli",
        layer="ui",
        binary="cloudcli",
        title_en="CloudCLI (web, mobile browser & desktop · editor + auto TinyASR)",
        title_ru="CloudCLI (веб, телефон и ПК · редактор кода + автонастройка TinyASR)",
        hint_en="Free open-source web IDE: Claude/Codex/OpenCode/Antigravity, file editor, Git & terminal for OMP/Command Code.",
        hint_ru="Бесплатная веб-IDE: Claude/Codex/OpenCode/Antigravity, редактор файлов, Git и терминал для OMP и Command Code.",
        usage_en="cloudcli — open lightweight web IDE on 127.0.0.1:3080 (via Tailscale or SSH tunnel)",
        usage_ru="cloudcli — лёгкая веб-IDE на 127.0.0.1:3080 (открывается через Tailscale или SSH-туннель)",
        connect_en=(
            "Start 24/7 on VPS: enable CloudCLI in `sudo serverup` -> AI agents -> 24/7 services (listens on 127.0.0.1:3080).",
            "Phone & PC browser: enable Tailscale Serve for CloudCLI (`https://<vps>.ts.net:3080`) or open SSH tunnel from PC (`http://127.0.0.1:3080`).",
            "Desktop companion (optional, free): https://cloudcli.ai/download -> choose Local CloudCLI.",
            "Voice (TinyASR): auto-wired when TinyASR is installed (`http://127.0.0.1:8765/v1`, `tinyasr-en-ru-uk`).",
        ),
        connect_ru=(
            "Запуск 24/7 на VPS: включите CloudCLI в `sudo serverup` -> ИИ-агенты -> Фоновые службы 24/7 (порт 127.0.0.1:3080).",
            "Телефон и ПК в браузере: включите ссылку Tailscale для CloudCLI (`https://<vps>.ts.net:3080`) или откройте SSH-туннель с ПК (`http://127.0.0.1:3080`).",
            "Приложение на ПК (по желанию, бесплатно): https://cloudcli.ai/download -> выберите Local CloudCLI.",
            "Голос (TinyASR): если выбран TinyASR, подключается автоматически (`http://127.0.0.1:8765/v1`, `tinyasr-en-ru-uk`).",
        ),
        requires_node=True,
        needs_private_net=True,
        service_cmd=(),
        service_port=3080,
    ),
    ToolSpec(
        id="t3code",
        layer="ui",
        binary="t3",
        title_en="T3 Code (Mac, Win, Linux, iOS, Android, web · cloud voice only)",
        title_ru="T3 Code (Mac, Win, Linux, iOS, Android, веб · голос только через облако)",
        hint_en="Free MIT control plane with T3 Connect (free up to 3 VPS). Does NOT support local TinyASR.",
        hint_ru="Бесплатный пульт (MIT) с T3 Connect (бесплатно до 3 VPS). Локальный TinyASR не поддерживает.",
        usage_en="t3 up — pair this VPS with T3 Connect (or `t3 status` to check connection)",
        usage_ru="t3 up — привязать сервер через T3 Connect (`t3 status` покажет статус)",
        connect_en=(
            "Pair VPS (no Tailscale, free up to 3 hosts): run `t3 up` (or `t3 connect --for you@email.com`) -> approve the printed link.",
            "Desktop (Mac/Win/Linux): download free at https://t3.codes/download -> sign in to T3 Connect (VPS appears automatically).",
            "Phone & Web: install free T3 Code (App Store / Google Play) or open https://app.t3.codes -> sign in to the same account.",
            "Voice note: supports cloud API keys only (OpenAI / xAI / OpenRouter / ElevenLabs), not local TinyASR.",
        ),
        connect_ru=(
            "Привязка VPS (без Tailscale, бесплатно до 3 серверов): на VPS выполните `t3 up` (или `t3 connect --for ваш@email`) -> подтвердите ссылку.",
            "Компьютер (Mac/Win/Linux): бесплатно на https://t3.codes/download -> войдите в T3 Connect (сервер появится сам).",
            "Телефон и веб: бесплатное приложение T3 Code (App Store / Google Play) или https://app.t3.codes -> войдите в тот же аккаунт.",
            "Голос: работают только облачные ключи (OpenAI / xAI / OpenRouter / ElevenLabs), локальный TinyASR не поддерживается.",
        ),
        needs_private_net=False,
        service_cmd=("serve", "--host", "127.0.0.1", "--port", "3773"),
        service_port=3773,
    ),
    ToolSpec(
        id="happy",
        layer="ui",
        binary="happy",
        title_en="Happy (Mac, Win, Linux, iOS, Android, web · free E2E relay)",
        title_ru="Happy (Mac, Win, Linux, iOS, Android, веб · бесплатный релей)",
        hint_en="Free MIT native mobile apps (iOS/Android) + E2E relay. Built-in voice (20 min/mo), no TinyASR.",
        hint_ru="Бесплатные мобильные приложения (MIT) и шифрованный релей. Свой голос (20 мин/мес), без TinyASR.",
        usage_en="happy claude / happy codex — launch terminal session synced to your phone via QR",
        usage_ru="happy claude / happy codex — запустить сессию и подключить телефон по QR-коду",
        connect_en=(
            "Phone (iOS / Android, free, no Tailscale needed): install Happy from App Store / Google Play.",
            "Desktop (Mac/Win/Linux, free): download at https://happy.engineering/#download (supports Claude, Codex, Antigravity, OpenCode & ACP).",
            "Start on VPS: run `happy claude` or `happy codex` -> scan QR code from your phone app (end-to-end encrypted).",
            "Voice note: uses Happy's built-in voice (20 free min/month); local TinyASR is not supported.",
        ),
        connect_ru=(
            "Телефон (iOS / Android, бесплатно, без Tailscale): поставьте Happy из App Store / Google Play.",
            "Компьютер (Mac/Win/Linux, бесплатно): скачайте на https://happy.engineering/#download (поддерживает Claude, Codex, Antigravity, OpenCode и ACP).",
            "Запуск на VPS: выполните `happy claude` или `happy codex` -> отсканируйте QR-код в приложении на телефоне.",
            "Голос: встроенный голос Happy (20 бесплатных минут в месяц), локальный TinyASR не поддерживается.",
        ),
        requires_node=True,
        needs_private_net=False,
    ),
    # Layer 3 — 24/7 autonomous assistants in messengers
    ToolSpec(
        id="hermes",
        layer="assistant",
        binary="hermes",
        title_en="Hermes Agent (24/7 assistant with memory)",
        title_ru="Hermes Agent (ассистент 24/7 с долгосрочной памятью)",
        hint_en="Telegram, WhatsApp, Discord & Slack assistant that learns reusable skills.",
        hint_ru="Работает в Telegram, WhatsApp и Discord, сам запоминает полезные навыки.",
        usage_en="hermes setup — connect models and Telegram/WhatsApp",
        usage_ru="hermes setup — подключить модели и Telegram/WhatsApp",
        needs_private_net=False,
        service_cmd=("gateway", "run"),
        service_port=0,
    ),
    ToolSpec(
        id="openclaw",
        layer="assistant",
        binary="openclaw",
        title_en="OpenClaw (24/7 messenger hub & plugins)",
        title_ru="OpenClaw (ассистент 24/7 для всех мессенджеров и плагинов)",
        hint_en="Always-on assistant gateway for Telegram, WhatsApp, Discord & schedules.",
        hint_ru="Шлюз для Telegram, WhatsApp, Discord, расписаний и готовых плагинов.",
        usage_en="openclaw onboard — link your messenger and start 24/7 gateway",
        usage_ru="openclaw onboard — привязать мессенджер и запустить ассистента 24/7",
        requires_node=True,
        needs_private_net=False,
        service_cmd=("gateway", "--bind", "loopback", "--port", "18789"),
        service_port=18789,
    ),
    # Layer 4 — Local voice STT, shared skills, rules, MCP & token optimization
    ToolSpec(
        id="tinyasr",
        layer="skills",
        binary="tinyasr-server",
        title_en="Telegram TinyASR local voice STT (EN/RU/UK, ~100 MB RAM)",
        title_ru="Голосовой ввод Telegram TinyASR на сервере (RU/EN/UK, ~100 МБ памяти)",
        hint_en="Private CPU speech-to-text on 127.0.0.1:8765 for Paseo & CloudCLI (auto) and Orca. No GPU needed.",
        hint_ru="Бесплатная локальная транскрибация без GPU на 127.0.0.1:8765 для Paseo и CloudCLI (авто) и Orca.",
        usage_en="TinyASR local STT -> http://127.0.0.1:8765/v1 (model: tinyasr-en-ru-uk, token: local)",
        usage_ru="TinyASR локальный голос -> http://127.0.0.1:8765/v1 (модель: tinyasr-en-ru-uk, ключ: local)",
        connect_en=(
            "Local OpenAI-compatible STT endpoint (loopback-only): http://127.0.0.1:8765/v1",
            "Model: tinyasr-en-ru-uk  ·  Token (if UI requires one): local  ·  Languages: EN, RU, UK.",
            "Paseo & CloudCLI pick it up automatically; in Orca select OpenAI-compatible voice and paste the URL above.",
        ),
        connect_ru=(
            "Локальный OpenAI-совместимый адрес (только внутри VPS): http://127.0.0.1:8765/v1",
            "Модель: tinyasr-en-ru-uk  ·  Ключ (если поле обязательно): local  ·  Языки: RU, EN, UK.",
            "Paseo и CloudCLI подхватывают его сами; в Orca выберите OpenAI-compatible голос и вставьте адрес выше.",
        ),
        requires_node=True,
        service_cmd=(),
        service_port=8765,
        tailscale_expose=False,
        version_cmd=(),
    ),
    ToolSpec(
        id="skillshare",
        layer="skills",
        binary="skillshare",
        title_en="Shared skills, rules & MCP sync (skillshare)",
        title_ru="Общие навыки, правила и MCP для всех агентов (skillshare)",
        hint_en="Keep one library synced across 45+ AI tools automatically.",
        hint_ru="Единая папка навыков и правил сразу для 45+ ИИ-инструментов.",
        usage_en="skillshare sync — sync skills, rules & MCP across all installed agents",
        usage_ru="skillshare sync — синхронизировать навыки, правила и MCP между агентами",
    ),
    ToolSpec(
        id="rtk",
        layer="skills",
        binary="rtk",
        title_en="Token saver for terminal logs (RTK)",
        title_ru="Экономия токенов на длинных логах (RTK)",
        hint_en="Compresses noisy git/test output by 60–90% before sending to models.",
        hint_ru="Сжимает длинный вывод git и тестов на 60–90%, снижая расход токенов.",
        usage_en="rtk init -g — connect RTK to your coding agents; `rtk gain` shows savings",
        usage_ru="rtk init -g — подключить к агентам; `rtk gain` покажет экономию",
    ),
)

AI_TOOLS_BY_ID: dict[str, ToolSpec] = {tool.id: tool for tool in AI_TOOLS}


def get_engine(engine_id: str) -> EngineSpec | None:
    return ENGINE_SPECS_BY_ID.get(engine_id)


def tools_by_layer(layer: str, *, include_conditional: bool = False) -> list[ToolSpec]:
    return [
        tool for tool in AI_TOOLS
        if tool.layer == layer and (include_conditional or not tool.conditional_on)
    ]


def get_tool(tool_id: str) -> ToolSpec | None:
    return AI_TOOLS_BY_ID.get(tool_id)


def background_tools() -> list[ToolSpec]:
    return [tool for tool in AI_TOOLS if tool.service_cmd or tool.service_port]


def resolve_tool_binary(tool: ToolSpec, user_home: Path | None = None) -> Path | None:
    candidates = [tool.binary, *tool.extra_bins]
    search_dirs: list[Path] = []
    if user_home:
        search_dirs.extend([
            user_home / ".local" / "bin",
            user_home / ".npm-global" / "bin",
            user_home / ".cargo" / "bin",
            user_home / ".hermes" / "bin",
        ])
    for name in candidates:
        for d in search_dirs:
            p = d / name
            if p.is_file() and p.stat().st_mode & 0o111:
                return p
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def tool_binary_exists(tool: ToolSpec, user_home: Path | None = None) -> bool:
    return resolve_tool_binary(tool, user_home) is not None


def detect_installed_tools(user_home: Path | None = None) -> list[str]:
    return [tool.id for tool in AI_TOOLS if tool_binary_exists(tool, user_home)]
