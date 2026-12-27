"""State, presets, .env management, secret generation, and validators."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
from typing import Iterable

REPO_ROOT = Path(os.environ.get("SERVERUP_HOME") or Path(__file__).resolve().parents[1]).resolve()
USER_CONFIG_DIR = Path(os.environ.get("SERVERUP_CONFIG_DIR") or (Path.home() / ".config" / "serverup"))
USER_CONFIG_FILE = USER_CONFIG_DIR / "config.json"

PRESETS: dict[str, list[str]] = {
    "base": [],
    "lite": ["openship", "sso", "postgres", "valkey", "whodb", "monitoring"],
    "app": ["openship", "sso", "postgres", "valkey", "whodb", "databasus", "rustfs", "monitoring"],
    "full": ["openship", "sso", "postgres", "valkey", "whodb", "databasus", "rustfs", "monitoring", "mail", "backup-cli"],
}

ALL_MODULES: list[tuple[str, str, str]] = [
    ("openship", "Openship (Git/Docker PaaS + Auto-SSL)", "Openship (панель деплоя + авто-SSL)"),
    ("sso", "Tinyauth (shared admin login gate)", "Tinyauth (общая дверь для админок)"),
    ("passkeys", "Pocket ID (FaceID / TouchID Passkeys)", "Pocket ID (вход по FaceID / TouchID)"),
    ("postgres", "PostgreSQL 18 (shared database)", "PostgreSQL 18 (общая база данных)"),
    ("valkey", "Valkey 9 (Redis-compatible cache)", "Valkey 9 (кэш, замена Redis)"),
    ("whodb", "WhoDB (web UI for PG18 & Valkey)", "WhoDB (веб-админка БД и кэша)"),
    ("databasus", "Databasus (DB backup UI)", "Databasus (веб-бэкапы БД)"),
    ("rustfs", "RustFS (S3 object storage + console)", "RustFS (S3-хранилище и консоль)"),
    ("monitoring", "Beszel + Dozzle + Cup (metrics & logs)", "Beszel + Dozzle + Cup (метрики и логи)"),
    ("beszel-agent", "Beszel Host Agent", "Агент метрик хоста Beszel"),
    ("mail", "Stalwart Mail + Bulwark webmail", "Почта Stalwart + веб-почта Bulwark"),
    ("backup-cli", "Encrypted nightly backups (age + S3/SSH)", "Ночные шифрованные бэкапы (age + S3/SSH)"),
    ("wg-easy", "WireGuard VPN (wg-easy)", "WireGuard VPN (wg-easy)"),
    ("proxy", "GOST v3 proxy (SOCKS5 + HTTP)", "GOST v3 прокси (SOCKS5 + HTTP)"),
]

SECRET_SPECS: list[tuple[str, str]] = [
    ("OPENSHIP_POSTGRES_PASSWORD", "hex16"),
    ("OPENSHIP_BETTER_AUTH_SECRET", "hex32"),
    ("OPENSHIP_INTERNAL_TOKEN", "hex32"),
    ("POCKET_ID_ENCRYPTION_KEY", "b6432"),
    ("POSTGRES_PASSWORD", "hex16"),
    ("VALKEY_PASSWORD", "hex16"),
    ("WHODB_ENCRYPTION_KEY", "hex32"),
    ("RUSTFS_ACCESS_KEY", "hex8"),
    ("RUSTFS_SECRET_KEY", "hex16"),
    ("PROXY_PASSWORD", "hex16"),
]


# ------------------------------------------------------------------------------
# Validators
# ------------------------------------------------------------------------------

def is_valid_host(value: str) -> bool:
    if not value or any(c.isspace() for c in value) or value.startswith("-"):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9._:-]{2,253}", value))


def is_valid_domain(value: str) -> bool:
    if not value or value == "example.com" or len(value) > 253:
        return False
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}", value))


def is_temp_domain(value: str) -> bool:
    low = value.lower().strip()
    return low.endswith(".sslip.io") or low.endswith(".nip.io")


def is_valid_github_user(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?", value))


def is_valid_linux_user(value: str) -> bool:
    return value != "root" and bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value))


def is_valid_port(value: str) -> bool:
    return value.isdigit() and 1 <= int(value) <= 65535


def is_valid_pg_ident(value: str) -> bool:
    return 1 <= len(value) <= 63 and bool(re.fullmatch(r"[a-z_][a-z0-9_]*", value))


def is_valid_bucket(value: str) -> bool:
    if not (3 <= len(value) <= 63) or ".." in value:
        return False
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", value):
        return False
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", value))


def ip_to_sslip(ip: str, suffix: str = "sslip.io") -> str:
    return f"{ip.strip().replace('.', '-')}.{suffix}"


def detect_ram_mb(meminfo_path: Path = Path("/proc/meminfo")) -> int:
    if not meminfo_path.is_file():
        return 0
    for line in meminfo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) // 1024
    return 0


# ------------------------------------------------------------------------------
# User local config (~/.config/serverup/config.json)
# ------------------------------------------------------------------------------

def load_user_config(config_file: Path = USER_CONFIG_FILE) -> dict:
    if not config_file.is_file():
        return {"lang": None, "github_user": "", "default_admin": "admin", "servers": []}
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except Exception:
        return {"lang": None, "github_user": "", "default_admin": "admin", "servers": []}
    data.setdefault("lang", None)
    data.setdefault("github_user", "")
    data.setdefault("default_admin", "admin")
    data.setdefault("servers", [])
    return data


def save_user_config(data: dict, config_file: Path = USER_CONFIG_FILE) -> None:
    config_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(config_file.parent, 0o700)
    tmp = config_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(config_file)


def upsert_server(
    data: dict,
    *,
    name: str,
    host: str,
    user: str,
    port: int,
    domain: str = "",
    preset: str = "",
) -> dict:
    servers = [s for s in data.get("servers", []) if s.get("name") != name and s.get("host") != host]
    servers.insert(0, {
        "name": name,
        "host": host,
        "user": user,
        "port": int(port),
        "domain": domain,
        "preset": preset,
    })
    data["servers"] = servers
    return data


# ------------------------------------------------------------------------------
# Server .env helpers
# ------------------------------------------------------------------------------

def _strip_quotes(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def read_env(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = _strip_quotes(v)
    return values


def _format_env_value(val: str) -> str:
    # Single-quote values containing `$` (like bcrypt hashes) so Compose keeps literal `$`.
    if "$" in val or " " in val:
        escaped = val.replace("'", "")
        return f"'{escaped}'"
    return val


def set_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={_format_env_value(remaining.pop(key))}")
                continue
        out.append(line)
    for key, val in remaining.items():
        out.append(f"{key}={_format_env_value(val)}")
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(env_path)


def ensure_env_file(repo_root: Path = REPO_ROOT) -> Path:
    env_path = repo_root / ".env"
    example = repo_root / ".env.example"
    if not env_path.is_file() and example.is_file():
        env_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(env_path, 0o600)
    elif env_path.is_file() and example.is_file():
        cur_lines = env_path.read_text(encoding="utf-8").splitlines()
        existing = {l.split("=", 1)[0].strip() for l in cur_lines if "=" in l and not l.lstrip().startswith("#")}
        added = [
            l for l in example.read_text(encoding="utf-8").splitlines()
            if "=" in l and not l.lstrip().startswith("#") and l.split("=", 1)[0].strip() not in existing
        ]
        if added:
            env_path.write_text("\n".join(cur_lines + [""] + added) + "\n", encoding="utf-8")
            os.chmod(env_path, 0o600)
    return env_path


def _gen_secret(mode: str) -> str:
    if mode == "hex8":
        return secrets.token_hex(8)
    if mode == "hex16":
        return secrets.token_hex(16)
    if mode == "hex32":
        return secrets.token_hex(32)
    if mode == "b6432":
        return base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    return secrets.token_hex(24)


def ensure_secrets(env_path: Path) -> None:
    cur = read_env(env_path)
    updates: dict[str, str] = {}
    for key, mode in SECRET_SPECS:
        val = cur.get(key, "")
        if not val or val.startswith("CHANGE_"):
            updates[key] = _gen_secret(mode)
    if updates:
        set_env_vars(env_path, updates)


def normalize_profiles(profiles: Iterable[str]) -> list[str]:
    known = {m[0] for m in ALL_MODULES}
    out: list[str] = []
    for item in profiles:
        p = item.strip()
        if p and p in known and p not in out:
            out.append(p)
    # If passkeys is selected, sso (Tinyauth) must also be active.
    if "passkeys" in out and "sso" not in out:
        out.append("sso")
    return out


def active_profiles(env_path: Path) -> list[str]:
    raw = read_env(env_path).get("COMPOSE_PROFILES", "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def generate_readable_password(length: int = 20) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    chars = [secrets.choice(alphabet) for _ in range(length)]
    return "-".join("".join(chars[i:i + 5]) for i in range(0, length, 5))


def hash_bcrypt_user(username: str, password: str) -> str:
    """Return `user:$2y$...` bcrypt line using htpasswd (apache2-utils) or tinyauth container."""
    htpasswd = shutil.which("htpasswd")
    if htpasswd:
        res = subprocess.run(
            [htpasswd, "-nbB", "-C", "10", username, password],
            capture_output=True, text=True, check=True, timeout=15,
        )
        return res.stdout.strip()
    docker = shutil.which("docker")
    if docker:
        res = subprocess.run(
            [docker, "run", "--rm", "--network", "none", "ghcr.io/tinyauthapp/tinyauth:v5.2.0",
             "user", "create", "--username", username, "--password", password],
            capture_output=True, text=True, check=True, timeout=60,
        )
        for line in res.stdout.splitlines():
            if line.startswith(f"{username}:$2"):
                return line.strip()
    raise RuntimeError("Neither htpasswd (apache2-utils) nor docker is available to hash Tinyauth password.")


def ensure_tinyauth_password(repo_root: Path = REPO_ROOT) -> tuple[str, str] | None:
    """Create an auto-generated Tinyauth password if SSO is active and no auth exists yet.
    Returns (username, plaintext_password) if credentials file is present, else None.
    """
    env_path = ensure_env_file(repo_root)
    env = read_env(env_path)
    profiles = active_profiles(env_path)
    if "sso" not in profiles:
        return None
    if env.get("TINYAUTH_POCKETID_CLIENT_ID"):
        return None

    cred_dir = repo_root / "credentials"
    cred_file = cred_dir / "admin-panel.env"

    if env.get("TINYAUTH_USERS"):
        if cred_file.is_file():
            creds = read_env(cred_file)
            if creds.get("ADMIN_USER") and creds.get("ADMIN_PASSWORD"):
                return creds["ADMIN_USER"], creds["ADMIN_PASSWORD"]
        return None

    username = "admin"
    password = generate_readable_password(20)
    hashed = hash_bcrypt_user(username, password)

    cred_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cred_dir, 0o700)
    cred_file.write_text(f"ADMIN_USER={username}\nADMIN_PASSWORD={password}\n", encoding="utf-8")
    os.chmod(cred_file, 0o600)
    set_env_vars(env_path, {"TINYAUTH_USERS": hashed})
    return username, password


def read_admin_credentials(repo_root: Path = REPO_ROOT) -> tuple[str, str] | None:
    cred_file = repo_root / "credentials" / "admin-panel.env"
    if not cred_file.is_file():
        return None
    creds = read_env(cred_file)
    if creds.get("ADMIN_USER") and creds.get("ADMIN_PASSWORD"):
        return creds["ADMIN_USER"], creds["ADMIN_PASSWORD"]
    return None
