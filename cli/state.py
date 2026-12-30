"""State, data-dir separation, RAM guardrails math, .env management & secrets."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Iterable

_STATE_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _STATE_REPO_ROOT not in sys.path:
    sys.path.insert(0, _STATE_REPO_ROOT)

try:
    import pwd
except ImportError:
    pwd = None

from cli.catalog import (
    ALL_MODULES,
    DEPLOY_ENGINES,
    DOMAIN_REQUIRED_PROFILES,
    PRESETS,
    PRESET_ALIASES,
    SERVER_ROLES,
    TINYAUTH_PROTECTED_PROFILES,
    WEB_PRESETS,
    ip_to_sslip,
    is_safe_abs_dir,
    is_temp_domain,
    is_valid_avoid_extra,
    is_valid_bucket,
    is_valid_custom_ssh_port,
    is_valid_domain,
    is_valid_extra_port_rule,
    is_valid_folder_name,
    is_valid_git_ref,
    is_valid_github_user,
    is_valid_host,
    is_valid_linux_user,
    is_valid_pg_ident,
    is_valid_port,
    is_valid_repo_spec,
    is_valid_ssh_pubkey,
    resolve_preset_name,
    resolve_preset_profiles,
)

__all__ = [
    "ALL_MODULES", "DEPLOY_ENGINES", "DOMAIN_REQUIRED_PROFILES", "PRESETS", "PRESET_ALIASES", "SERVER_ROLES",
    "TINYAUTH_PROTECTED_PROFILES", "WEB_PRESETS", "REPO_ROOT", "SERVER_CONF_PATH", "USER_CONFIG_DIR", "USER_CONFIG_FILE",
    "SECRET_SPECS", "ip_to_sslip", "is_safe_abs_dir", "is_temp_domain", "is_valid_avoid_extra",
    "is_valid_bucket", "is_valid_custom_ssh_port", "is_valid_domain", "is_valid_extra_port_rule", "is_valid_folder_name",
    "is_valid_git_ref", "is_valid_github_user", "is_valid_host",
    "is_valid_linux_user", "is_valid_pg_ident", "is_valid_port", "is_valid_repo_spec",
    "is_valid_ssh_pubkey", "resolve_preset_name", "resolve_preset_profiles",
]

REPO_ROOT = Path(os.environ.get("SERVERUP_HOME") or Path(__file__).resolve().parents[1]).resolve()
SERVER_CONF_PATH = Path(os.environ.get("SERVERUP_CONF_FILE") or "/etc/serverup/server.conf")
USER_CONFIG_DIR = Path(os.environ.get("SERVERUP_CONFIG_DIR") or (Path.home() / ".config" / "serverup"))
USER_CONFIG_FILE = USER_CONFIG_DIR / "config.json"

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


def _read_meminfo_kb(field: str, meminfo_path: Path = Path("/proc/meminfo")) -> int:
    if not meminfo_path.is_file():
        return 0
    for line in meminfo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith(field):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) // 1024
    return 0


def detect_ram_mb(meminfo_path: Path = Path("/proc/meminfo")) -> int:
    return _read_meminfo_kb("MemTotal:", meminfo_path)


def detect_swap_mb(meminfo_path: Path = Path("/proc/meminfo")) -> int:
    return _read_meminfo_kb("SwapTotal:", meminfo_path)


def compute_ram_guardrails(
    ram_mb: int,
    swap_mb: int,
    cpu_count: int = 1,
    avoid_extra: str = "",
) -> dict[str, int | str]:
    """Single source of truth for systemd user-slice + earlyoom guardrails."""
    ram = max(512, int(ram_mb))
    swap = max(0, int(swap_mb))
    cpus = max(1, int(cpu_count))

    reserve_mb = 512 if ram >= 1800 else max(256, ram // 4)
    mem_max_mb = max(512, ram - reserve_mb)
    mem_high_mb = max(384, int(mem_max_mb * 0.90))
    swap_max_mb = max(0, int(swap * 0.90))
    cpu_quota_pct = max(90, cpus * 90)

    avoid_items = ["systemd", "systemd-journal", "sshd", "init", "earlyoom", "dockerd", "containerd"]
    cleaned_extra = avoid_extra.strip()
    if cleaned_extra and is_valid_avoid_extra(avoid_extra):
        for item in cleaned_extra.split(","):
            if item and item not in avoid_items:
                avoid_items.append(item)

    prefer_re = "^(node|npm|cargo|rustc|go|vite|esbuild|webpack|pytest|python3|agy|codex|claude|opencode)$"
    avoid_re = f"^({'|'.join(avoid_items)})$"
    return {
        "ram_mb": ram,
        "swap_mb": swap,
        "reserve_mb": reserve_mb,
        "mem_high_mb": mem_high_mb,
        "mem_max_mb": mem_max_mb,
        "swap_max_mb": swap_max_mb,
        "cpu_quota_pct": cpu_quota_pct,
        "tasks_max": 2048,
        "earlyoom_args": f"-m 12,6 -s 15,8 -r 3600 --prefer {prefer_re} --avoid {avoid_re}",
    }


def read_server_conf(conf_path: Path = SERVER_CONF_PATH, *, check_root_owner: bool | None = None) -> dict[str, str]:
    """Read and fail-closed validate /etc/serverup/server.conf. Returns {} if absent."""
    if not conf_path.exists() and not conf_path.is_symlink():
        return {}
    if conf_path.is_symlink():
        raise RuntimeError(f"Refusing symlinked server config: {conf_path}")
    st = conf_path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"Invalid server config type: {conf_path}")
    if st.st_mode & 0o022:
        raise RuntimeError(f"Insecure permissions on {conf_path} (group/other writable).")
    enforce_root = (os.geteuid() == 0 and sys.platform.startswith("linux")) if check_root_owner is None else check_root_owner
    if enforce_root and st.st_uid != 0:
        raise RuntimeError(f"Server config {conf_path} must be owned by root.")

    data = read_env(conf_path)
    if data.get("SERVERUP_DATA_DIR") and not is_safe_abs_dir(data["SERVERUP_DATA_DIR"]):
        raise RuntimeError(f"Invalid SERVERUP_DATA_DIR in {conf_path}")
    if data.get("SERVERUP_USER") and not is_valid_linux_user(data["SERVERUP_USER"]):
        raise RuntimeError(f"Invalid SERVERUP_USER in {conf_path}")
    return data


def write_server_conf(
    *,
    user: str,
    data_dir: Path,
    repo_root: Path = REPO_ROOT,
    conf_path: Path = SERVER_CONF_PATH,
) -> Path:
    if user and not is_valid_linux_user(user):
        raise ValueError(f"Invalid SERVERUP_USER: {user}")
    if not is_safe_abs_dir(str(data_dir)):
        raise ValueError(f"Invalid SERVERUP_DATA_DIR: {data_dir}")
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = conf_path.with_suffix(".conf.tmp")
    tmp.write_text(f"SERVERUP_USER={user}\nSERVERUP_DATA_DIR={data_dir}\nSERVERUP_REPO_ROOT={repo_root}\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(conf_path)
    return conf_path


def resolve_data_dir(repo_root: Path = REPO_ROOT, conf_path: Path = SERVER_CONF_PATH) -> Path:
    env_override = os.environ.get("SERVERUP_DATA_DIR", "").strip()
    if env_override:
        if not is_safe_abs_dir(env_override):
            raise RuntimeError(f"Unsafe SERVERUP_DATA_DIR environment value: {env_override}")
        return Path(env_override)
    if (repo_root / "state.json").is_file() or (repo_root / ".env").is_file():
        return repo_root
    if (conf_path.exists() or conf_path.is_symlink()) and repo_root.resolve() == REPO_ROOT.resolve():
        conf = read_server_conf(conf_path)
        if conf.get("SERVERUP_DATA_DIR"):
            return Path(conf["SERVERUP_DATA_DIR"])
    return repo_root


def get_server_user(data_dir: Path | None = None, conf_path: Path = SERVER_CONF_PATH) -> str:
    try:
        conf = read_server_conf(conf_path)
        if conf.get("SERVERUP_USER"):
            return conf["SERVERUP_USER"]
    except RuntimeError:
        pass
    if data_dir:
        st = load_server_state(data_dir)
        if st.get("user") and is_valid_linux_user(str(st["user"])):
            return str(st["user"])
    sudo_user = os.environ.get("SUDO_USER", "").strip()
    return sudo_user if (sudo_user and is_valid_linux_user(sudo_user)) else ""


def get_user_home(username: str) -> Path | None:
    if not username or pwd is None:
        return None
    try:
        return Path(pwd.getpwnam(username).pw_dir)
    except KeyError:
        return None


def chown_to_server_user(path: Path, user: str = "") -> None:
    if os.geteuid() != 0 or pwd is None or path.is_symlink():
        return
    target = user or get_server_user()
    if not target:
        return
    try:
        pw = pwd.getpwnam(target)
        os.chown(path, pw.pw_uid, pw.pw_gid, follow_symlinks=False)
    except (KeyError, OSError):
        pass


def atomic_write_text(path: Path, content: str, *, mode: int = 0o600, user: str = "", chown_owner: bool = True) -> None:
    """Safely write a file via randomized mkstemp + fchmod + no-follow chown + atomic replace."""
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError(f"Refusing symlink path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        if chown_owner:
            chown_to_server_user(tmp_path, user=user)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_server_state(data_dir: Path) -> dict:
    path = data_dir / "state.json"
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_server_state(data_dir: Path, state_data: dict, *, user: str = "") -> Path:
    if data_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked DATA_DIR: {data_dir}")
    data_dir.mkdir(parents=True, exist_ok=True)
    chown_to_server_user(data_dir, user=user)
    payload = dict(state_data)
    payload["updated_utc"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = data_dir / "state.json"
    atomic_write_text(
        path,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        mode=0o600,
        user=user or str(payload.get("user", "")),
    )
    return path


def is_server_configured(data_dir: Path) -> bool:
    return (data_dir / "state.json").is_file() or (data_dir / ".env").is_file()


def infer_server_role(data_dir: Path) -> str:
    role = str(load_server_state(data_dir).get("role", ""))
    if role in SERVER_ROLES:
        return role
    return "web" if active_profiles(data_dir / ".env") else "security"


def compute_effective_role(*, has_web: bool, has_agents: bool) -> str:
    if has_web and has_agents:
        return "full"
    return "web" if has_web else ("agents" if has_agents else "security")


def get_deploy_engine(data_dir: Path) -> str:
    """Resolve canonical deploy engine: state.json -> .env -> infer from COMPOSE_PROFILES -> 'none'."""
    st = load_server_state(data_dir)
    eng = str(st.get("deploy_engine", "")).strip().lower()
    if eng in DEPLOY_ENGINES:
        return eng
    env_eng = read_env(data_dir / ".env").get("DEPLOY_ENGINE", "").strip().lower()
    if env_eng in DEPLOY_ENGINES:
        return env_eng
    profs = set(active_profiles(data_dir / ".env"))
    if "openship" in profs:
        return "openship"
    if "caddy" in profs:
        return "caddy"
    return "none"


def _panel_expose_is_active(until_utc: str) -> bool:
    if not until_utc:
        return False
    try:
        parsed = dt.datetime.strptime(until_utc.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        return parsed > dt.datetime.now(dt.timezone.utc)
    except ValueError:
        return False


def normalize_tailscale_serve_entries(raw: object) -> list[dict[str, object]]:
    """Normalize state.json['tailscale_serve'] into validated [{'id': str, 'port': int}] entries."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, object]] = []
    seen_ports: set[int] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("id", "")).strip()
        port_raw = str(item.get("port", "")).strip()
        if not tid or not is_valid_port(port_raw):
            continue
        port = int(port_raw)
        if port == 443 or port in seen_ports:
            continue
        seen_ports.add(port)
        out.append({"id": tid, "port": port})
    return out


def get_security_settings(data_dir: Path) -> dict[str, object]:
    """Return normalized canonical security, engine & layout settings from DATA_DIR/state.json."""
    st = load_server_state(data_dir)
    ips_engine = str(st.get("ips_engine", "fail2ban")).strip().lower()
    if ips_engine not in ("fail2ban", "crowdsec"):
        ips_engine = "fail2ban"
    ssh_auth_mode = str(st.get("ssh_auth_mode", "key")).strip().lower()
    if ssh_auth_mode not in ("key", "password", "tailscale"):
        ssh_auth_mode = "key"
    raw_port = str(st.get("ssh_port", "")).strip()
    ssh_port = int(raw_port) if (raw_port and is_valid_port(raw_port)) else 0
    sudo_mode = "password" if str(st.get("sudo_mode", "nopasswd")).strip().lower() == "password" else "nopasswd"
    raw_proj = str(st.get("projects_dir", "Github")).strip()
    projects_dir = raw_proj if is_valid_folder_name(raw_proj) else "Github"
    firewall_mode = "external" if str(st.get("firewall_mode", "ufw")).strip().lower() == "external" else "ufw"
    raw_extra = st.get("docker_user_extra_ports", [])
    if isinstance(raw_extra, str):
        raw_extra = [x.strip() for x in raw_extra.split(",") if x.strip()]
    extra_ports = [str(x).strip() for x in (raw_extra if isinstance(raw_extra, list) else []) if is_valid_extra_port_rule(str(x))]
    expose_until = str(st.get("panel_expose_until_utc", "")).strip()
    expose_active = _panel_expose_is_active(expose_until)
    src_ip = str(st.get("panel_expose_src_ip", "")).strip()
    if not is_valid_host(src_ip) or ":" in src_ip:
        src_ip = ""
    return {
        "ips_engine": ips_engine,
        "ssh_auth_mode": ssh_auth_mode,
        "ssh_tailscale_only": bool(st.get("ssh_tailscale_only", False)),
        "ssh_port": ssh_port,
        "sudo_mode": sudo_mode,
        "projects_dir": projects_dir,
        "motd_enabled": bool(st.get("motd_enabled", False)),
        "deploy_engine": get_deploy_engine(data_dir),
        "firewall_mode": firewall_mode,
        "docker_user_extra_ports": extra_ports,
        "docker_user_extra_ports_csv": ",".join(extra_ports),
        "keep_existing_web_ports": bool(st.get("keep_existing_web_ports", True)),
        "panel_expose_active": expose_active,
        "panel_expose_until_utc": expose_until if expose_active else "",
        "panel_expose_src_ip": src_ip if expose_active else "",
        "tailscale_serve": normalize_tailscale_serve_entries(st.get("tailscale_serve", [])),
    }


def load_user_config(config_file: Path = USER_CONFIG_FILE) -> dict:
    defaults = {"lang": None, "github_user": "", "default_admin": "admin", "servers": []}
    if not config_file.is_file():
        return dict(defaults)
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return dict(defaults)
    except Exception:
        return dict(defaults)
    for k, v in defaults.items():
        data.setdefault(k, v)
    return data


def save_user_config(data: dict, config_file: Path = USER_CONFIG_FILE) -> None:
    config_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(config_file.parent, 0o700)
    atomic_write_text(config_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=0o600, chown_owner=False)


def upsert_server(data: dict, *, name: str, host: str, user: str, port: int, domain: str = "", preset: str = "") -> dict:
    p_int = int(port)
    servers = [
        s for s in data.get("servers", [])
        if s.get("name") != name and not (s.get("host") == host and int(s.get("port", 22)) == p_int)
    ]
    servers.insert(0, {"name": name, "host": host, "user": user, "port": p_int, "domain": domain, "preset": preset})
    data["servers"] = servers
    return data


def _strip_quotes(val: str) -> str:
    val = val.strip()
    return val[1:-1] if (len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"')) else val


def read_env(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = _strip_quotes(v)
    return values


def _format_env_value(val: str) -> str:
    return f"'{val.replace(chr(39), '')}'" if ("$" in val or " " in val) else val


def set_env_vars(env_path: Path, updates: dict[str, str], *, user: str = "") -> None:
    if env_path.is_symlink() or env_path.parent.is_symlink():
        raise RuntimeError(f"Refusing symlinked env path: {env_path}")
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    remaining, out = dict(updates), []
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={_format_env_value(remaining.pop(key))}")
                continue
        out.append(line)
    for key, val in remaining.items():
        out.append(f"{key}={_format_env_value(val)}")
    atomic_write_text(env_path, "\n".join(out) + "\n", mode=0o600, user=user)


def ensure_env_file(data_dir: Path = REPO_ROOT, template_root: Path = REPO_ROOT, *, user: str = "") -> Path:
    if data_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked DATA_DIR: {data_dir}")
    data_dir.mkdir(parents=True, exist_ok=True)
    chown_to_server_user(data_dir, user=user)
    env_path = data_dir / ".env"
    example = data_dir / ".env.example"
    if not example.is_file():
        example = template_root / ".env.example"
    if not env_path.is_file() and example.is_file():
        atomic_write_text(env_path, example.read_text(encoding="utf-8"), mode=0o600, user=user)
    elif env_path.is_file() and example.is_file():
        cur_lines = env_path.read_text(encoding="utf-8").splitlines()
        existing = {l.split("=", 1)[0].strip() for l in cur_lines if "=" in l and not l.lstrip().startswith("#")}
        added = [l for l in example.read_text(encoding="utf-8").splitlines()
                 if "=" in l and not l.lstrip().startswith("#") and l.split("=", 1)[0].strip() not in existing]
        if added:
            atomic_write_text(env_path, "\n".join(cur_lines + [""] + added) + "\n", mode=0o600, user=user)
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


def ensure_secrets(env_path: Path, *, user: str = "") -> None:
    cur = read_env(env_path)
    updates = {k: _gen_secret(m) for k, m in SECRET_SPECS if not cur.get(k, "") or cur.get(k, "").startswith("CHANGE_")}
    if updates:
        set_env_vars(env_path, updates, user=user)


def normalize_profiles(profiles: Iterable[str], *, deploy_engine: str | None = None) -> list[str]:
    known = {m[0] for m in ALL_MODULES}
    out = list(dict.fromkeys(p.strip() for p in profiles if p.strip() in known))
    if deploy_engine is not None:
        eng = deploy_engine.strip().lower()
        out = [p for p in out if p not in ("openship", "caddy")]
        if eng == "openship":
            out.insert(0, "openship")
        elif eng == "caddy":
            out.insert(0, "caddy")
    elif "openship" in out and "caddy" in out:
        out = [p for p in out if p != "caddy"]

    eff_engine = deploy_engine.strip().lower() if deploy_engine is not None else (
        "openship" if "openship" in out else ("caddy" if "caddy" in out else "none")
    )
    if "passkeys" in out and "sso" not in out:
        out.append("sso")
    if eff_engine in ("openship", "caddy") and any(p in TINYAUTH_PROTECTED_PROFILES for p in out) and "sso" not in out:
        out.append("sso")
    return out


def active_profiles(env_path: Path) -> list[str]:
    return [x.strip() for x in read_env(env_path).get("COMPOSE_PROFILES", "").split(",") if x.strip()]


def generate_readable_password(length: int = 20) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    chars = [secrets.choice(alphabet) for _ in range(length)]
    return "-".join("".join(chars[i:i + 5]) for i in range(0, length, 5))


def hash_bcrypt_user(username: str, password: str) -> str:
    """Hash Tinyauth credentials without passing plaintext passwords on process argv."""
    htpasswd = shutil.which("htpasswd")
    if htpasswd:
        res = subprocess.run(
            [htpasswd, "-niB", "-C", "10", username],
            input=password, capture_output=True, text=True, check=True, timeout=15,
        )
        return res.stdout.strip()
    docker = shutil.which("docker")
    if docker:
        res = subprocess.run(
            [docker, "run", "-i", "--rm", "--network", "none", "--entrypoint", "sh",
             "ghcr.io/tinyauthapp/tinyauth:v5.2.0", "-c",
             'IFS= read -r pw; exec tinyauth user create --username "$1" --password "$pw"', "sh", username],
            input=password + "\n", capture_output=True, text=True, check=True, timeout=60,
        )
        for line in res.stdout.splitlines():
            if line.startswith(f"{username}:$2"):
                return line.strip()
    raise RuntimeError("Neither htpasswd (apache2-utils) nor docker is available to hash Tinyauth password.")


def ensure_tinyauth_password(data_dir: Path = REPO_ROOT, template_root: Path = REPO_ROOT, *, user: str = "") -> tuple[str, str] | None:
    env_path = ensure_env_file(data_dir, template_root=template_root, user=user)
    env = read_env(env_path)
    if "sso" not in active_profiles(env_path) or env.get("TINYAUTH_POCKETID_CLIENT_ID"):
        return None
    cred_dir, cred_file = data_dir / "credentials", data_dir / "credentials" / "admin-panel.env"
    if cred_dir.is_symlink() or cred_file.is_symlink():
        raise RuntimeError(f"Refusing symlinked credentials path: {cred_dir}")
    if env.get("TINYAUTH_USERS"):
        creds = read_env(cred_file) if cred_file.is_file() else {}
        return (creds["ADMIN_USER"], creds["ADMIN_PASSWORD"]) if (creds.get("ADMIN_USER") and creds.get("ADMIN_PASSWORD")) else None

    username, password = "admin", generate_readable_password(20)
    hashed = hash_bcrypt_user(username, password)
    cred_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cred_dir, 0o700)
    chown_to_server_user(cred_dir, user=user)
    atomic_write_text(cred_file, f"ADMIN_USER={username}\nADMIN_PASSWORD={password}\n", mode=0o600, user=user)
    set_env_vars(env_path, {"TINYAUTH_USERS": hashed}, user=user)
    return username, password


def read_admin_credentials(data_dir: Path = REPO_ROOT) -> tuple[str, str] | None:
    cred_file = data_dir / "credentials" / "admin-panel.env"
    if not cred_file.is_file():
        return None
    creds = read_env(cred_file)
    return (creds["ADMIN_USER"], creds["ADMIN_PASSWORD"]) if (creds.get("ADMIN_USER") and creds.get("ADMIN_PASSWORD")) else None


def _cli_main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "--guardrails-json":
        ram_mb = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else detect_ram_mb()
        swap_mb = int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else detect_swap_mb()
        cpu_cnt = int(argv[3]) if len(argv) > 3 and argv[3].isdigit() else (os.cpu_count() or 1)
        avoid_extra = argv[4] if len(argv) > 4 else ""
        print(json.dumps(compute_ram_guardrails(ram_mb, swap_mb, cpu_cnt, avoid_extra)))
        return 0
    if len(argv) >= 1 and argv[0] == "--resolve-data-dir":
        print(str(resolve_data_dir(Path(argv[1]) if len(argv) > 1 else REPO_ROOT)))
        return 0
    if len(argv) >= 1 and argv[0] == "--security-json":
        target = Path(argv[1]) if len(argv) > 1 else resolve_data_dir(REPO_ROOT)
        print(json.dumps(get_security_settings(target)))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(_cli_main(sys.argv[1:]))
