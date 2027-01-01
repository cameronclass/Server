"""State, data-dir separation, RAM guardrails math, .env management & Openship credentials."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile

_STATE_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _STATE_REPO_ROOT not in sys.path:
    sys.path.insert(0, _STATE_REPO_ROOT)

try:
    import pwd
except ImportError:
    pwd = None

from cli.catalog import (
    DEPLOY_ENGINES,
    SERVER_ROLES,
    ip_to_sslip,
    is_opsh_cloud_domain,
    is_safe_abs_dir,
    is_temp_domain,
    is_valid_avoid_extra,
    is_valid_custom_ssh_port,
    is_valid_domain,
    is_valid_extra_port_rule,
    is_valid_folder_name,
    is_valid_git_ref,
    is_valid_github_user,
    is_valid_host,
    is_valid_linux_user,
    is_valid_port,
    is_valid_repo_spec,
    is_valid_ssh_pubkey,
    normalize_domain,
)

__all__ = [
    "DEPLOY_ENGINES", "SERVER_ROLES", "REPO_ROOT", "SERVER_CONF_PATH", "USER_CONFIG_DIR",
    "USER_CONFIG_FILE", "ip_to_sslip", "is_opsh_cloud_domain", "is_safe_abs_dir", "is_temp_domain",
    "is_valid_avoid_extra", "is_valid_custom_ssh_port", "is_valid_domain",
    "is_valid_extra_port_rule", "is_valid_folder_name", "is_valid_git_ref",
    "is_valid_github_user", "is_valid_host", "is_valid_linux_user", "is_valid_port",
    "is_valid_repo_spec", "is_valid_ssh_pubkey", "normalize_domain",
]

REPO_ROOT = Path(os.environ.get("SERVERUP_HOME") or Path(__file__).resolve().parents[1]).resolve()
SERVER_CONF_PATH = Path(os.environ.get("SERVERUP_CONF_FILE") or "/etc/serverup/server.conf")
SECURITY_POLICY_PATH = Path(os.environ.get("SERVERUP_POLICY_FILE") or "/etc/serverup/security-policy.json")
USER_CONFIG_DIR = Path(os.environ.get("SERVERUP_CONFIG_DIR") or (Path.home() / ".config" / "serverup"))
USER_CONFIG_FILE = USER_CONFIG_DIR / "config.json"

_AUTHORITATIVE_SECURITY_DEFAULTS: dict[str, object] = {
    "ips_engine": "fail2ban",
    "ssh_auth_mode": "key",
    "ssh_tailscale_only": False,
    "ssh_port": 0,
    "sudo_mode": "nopasswd",
    "deploy_engine": "none",
    "firewall_mode": "ufw",
    "docker_user_extra_ports": [],
    "keep_existing_web_ports": True,
    "panel_expose_until_utc": "",
    "panel_expose_src_ip": "",
    "open_mail_ports": False,
    "skillshare_ui_public": False,
    "openship_bootstrapped": False,
}
_AUTHORITATIVE_SECURITY_KEYS: tuple[str, ...] = tuple(_AUTHORITATIVE_SECURITY_DEFAULTS)


def get_openship_home() -> Path:
    """Canonical root Openship home directory (overrideable via OPENSHIP_HOME for tests)."""
    raw = os.environ.get("OPENSHIP_HOME", "").strip()
    return Path(raw) if raw else Path("/root/.openship")


def get_openship_ports(openship_home: Path | None = None) -> tuple[int, int]:
    """Read (api_port, dashboard_port) dynamically from OPENSHIP_HOME/ports.json (fallback 4000, 3001)."""
    base = openship_home or get_openship_home()
    ports_file = base / "ports.json"
    api_port, dash_port = 4000, 3001
    try:
        if ports_file.is_file() and not ports_file.is_symlink():
            data = json.loads(ports_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_api = str(data.get("api", data.get("apiPort", ""))).strip()
                raw_dash = str(data.get("dashboard", data.get("dashboardPort", ""))).strip()
                if is_valid_port(raw_api):
                    api_port = int(raw_api)
                if is_valid_port(raw_dash):
                    dash_port = int(raw_dash)
    except Exception:
        pass
    return api_port, dash_port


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


def _read_security_policy(
    data_dir: Path,
    policy_path: Path | None = None,
    conf_path: Path = SERVER_CONF_PATH,
    *,
    check_root_owner: bool | None = None,
) -> dict:
    """Read root-owned authoritative firewall/SSH policy if present for data_dir."""
    p = policy_path or Path(os.environ.get("SERVERUP_POLICY_FILE") or str(SECURITY_POLICY_PATH))
    if not p.exists() and not p.is_symlink():
        return {}
    if p.is_symlink():
        raise RuntimeError(f"Refusing symlinked security policy: {p}")
    st = p.stat()
    if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o022):
        raise RuntimeError(f"Insecure security policy permissions: {p}")
    enforce_root = (os.geteuid() == 0 and sys.platform.startswith("linux")) if check_root_owner is None else check_root_owner
    if enforce_root and st.st_uid != 0:
        raise RuntimeError(f"Security policy {p} must be owned by root.")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    bound_dir = str(raw.get("_data_dir", "")).strip()
    if bound_dir:
        try:
            if Path(bound_dir).resolve() != data_dir.resolve():
                return {}
        except OSError:
            return {}
    elif conf_path.is_file():
        try:
            conf = read_server_conf(conf_path, check_root_owner=check_root_owner)
            if conf.get("SERVERUP_DATA_DIR") and Path(conf["SERVERUP_DATA_DIR"]).resolve() != data_dir.resolve():
                return {}
        except RuntimeError:
            return {}
    return raw


def _sync_security_policy(data_dir: Path, payload: dict, policy_path: Path | None = None) -> None:
    """Mirror authoritative security/firewall policy to root-owned /etc/serverup/security-policy.json."""
    env_override = os.environ.get("SERVERUP_POLICY_FILE", "").strip()
    p = policy_path or (Path(env_override) if env_override else SECURITY_POLICY_PATH)
    # Write automatically when running as root on a configured host (/etc/serverup exists) or when explicitly overridden
    if not env_override and policy_path is None:
        if os.geteuid() != 0 or not p.parent.is_dir():
            return
    policy_doc: dict[str, object] = {"_data_dir": str(data_dir.resolve())}
    for k, default_val in _AUTHORITATIVE_SECURITY_DEFAULTS.items():
        policy_doc[k] = payload.get(k, list(default_val) if isinstance(default_val, list) else default_val)
    atomic_write_text(
        p,
        json.dumps(policy_doc, indent=2, ensure_ascii=False) + "\n",
        mode=0o644,
        chown_owner=False,
    )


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
    _sync_security_policy(data_dir, payload)
    return path


def is_server_configured(data_dir: Path) -> bool:
    return (data_dir / "state.json").is_file() or (data_dir / ".env").is_file()


def infer_server_role(data_dir: Path) -> str:
    role = str(load_server_state(data_dir).get("role", ""))
    if role in SERVER_ROLES:
        return role
    if get_deploy_engine(data_dir) != "none" or active_profiles(data_dir / ".env"):
        return "web"
    return "security"


def compute_effective_role(*, has_web: bool, has_agents: bool) -> str:
    if has_web and has_agents:
        return "full"
    return "web" if has_web else ("agents" if has_agents else "security")


def get_deploy_engine(data_dir: Path) -> str:
    """Resolve canonical deploy engine: state.json -> .env -> COMPOSE_PROFILES -> 'none'."""
    st = load_server_state(data_dir)
    eng = str(st.get("deploy_engine", "")).strip().lower()
    if eng in DEPLOY_ENGINES:
        return eng
    env_eng = read_env(data_dir / ".env").get("DEPLOY_ENGINE", "").strip().lower()
    if env_eng in DEPLOY_ENGINES:
        return env_eng
    profs = set(active_profiles(data_dir / ".env"))
    if "caddy" in profs:
        return "caddy"
    if "openship" in profs:
        return "openship"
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
    """Return normalized canonical security, engine & layout settings (root policy overrides user state)."""
    st = dict(load_server_state(data_dir))
    policy = _read_security_policy(data_dir)
    if policy:
        for k, default_val in _AUTHORITATIVE_SECURITY_DEFAULTS.items():
            st[k] = policy.get(k, list(default_val) if isinstance(default_val, list) else default_val)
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
        "deploy_engine": str(st["deploy_engine"]).strip().lower() if str(st.get("deploy_engine", "")).strip().lower() in DEPLOY_ENGINES else get_deploy_engine(data_dir),
        "firewall_mode": firewall_mode,
        "docker_user_extra_ports": extra_ports,
        "docker_user_extra_ports_csv": ",".join(extra_ports),
        "keep_existing_web_ports": bool(st.get("keep_existing_web_ports", True)),
        "panel_expose_active": expose_active,
        "panel_expose_until_utc": expose_until if expose_active else "",
        "panel_expose_src_ip": src_ip if expose_active else "",
        "open_mail_ports": bool(st.get("open_mail_ports", False)),
        "skillshare_ui_public": bool(st.get("skillshare_ui_public", False)),
        "openship_bootstrapped": bool(st.get("openship_bootstrapped", False)),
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


def upsert_server(data: dict, *, name: str, host: str, user: str, port: int, domain: str = "", engine: str = "") -> dict:
    p_int = int(port)
    servers = [
        s for s in data.get("servers", [])
        if s.get("name") != name and not (s.get("host") == host and int(s.get("port", 22)) == p_int)
    ]
    servers.insert(0, {"name": name, "host": host, "user": user, "port": p_int, "domain": domain, "engine": engine})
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


def active_profiles(env_path: Path) -> list[str]:
    return [x.strip() for x in read_env(env_path).get("COMPOSE_PROFILES", "").split(",") if x.strip()]


def generate_readable_password(length: int = 20) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    chars = [secrets.choice(alphabet) for _ in range(length)]
    return "-".join("".join(chars[i:i + 5]) for i in range(0, length, 5))


def save_openship_credentials(data_dir: Path, email: str, password: str, *, user: str = "") -> Path:
    """Persist initial Openship admin credentials (chmod 600, symlink-safe) after bootstrap succeeds."""
    cred_dir = data_dir / "credentials"
    cred_file = cred_dir / "openship-admin.env"
    if data_dir.is_symlink() or cred_dir.is_symlink() or cred_file.is_symlink():
        raise RuntimeError(f"Refusing symlinked credentials path: {cred_file}")
    cred_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cred_dir, 0o700)
    chown_to_server_user(cred_dir, user=user)
    atomic_write_text(
        cred_file,
        f"ADMIN_EMAIL={_format_env_value(email)}\nADMIN_PASSWORD={_format_env_value(password)}\n",
        mode=0o600,
        user=user,
    )
    return cred_file


def read_openship_credentials(data_dir: Path = REPO_ROOT) -> tuple[str, str] | None:
    cred_file = data_dir / "credentials" / "openship-admin.env"
    if not cred_file.is_file() or cred_file.is_symlink():
        return None
    creds = read_env(cred_file)
    if creds.get("ADMIN_EMAIL") and creds.get("ADMIN_PASSWORD"):
        return creds["ADMIN_EMAIL"], creds["ADMIN_PASSWORD"]
    return None


def clear_openship_credentials(data_dir: Path = REPO_ROOT) -> None:
    cred_file = data_dir / "credentials" / "openship-admin.env"
    if not cred_file.is_symlink():
        cred_file.unlink(missing_ok=True)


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
