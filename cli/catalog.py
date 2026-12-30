"""Declarative catalog of server roles, web presets/modules, and extensible 4-layer AI tools."""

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


def is_valid_domain(value: str) -> bool:
    return bool(value and value != "example.com" and len(value) <= 253 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}", value))


def is_temp_domain(value: str) -> bool:
    low = value.lower().strip()
    return low.endswith(".sslip.io") or low.endswith(".nip.io")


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


_DENYLISTED_EXTRA_PORTS = frozenset({2377, 7946, 4789, 3773, 4096, 18789})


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


def is_valid_pg_ident(value: str) -> bool:
    return 1 <= len(value) <= 63 and bool(re.fullmatch(r"[a-z_][a-z0-9_]*", value))


def is_valid_bucket(value: str) -> bool:
    if not (3 <= len(value) <= 63) or ".." in value or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", value):
        return False
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", value))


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

DEPLOY_ENGINES: tuple[str, ...] = ("openship", "caddy", "dokploy", "coolify", "none")


@dataclass(frozen=True)
class EngineSpec:
    """Metadata for a mutually exclusive website deploy engine."""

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
        title_en="Openship (recommended default)",
        title_ru="Openship (по умолчанию, рекомендую)",
        hint_en="Web dashboard + automatic HTTPS + works with all optional serverup panels.",
        hint_ru="Удобная панель деплоя с HTTPS, работает со всеми доп. модулями serverup.",
        min_ram_mb=1500,
        panel_port=3001,
        compose_profile="openship",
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
        id="dokploy",
        title_en="Dokploy (Docker Swarm + Traefik, 2 GB+ RAM)",
        title_ru="Dokploy (популярный PaaS с Traefik, от 2 ГБ памяти)",
        hint_en="Open-source Heroku/Vercel alternative with Git deploy, databases & templates.",
        hint_ru="Популярная панель деплоя из Git с готовыми шаблонами (порт 3000 закрыт снаружи по умолчанию).",
        min_ram_mb=1800,
        panel_port=3000,
    ),
    EngineSpec(
        id="coolify",
        title_en="Coolify (full self-hosted PaaS, 4 GB+ RAM)",
        title_ru="Coolify (мощный self-hosted PaaS, от 4 ГБ памяти)",
        hint_en="Feature-rich platform with preview deploys, DB backups & multi-server support.",
        hint_ru="Мощный аналог Vercel/Heroku (порт 8000 закрыт снаружи по умолчанию; лучше от 4 ГБ RAM).",
        min_ram_mb=3200,
        panel_port=8000,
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

WEB_PRESETS: dict[str, list[str]] = {
    "lean": ["openship"],
    "standard": ["openship", "sso", "postgres", "valkey", "whodb", "databasus", "rustfs", "monitoring"],
    "lite": ["openship", "sso", "postgres", "valkey", "whodb", "monitoring"],
    "maximum": ["openship", "sso", "postgres", "valkey", "whodb", "databasus", "rustfs", "monitoring", "mail", "backup-cli"],
    "docker-only": [],
}

PRESET_ALIASES: dict[str, str] = {
    "app": "standard",
    "base": "docker-only",
    "full": "maximum",
}

# Backward-compatible preset map (includes canonical v4 names + legacy v3 CLI aliases)
PRESETS: dict[str, list[str]] = {
    **WEB_PRESETS,
    **{alias: list(WEB_PRESETS[target]) for alias, target in PRESET_ALIASES.items()},
}

DOMAIN_REQUIRED_PROFILES: frozenset[str] = frozenset({
    "openship", "caddy", "sso", "passkeys", "whodb", "databasus", "rustfs", "monitoring", "beszel", "dozzle", "cup", "mail",
})

TINYAUTH_PROTECTED_PROFILES: frozenset[str] = frozenset({
    "whodb", "databasus", "rustfs", "monitoring", "beszel", "dozzle", "cup", "wg-easy",
})

# Benefit-first labels: plain purpose first, tool name in parentheses.
ALL_MODULES: list[tuple[str, str, str]] = [
    ("openship", "Deploy websites & apps with HTTPS (Openship)", "Запуск сайтов и приложений с HTTPS (Openship)"),
    ("caddy", "Ultra-light HTTPS reverse proxy (Caddy)", "Лёгкий HTTPS-прокси для Docker (Caddy)"),
    ("sso", "Shared password lock for admin panels (Tinyauth)", "Общий пароль на все админки (Tinyauth)"),
    ("passkeys", "Sign in with FaceID / TouchID (Pocket ID)", "Вход по FaceID / TouchID (Pocket ID)"),
    ("postgres", "Shared database (PostgreSQL 18)", "База данных для проектов (PostgreSQL 18)"),
    ("valkey", "Fast in-memory cache (Valkey 9)", "Быстрый кэш в памяти (Valkey 9)"),
    ("whodb", "View & edit databases in browser (WhoDB)", "Просмотр баз данных в браузере (WhoDB)"),
    ("databasus", "Scheduled database backups in browser (Databasus)", "Резервные копии баз в браузере (Databasus)"),
    ("rustfs", "File & image storage S3 (RustFS)", "Хранилище файлов и картинок S3 (RustFS)"),
    ("monitoring", "All monitoring tools (Beszel, Dozzle, Cup)", "Весь мониторинг разом (Beszel, Dozzle, Cup)"),
    ("beszel", "Server CPU/RAM charts only (Beszel)", "Только графики нагрузки (Beszel)"),
    ("dozzle", "Live container logs only (Dozzle)", "Только живые логи контейнеров (Dozzle)"),
    ("cup", "Docker image update checker (Cup)", "Проверка обновлений контейнеров (Cup)"),
    ("beszel-agent", "Host metrics collector (Beszel Agent)", "Сбор метрик сервера (Beszel Agent)"),
    ("mail", "Your own email on your domain (Stalwart, Bulwark)", "Своя почта на вашем домене (Stalwart, Bulwark)"),
    ("backup-cli", "Nightly encrypted offsite backups (age)", "Ночные шифрованные бэкапы (age)"),
    ("wg-easy", "Personal WireGuard VPN (wg-easy)", "Личный VPN WireGuard (wg-easy)"),
    ("proxy", "Private SOCKS5 / HTTP proxy (GOST v3)", "Личный прокси SOCKS5 / HTTP (GOST v3)"),
]


@dataclass(frozen=True)
class ToolSpec:
    """Single registry entry for an AI agent, remote UI, 24/7 assistant, or skill tool."""

    id: str
    layer: str  # cli | ui | assistant | skills
    binary: str
    title_en: str
    title_ru: str
    hint_en: str
    hint_ru: str
    usage_en: str
    usage_ru: str
    requires_node: bool = False
    needs_private_net: bool = False
    conditional_on: str = ""
    extra_bins: tuple[str, ...] = ()
    service_cmd: tuple[str, ...] = ()
    service_port: int = 0
    version_cmd: tuple[str, ...] = ("--version",)


AI_TOOLS: tuple[ToolSpec, ...] = (
    # Layer 1 — CLI coding agents
    ToolSpec(
        id="claude",
        layer="cli",
        binary="claude",
        title_en="Claude Code (claude)",
        title_ru="Claude Code (claude)",
        hint_en="Anthropic coding agent in your terminal.",
        hint_ru="Агент для кода от Anthropic прямо в терминале.",
        usage_en="claude — start Claude Code in any project folder",
        usage_ru="claude — запустить Claude Code в папке проекта",
    ),
    ToolSpec(
        id="codex",
        layer="cli",
        binary="codex",
        title_en="OpenAI Codex (codex)",
        title_ru="OpenAI Codex (codex)",
        hint_en="OpenAI coding agent using your ChatGPT plan or API.",
        hint_ru="Агент OpenAI по подписке ChatGPT или API.",
        usage_en="codex — start Codex CLI",
        usage_ru="codex — запустить Codex",
        requires_node=True,
    ),
    ToolSpec(
        id="opencode",
        layer="cli",
        binary="opencode",
        title_en="OpenCode (opencode)",
        title_ru="OpenCode (opencode)",
        hint_en="Open-source agent for any model + built-in phone/web access.",
        hint_ru="Открытый агент под любые модели + встроенный веб-доступ.",
        usage_en="opencode (or `opencode pair --remote` for browser/phone)",
        usage_ru="opencode (или `opencode pair --remote` для браузера/телефона)",
        requires_node=True,
        service_cmd=("serve", "--hostname", "127.0.0.1", "--port", "4096"),
        service_port=4096,
    ),
    ToolSpec(
        id="agy",
        layer="cli",
        binary="agy",
        title_en="Antigravity CLI (agy)",
        title_ru="Antigravity CLI (agy)",
        hint_en="Google terminal coding agent (replaces Gemini CLI).",
        hint_ru="Терминальный агент от Google (пришёл на смену Gemini CLI).",
        usage_en="agy — start Antigravity CLI",
        usage_ru="agy — запустить Antigravity CLI",
    ),
    ToolSpec(
        id="agy-swap",
        layer="cli",
        binary="agy-swap",
        title_en="Account switcher for agy (agy-swap)",
        title_ru="Переключатель аккаунтов для agy (agy-swap)",
        hint_en="Track quotas and switch Google accounts in one terminal.",
        hint_ru="Показывает квоты и переключает аккаунты Google в одном окне.",
        usage_en="agy-swap — switch Antigravity accounts & view quotas",
        usage_ru="agy-swap — переключить аккаунт Antigravity и проверить квоты",
        conditional_on="agy",
    ),
    # Layer 2 — Mobile / desktop / web control planes
    ToolSpec(
        id="t3code",
        layer="ui",
        binary="t3",
        title_en="T3 Code (Mac, Windows, iOS, Android & web)",
        title_ru="T3 Code (приложение на Mac, Windows, iPhone, Android и веб)",
        hint_en="Control Claude, Codex & OpenCode from phone or desktop with Git diffs.",
        hint_ru="Управляйте Claude, Codex и OpenCode с телефона или компьютера.",
        usage_en="t3 — start T3 Code server (connect via Tailscale or T3 Connect)",
        usage_ru="t3 — запустить сервер T3 Code (подключение через Tailscale или T3 Connect)",
        needs_private_net=True,
        service_cmd=("serve", "--host", "127.0.0.1", "--port", "3773"),
        service_port=3773,
    ),
    ToolSpec(
        id="happy",
        layer="ui",
        binary="happy",
        title_en="Happy Coder (lightweight phone alerts)",
        title_ru="Happy Coder (лёгкий пульт с уведомлениями на телефон)",
        hint_en="Approve agent steps from your phone over an encrypted relay.",
        hint_ru="Подтверждайте шаги Claude и Codex с телефона через шифрованный канал.",
        usage_en="happy — launch Claude/Codex with phone notifications",
        usage_ru="happy — запустить Claude/Codex с уведомлениями на телефон",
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
        needs_private_net=True,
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
        needs_private_net=True,
        service_cmd=("gateway", "--bind", "loopback", "--port", "18789"),
        service_port=18789,
    ),
    # Layer 4 — Shared skills, rules, MCP & token optimization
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


def resolve_preset_name(name: str) -> str:
    return PRESET_ALIASES.get(name, name)


def resolve_preset_profiles(preset: str, deploy_engine: str = "openship") -> list[str]:
    """Resolve preset profile list adapted to the chosen deploy engine (openship/caddy/dokploy/coolify/none)."""
    canon = resolve_preset_name(preset)
    base = list(PRESETS.get(canon, []))
    out = [p for p in base if p not in ("openship", "caddy")]
    if deploy_engine == "openship" and canon != "docker-only":
        out.insert(0, "openship")
    elif deploy_engine == "caddy" and canon != "docker-only":
        out.insert(0, "caddy")
    elif deploy_engine in ("dokploy", "coolify", "none"):
        out = [p for p in out if p not in ("sso", "passkeys")]
    return list(dict.fromkeys(out))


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
    return [tool for tool in AI_TOOLS if tool.service_cmd]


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
