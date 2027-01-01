"""Private SSH server mesh synced through a user's own GitHub repo (servers.conf + keys/*.pub)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

try:
    import pwd
except ImportError:
    pwd = None

from cli import ui
from cli.catalog import is_valid_port, is_valid_repo_spec, is_valid_ssh_pubkey
from cli.engines import detect_public_ipv4
from cli.github import (
    _get_gh_account,
    _read_git_identity,
    _resolve_actor,
    _run_as_user,
    _sync_git_identity_from_gh,
    ensure_server_ssh_key,
    setup_github_full,
)
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    get_security_settings,
    get_server_user,
    get_user_home,
    load_server_state,
    resolve_data_dir,
    save_server_state,
)

FLEET_HOSTS_BEGIN = "# BEGIN serverup-fleet-hosts"
FLEET_HOSTS_END = "# END serverup-fleet-hosts"
FLEET_KEYS_BEGIN = "# BEGIN serverup-fleet-keys"
FLEET_KEYS_END = "# END serverup-fleet-keys"
_LAZYSSH_FALLBACK_TAG = "v0.3.0"

_SAFE_GITIGNORE = """# Never commit private SSH keys, secrets, or local backups
id_*
!*.pub
*.pem
*.key
*.ppk
*_rsa
*_ed25519
*_ecdsa
authorized_keys
known_hosts*
*.bak
*.bak.*
.env
.env.*
.DS_Store
"""


def is_valid_fleet_alias(value: str) -> bool:
    """Validate an SSH Host alias (no wildcards, whitespace, slashes, or leading dash)."""
    alias = value.strip()
    if not alias or alias.lower() in ("all", "default", "localhost"):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", alias))


def _chown_user(path: Path, user: str) -> None:
    if not user or pwd is None or os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(user)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _atomic_write(path: Path, content: str, mode: int, user: str = "") -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError(f"Refusing symlinked path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, mode)
        _chown_user(Path(tmp_name), user)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def parse_servers_conf(text: str) -> list[dict[str, str]]:
    """Parse OpenSSH `servers.conf` into a list of host dicts."""
    entries: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m_host = re.match(r"^Host\s+(\S+)$", line, re.IGNORECASE)
        if m_host:
            alias = m_host.group(1)
            if "*" in alias or "?" in alias:
                cur = None
                continue
            cur = {"alias": alias, "hostname": "", "user": "", "port": "22"}
            entries.append(cur)
            continue
        if cur is None:
            continue
        m_kv = re.match(r"^([A-Za-z0-9]+)\s+(.+)$", line)
        if not m_kv:
            continue
        key, val = m_kv.group(1).lower(), m_kv.group(2).strip()
        if key == "hostname":
            cur["hostname"] = val
        elif key == "user":
            cur["user"] = val
        elif key == "port":
            cur["port"] = val
    return [e for e in entries if e.get("alias")]


def _format_host_block(alias: str, hostname: str, user: str, port: int = 22) -> list[str]:
    return [
        f"Host {alias}",
        f"  HostName {hostname}",
        f"  User {user}",
        f"  Port {int(port)}",
        "  ServerAliveInterval 30",
    ]


def _split_servers_conf_blocks(text: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Split `servers.conf` into header comment lines + ordered (alias, block_lines) pairs."""
    header: list[str] = []
    blocks: list[tuple[str, list[str]]] = []
    cur_alias = ""
    cur_lines: list[str] = []
    seen_host = False

    for raw in text.splitlines():
        m_host = re.match(r"^\s*Host\s+(\S+)\s*$", raw, re.IGNORECASE)
        if m_host:
            if cur_alias:
                while cur_lines and not cur_lines[-1].strip():
                    cur_lines.pop()
                blocks.append((cur_alias, cur_lines))
            seen_host = True
            cur_alias = m_host.group(1)
            cur_lines = [raw.rstrip()]
        elif not seen_host:
            header.append(raw.rstrip())
        else:
            cur_lines.append(raw.rstrip())

    if cur_alias:
        while cur_lines and not cur_lines[-1].strip():
            cur_lines.pop()
        blocks.append((cur_alias, cur_lines))

    while header and not header[-1].strip():
        header.pop()
    return header, blocks


def _render_servers_conf(header: list[str], blocks: list[tuple[str, list[str]]]) -> str:
    out: list[str] = []
    if header:
        out.extend(header)
    else:
        out.extend([
            "# Shared SSH server inventory (host names, IPs, users only — NO private keys)",
            "# Managed by serverup fleet / sync.sh",
        ])
    for _, lines in blocks:
        out.append("")
        out.extend(lines)
    return "\n".join(out).rstrip() + "\n"


def upsert_server_in_conf(
    text: str,
    *,
    alias: str,
    hostname: str,
    user: str,
    port: int = 22,
    rename_from: str = "",
) -> str:
    """Insert or update a Host block cleanly; optionally replaces an old alias for the same IP."""
    header, blocks = _split_servers_conf_blocks(text)
    new_block = _format_host_block(alias, hostname, user, port)
    updated: list[tuple[str, list[str]]] = []
    placed = False
    for existing_alias, lines in blocks:
        if rename_from and existing_alias == rename_from and rename_from != alias:
            if not placed:
                updated.append((alias, new_block))
                placed = True
            continue
        if existing_alias == alias:
            if not placed:
                updated.append((alias, new_block))
                placed = True
            continue
        updated.append((existing_alias, lines))
    if not placed:
        updated.append((alias, new_block))
    return _render_servers_conf(header, updated)


def remove_server_from_conf(text: str, alias: str) -> str:
    """Remove a single Host block by alias while preserving comments and other entries."""
    header, blocks = _split_servers_conf_blocks(text)
    kept = [(a, lines) for a, lines in blocks if a != alias]
    return _render_servers_conf(header, kept)


def install_lazyssh() -> bool:
    """Download SHA-256 verified Adembc/lazyssh binary to /usr/local/bin/lazyssh (Linux x86_64/arm64)."""
    if shutil.which("lazyssh"):
        return True
    if os.geteuid() != 0 or not sys.platform.startswith("linux"):
        return False
    mach = platform.machine().lower()
    arch = "x86_64" if mach in ("x86_64", "amd64") else ("arm64" if mach in ("aarch64", "arm64") else "")
    if not arch:
        return False

    tag = _LAZYSSH_FALLBACK_TAG
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/Adembc/lazyssh/releases/latest",
            headers={"User-Agent": "serverup"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            meta = json.loads(resp.read(256 * 1024).decode("utf-8", errors="replace"))
            cand = str(meta.get("tag_name") or "").strip()
            if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", cand):
                tag = cand
    except Exception:
        pass

    asset = f"lazyssh_Linux_{arch}.tar.gz"
    base = f"https://github.com/Adembc/lazyssh/releases/download/{tag}"
    with tempfile.TemporaryDirectory(prefix="serverup-lazyssh-") as tmp:
        tmp_dir = Path(tmp)
        tar_path = tmp_dir / asset
        sum_path = tmp_dir / "checksums.txt"
        for url, dest in ((f"{base}/{asset}", tar_path), (f"{base}/checksums.txt", sum_path)):
            req = urllib.request.Request(url, headers={"User-Agent": "serverup"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                dest.write_bytes(resp.read(32 * 1024 * 1024))

        expected = ""
        for line in sum_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].lstrip("*") == asset:
                expected = parts[0].lower()
                break
        actual = hashlib.sha256(tar_path.read_bytes()).hexdigest().lower()
        if not expected or actual != expected:
            raise RuntimeError("lazyssh SHA-256 verification failed.")

        with tarfile.open(tar_path, "r:gz") as tf:
            member = next((m for m in tf.getmembers() if m.isfile() and Path(m.name).name == "lazyssh"), None)
            if member is None:
                raise RuntimeError("lazyssh binary missing from archive.")
            src_fp = tf.extractfile(member)
            if src_fp is None:
                raise RuntimeError("Could not extract lazyssh binary.")
            raw_bin = src_fp.read()

        dst = Path("/usr/local/bin/lazyssh")
        fd, staging = tempfile.mkstemp(prefix=".lazyssh.", dir="/usr/local/bin")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bin)
            os.chmod(staging, 0o755)
            os.replace(staging, dst)
        except Exception:
            Path(staging).unlink(missing_ok=True)
            raise
    return True


def sync_ssh_config_and_servers(user_home: Path, servers_conf_src: Path, user: str = "") -> list[dict[str, str]]:
    """Sync servers.conf into ~/.ssh/servers.conf AND a fenced block in ~/.ssh/config
    so BOTH OpenSSH (`ssh <name>`) and `lazyssh` display all fleet servers immediately.
    """
    ssh_dir = user_home / ".ssh"
    if ssh_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked ~/.ssh directory: {ssh_dir}")
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    _chown_user(ssh_dir, user)

    src_text = servers_conf_src.read_text(encoding="utf-8", errors="replace") if servers_conf_src.is_file() else ""
    dst_conf = ssh_dir / "servers.conf"
    _atomic_write(dst_conf, src_text, 0o600, user=user)

    entries = parse_servers_conf(src_text)
    _, blocks = _split_servers_conf_blocks(src_text)
    fenced_lines: list[str] = []
    if blocks:
        fenced_lines.append(FLEET_HOSTS_BEGIN)
        for idx, (_, blk) in enumerate(blocks):
            if idx > 0:
                fenced_lines.append("")
            fenced_lines.extend(blk)
        fenced_lines.append(FLEET_HOSTS_END)

    ssh_cfg = ssh_dir / "config"
    if ssh_cfg.is_symlink():
        raise RuntimeError(f"Refusing symlinked SSH config: {ssh_cfg}")

    existing = ssh_cfg.read_text(encoding="utf-8", errors="replace") if ssh_cfg.is_file() else ""
    had_block = FLEET_HOSTS_BEGIN in existing

    # Preserve every line outside our fenced block; drop old redundant Include servers.conf line
    kept_lines: list[str] = []
    in_block = False
    for raw in existing.splitlines():
        s = raw.strip()
        if s == FLEET_HOSTS_BEGIN:
            in_block = True
            continue
        if in_block and s == FLEET_HOSTS_END:
            in_block = False
            continue
        if in_block:
            continue
        if re.match(r"^Include\s+.*servers\.conf(\s|$)", s):
            continue
        if s.startswith("# Shared server inventory (synced"):
            continue
        kept_lines.append(raw)

    while kept_lines and not kept_lines[0].strip():
        kept_lines.pop(0)

    out_lines: list[str] = []
    if fenced_lines:
        out_lines.extend(fenced_lines)
        if kept_lines:
            out_lines.append("")
    out_lines.extend(kept_lines)
    new_cfg = ("\n".join(out_lines).rstrip() + "\n") if out_lines else ""

    if ssh_cfg.is_file() and not had_block and new_cfg != existing:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = ssh_dir / f"config.bak.{stamp}"
        _atomic_write(backup, existing, 0o600, user=user)

    _atomic_write(ssh_cfg, new_cfg, 0o600, user=user)
    return entries


def _normalize_pubkey(raw_line: str, fallback_comment: str = "") -> tuple[str, str] | None:
    """Validate and normalize a single SSH public key to (blob_id, clean_line) with zero options."""
    line = raw_line.strip()
    if not line or line.startswith("#") or not is_valid_ssh_pubkey(line):
        return None
    parts = line.split()
    key_type, key_blob = parts[0], parts[1]
    comment = re.sub(r"[^A-Za-z0-9._@ -]+", "", " ".join(parts[2:]) or fallback_comment).strip()[:64]
    clean = f"{key_type} {key_blob} {comment}".strip()
    return f"{key_type} {key_blob}", clean


def sync_fleet_authorized_keys(user_home: Path, keys_dir: Path, user: str = "") -> int:
    """Sync validated keys/*.pub into a fenced block inside ~/.ssh/authorized_keys.
    NEVER deletes or alters user keys outside the fenced block (anti-lockout invariant).
    Returns number of fleet keys active in the managed block.
    """
    ssh_dir = user_home / ".ssh"
    if ssh_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked ~/.ssh directory: {ssh_dir}")
    ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    _chown_user(ssh_dir, user)

    auth_keys = ssh_dir / "authorized_keys"
    if auth_keys.is_symlink():
        raise RuntimeError(f"Refusing symlinked authorized_keys: {auth_keys}")

    existing_text = auth_keys.read_text(encoding="utf-8", errors="replace") if auth_keys.is_file() else ""
    outside_lines: list[str] = []
    outside_blobs: set[str] = set()
    in_block = False
    for raw in existing_text.splitlines():
        s = raw.strip()
        if s == FLEET_KEYS_BEGIN:
            in_block = True
            continue
        if in_block and s == FLEET_KEYS_END:
            in_block = False
            continue
        if not in_block:
            outside_lines.append(raw)
            norm = _normalize_pubkey(raw)
            if norm:
                outside_blobs.add(norm[0])

    fleet_lines: list[str] = []
    seen_blobs: set[str] = set(outside_blobs)
    if keys_dir.is_dir() and not keys_dir.is_symlink():
        for pub_file in sorted(keys_dir.glob("*.pub")):
            if pub_file.is_symlink() or not pub_file.is_file():
                continue
            for raw in pub_file.read_text(encoding="utf-8", errors="replace").splitlines():
                norm = _normalize_pubkey(raw, fallback_comment=pub_file.stem)
                if norm and norm[0] not in seen_blobs:
                    seen_blobs.add(norm[0])
                    fleet_lines.append(norm[1])

    while outside_lines and not outside_lines[-1].strip():
        outside_lines.pop()

    out: list[str] = list(outside_lines)
    if fleet_lines:
        if out:
            out.append("")
        out.append(FLEET_KEYS_BEGIN)
        out.extend(fleet_lines)
        out.append(FLEET_KEYS_END)

    final_text = ("\n".join(out) + "\n") if out else ""
    _atomic_write(auth_keys, final_text, 0o600, user=user)
    return len(fleet_lines)


def _resolve_fleet_dir(data_dir: Path, user_home: Path, repo_spec: str = "") -> Path:
    st = load_server_state(data_dir)
    saved = str(st.get("fleet_dir") or "").strip()
    if saved and Path(saved).is_absolute():
        return Path(saved)
    proj_dir = str(get_security_settings(data_dir).get("projects_dir") or "Github")
    repo_name = "ssh-fleet"
    if repo_spec:
        tail = repo_spec.rstrip("/").rsplit("/", 1)[-1]
        if tail.endswith(".git"):
            tail = tail[:-4]
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tail):
            repo_name = tail
    preferred = user_home / proj_dir / repo_name
    fallback = user_home / "Github" / repo_name
    if fallback.is_dir() and not preferred.is_dir():
        return fallback
    return preferred


def _detect_live_ssh_port(data_dir: Path) -> int:
    sec = get_security_settings(data_dir)
    if sec.get("ssh_port"):
        return int(sec["ssh_port"])
    try:
        out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=4)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].lower() == "port" and parts[1].isdigit():
                return int(parts[1])
    except Exception:
        pass
    return 22


def is_fleet_timer_active() -> bool:
    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", "serverup-fleet-sync.timer"],
            capture_output=True, timeout=4, check=False,
        ).returncode == 0
    except Exception:
        return False


def enable_fleet_sync_timer(repo_root: Path, data_dir: Path) -> bool:
    if os.geteuid() != 0 or not Path("/run/systemd/system").is_dir():
        return False
    svc = (
        "[Unit]\n"
        "Description=serverup SSH fleet auto-sync\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"Environment=SERVERUP_DATA_DIR={data_dir}\n"
        f"WorkingDirectory={repo_root}\n"
        f"ExecStart=/usr/bin/env python3 {repo_root / 'cli/main.py'} --internal fleet-sync\n"
    )
    tmr = (
        "[Unit]\n"
        "Description=Sync serverup SSH fleet inventory and public keys daily\n\n"
        "[Timer]\n"
        "OnCalendar=daily\n"
        "RandomizedDelaySec=1800\n"
        "Persistent=true\n"
        "Unit=serverup-fleet-sync.service\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    _atomic_write(Path("/etc/systemd/system/serverup-fleet-sync.service"), svc, 0o644)
    _atomic_write(Path("/etc/systemd/system/serverup-fleet-sync.timer"), tmr, 0o644)
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True, check=False)
    res = subprocess.run(["systemctl", "enable", "--now", "serverup-fleet-sync.timer"], capture_output=True, check=False)
    return res.returncode == 0


def disable_fleet_sync_timer() -> bool:
    if os.geteuid() != 0 or not Path("/run/systemd/system").is_dir():
        return False
    subprocess.run(["systemctl", "disable", "--now", "serverup-fleet-sync.timer"], capture_output=True, check=False)
    for p in ("/etc/systemd/system/serverup-fleet-sync.timer", "/etc/systemd/system/serverup-fleet-sync.service"):
        Path(p).unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True, check=False)
    return True


def _ensure_local_clone(user: str, user_home: Path, repo_spec: str, fleet_dir: Path) -> bool:
    """Clone existing private fleet repo (or create it on GitHub if missing). Never prompts inside spinners."""
    if fleet_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked fleet path: {fleet_dir}")
    if (fleet_dir / ".git").is_dir():
        with ui.Spinner(t("fl_cloning", repo=repo_spec)):
            _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "pull", "--ff-only"], capture=True, timeout=30)
        return True

    fleet_dir.parent.mkdir(parents=True, exist_ok=True)
    _chown_user(fleet_dir.parent, user)
    if repo_spec.startswith(("https://", "git@")):
        with ui.Spinner(t("fl_cloning", repo=repo_spec)):
            res = _run_as_user(user, user_home, ["git", "clone", "--", repo_spec, str(fleet_dir)], capture=True, timeout=45)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "git clone failed").strip())
        return True

    with ui.Spinner(t("fl_cloning", repo=repo_spec)):
        res = _run_as_user(user, user_home, ["gh", "repo", "clone", repo_spec, str(fleet_dir)], capture=True, timeout=45)
    if res.returncode == 0:
        return True

    # Repo may not exist yet — ask outside Spinner to create a private repository via gh
    chk = _run_as_user(user, user_home, ["gh", "repo", "view", repo_spec], capture=True, timeout=15)
    if chk.returncode != 0:
        if ui.confirm(t("fl_create_repo_confirm", repo=repo_spec), default=True):
            with ui.Spinner(t("fl_cloning", repo=repo_spec)):
                cr = _run_as_user(
                    user, user_home,
                    ["gh", "repo", "create", repo_spec, "--private", "--description", "Private SSH server inventory (host names, IPs and public keys only)"],
                    capture=True, timeout=30,
                )
                if cr.returncode != 0:
                    raise RuntimeError((cr.stderr or cr.stdout or "gh repo create failed").strip())
                fleet_dir.mkdir(parents=True, exist_ok=True)
                _chown_user(fleet_dir, user)
                _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "init", "-b", "main"], capture=True, timeout=10)
                remote_url = f"git@github.com:{repo_spec}.git"
                _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "remote", "add", "origin", remote_url], capture=True, timeout=10)
            return True
    raise RuntimeError((res.stderr or res.stdout or "Could not clone fleet repository").strip())


def _commit_and_push_fleet(user: str, user_home: Path, fleet_dir: Path, paths: list[str], message: str) -> None:
    """Commit only explicit safe files and push to origin (with 1 rebase retry on concurrent push)."""
    gname, gmail = _read_git_identity(user, user_home)
    if not (gname and gmail):
        gname, gmail = _sync_git_identity_from_gh(user, user_home)
    if not gname:
        _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "config", "user.name", user], capture=True, timeout=5)
    if not gmail:
        _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "config", "user.email", f"{user}@{socket.gethostname()}"], capture=True, timeout=5)

    _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "add", "-A", "--", *paths], capture=True, timeout=15)
    st = _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "status", "--porcelain", "--", *paths], capture=True, timeout=10)
    if not (st.stdout or "").strip():
        return
    cm = _run_as_user(
        user, user_home,
        ["git", "-C", str(fleet_dir), "commit", "-m", message, "--", *paths],
        capture=True, timeout=15,
    )
    if cm.returncode != 0:
        raise RuntimeError((cm.stderr or cm.stdout or "git commit failed").strip())
    push = _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "push", "-u", "origin", "HEAD"], capture=True, timeout=30)
    if push.returncode != 0:
        _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "pull", "--rebase"], capture=True, timeout=30)
        push2 = _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "push", "-u", "origin", "HEAD"], capture=True, timeout=30)
        if push2.returncode != 0:
            raise RuntimeError((push2.stderr or push2.stdout or "git push failed").strip())


def run_fleet_sync(data_dir: Path = REPO_ROOT, *, pull: bool = True, quiet: bool = False) -> tuple[bool, int, int]:
    """Pull latest fleet repo and sync ~/.ssh/servers.conf + fenced ~/.ssh/authorized_keys."""
    d_dir = data_dir or resolve_data_dir(REPO_ROOT)
    actor = _resolve_actor(d_dir)
    if not actor:
        return False, 0, 0
    user, user_home = actor
    st = load_server_state(d_dir)
    repo_spec = str(st.get("fleet_repo") or "").strip()
    fleet_dir = _resolve_fleet_dir(d_dir, user_home, repo_spec)
    if not (fleet_dir / ".git").is_dir():
        if not quiet:
            ui.warn(t("fl_not_connected"))
        return False, 0, 0

    if pull:
        pulled = _run_as_user(user, user_home, ["git", "-C", str(fleet_dir), "pull", "--ff-only"], capture=True, timeout=30)
        if pulled.returncode != 0 and not quiet:
            ui.warn(t("fl_pull_warn", err=(pulled.stderr or pulled.stdout or "offline").strip().splitlines()[-1]))

    servers_file = fleet_dir / "servers.conf"
    servers = sync_ssh_config_and_servers(user_home, servers_file, user=user) if servers_file.is_file() else []
    keys_count = sync_fleet_authorized_keys(user_home, fleet_dir / "keys", user=user)
    return True, len(servers), keys_count


def get_fleet_badge(data_dir: Path = REPO_ROOT) -> str:
    """Fast local status badge for Settings menu (zero network calls)."""
    st = load_server_state(data_dir)
    alias = str(st.get("fleet_alias") or "").strip()
    repo = str(st.get("fleet_repo") or "").strip()
    if alias:
        return alias
    if repo:
        return repo
    return ""


def register_this_server(repo_root: Path, data_dir: Path, *, force_rename: bool = False) -> bool:
    """Interactive 1-click registration of this server into the private SSH fleet repo."""
    actor = _resolve_actor(data_dir)
    if not actor:
        ui.err(t("ai_no_user"))
        return False
    user, user_home = actor

    gh_acct = _get_gh_account(user, user_home)
    if not gh_acct:
        ui.info(t("fl_need_gh"))
        if not setup_github_full(data_dir, force_login=True):
            return False

    st = load_server_state(data_dir)
    default_repo = str(st.get("fleet_repo") or "").strip()

    if force_rename and default_repo:
        repo_spec = default_repo
    else:
        repo_spec = ui.prompt_text(
            t("fl_repo_prompt"),
            default=default_repo,
            validator=lambda v: None if is_valid_repo_spec(v) else t("ai_repo_err"),
        )
    fleet_dir = _resolve_fleet_dir(data_dir, user_home, repo_spec)

    _ensure_local_clone(user, user_home, repo_spec, fleet_dir)

    pub_key = ensure_server_ssh_key(user, user_home)
    pub_ip = detect_public_ipv4()
    ssh_port = _detect_live_ssh_port(data_dir)

    servers_file = fleet_dir / "servers.conf"
    cur_text = servers_file.read_text(encoding="utf-8", errors="replace") if servers_file.is_file() else ""
    existing_entries = parse_servers_conf(cur_text)
    same_ip = next((e["alias"] for e in existing_entries if pub_ip and e.get("hostname") == pub_ip), "")

    rename_from = ""
    if same_ip and not force_rename:
        alias = same_ip
        ui.ok(t("fl_found_existing", alias=alias))
    else:
        default_alias = str(st.get("fleet_alias") or same_ip or socket.gethostname().split(".")[0]).strip()
        if not is_valid_fleet_alias(default_alias):
            default_alias = "vps-1"
        alias = ui.prompt_text(
            t("fl_alias_prompt"),
            default=default_alias,
            validator=lambda v: None if is_valid_fleet_alias(v) else t("fl_alias_err"),
        )
        if same_ip and same_ip != alias:
            if force_rename or ui.confirm(t("fl_rename_confirm", old=same_ip, new=alias), default=True):
                rename_from = same_ip

    host_addr = pub_ip or ui.prompt_text(t("fl_ip_prompt"), default=socket.gethostname())
    if not is_valid_port(str(ssh_port)):
        ssh_port = 22

    # Ensure safe .gitignore, servers.conf, and keys/<alias>.pub
    gitignore = fleet_dir / ".gitignore"
    if not gitignore.is_file():
        _atomic_write(gitignore, _SAFE_GITIGNORE, 0o644, user=user)

    new_conf = upsert_server_in_conf(
        cur_text,
        alias=alias,
        hostname=host_addr,
        user=user,
        port=ssh_port,
        rename_from=rename_from,
    )
    _atomic_write(servers_file, new_conf, 0o644, user=user)

    keys_dir = fleet_dir / "keys"
    keys_dir.mkdir(parents=True, exist_ok=True)
    _chown_user(keys_dir, user)
    if rename_from and (keys_dir / f"{rename_from}.pub").is_file():
        (keys_dir / f"{rename_from}.pub").unlink(missing_ok=True)
    norm = _normalize_pubkey(pub_key, fallback_comment=alias)
    if not norm:
        raise RuntimeError("Invalid local SSH public key.")
    pub_path = keys_dir / f"{alias}.pub"
    _atomic_write(pub_path, norm[1] + "\n", 0o644, user=user)

    commit_paths = ["servers.conf", "keys", ".gitignore"]
    with ui.Spinner(t("fl_pushing", alias=alias)):
        _commit_and_push_fleet(user, user_home, fleet_dir, commit_paths, f"Register {alias} in SSH fleet")

    st["fleet_repo"] = repo_spec
    st["fleet_alias"] = alias
    st["fleet_dir"] = str(fleet_dir)
    save_server_state(data_dir, st, user=user)

    with ui.Spinner(t("fl_syncing")):
        _, srv_cnt, key_cnt = run_fleet_sync(data_dir, pull=False, quiet=True)

    timer_ok = False
    if os.geteuid() == 0:
        timer_ok = enable_fleet_sync_timer(repo_root, data_dir)
        if not shutil.which("lazyssh"):
            try:
                with ui.Spinner(t("fl_installing_lazyssh")):
                    install_lazyssh()
            except Exception:
                pass

    ui.ok(t("fl_registered", alias=alias, servers=srv_cnt, keys=key_cnt))
    if timer_ok:
        ui.ok(t("fl_timer_enabled"))

    entries = parse_servers_conf(new_conf)
    preview = [f"  ssh {e['alias']}  ({e['user']}@{e['hostname']})" for e in entries[:12]]
    if shutil.which("lazyssh"):
        preview.extend(["", f"  {t('fl_lazyssh_tip')}"])
    if preview:
        ui.note_box(t("fl_ready_title"), preview)
    return True


def remove_fleet_server(data_dir: Path) -> bool:
    """Remove a server alias & its public key from the fleet repo and re-sync locally."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return False
    user, user_home = actor
    st = load_server_state(data_dir)
    fleet_dir = _resolve_fleet_dir(data_dir, user_home, str(st.get("fleet_repo") or ""))
    servers_file = fleet_dir / "servers.conf"
    if not servers_file.is_file():
        ui.info(t("fl_not_connected"))
        return False

    cur_text = servers_file.read_text(encoding="utf-8", errors="replace")
    entries = parse_servers_conf(cur_text)
    if not entries:
        ui.info(t("fl_empty"))
        return False

    opts = [(e["alias"], ui.ico("remove", f"{e['alias']} · {e['hostname']}")) for e in entries]
    opts.append(("back", ui.ico("back", t("back"))))
    picked = ui.select(t("fl_remove_prompt"), opts, allow_cancel=True)
    if picked in (None, "back"):
        return False
    if not ui.confirm(t("fl_remove_confirm", alias=picked), default=False):
        return False

    new_conf = remove_server_from_conf(cur_text, picked)
    _atomic_write(servers_file, new_conf, 0o644, user=user)
    pub_path = fleet_dir / "keys" / f"{picked}.pub"
    if pub_path.is_file():
        pub_path.unlink(missing_ok=True)

    with ui.Spinner(t("fl_pushing", alias=picked)):
        _commit_and_push_fleet(user, user_home, fleet_dir, ["servers.conf", "keys"], f"Remove {picked} from SSH fleet")

    if st.get("fleet_alias") == picked:
        st.pop("fleet_alias", None)
        save_server_state(data_dir, st, user=user)

    run_fleet_sync(data_dir, pull=False, quiet=True)
    ui.ok(t("fl_removed", alias=picked))
    return True


def show_fleet_list(data_dir: Path) -> None:
    actor = _resolve_actor(data_dir)
    if not actor:
        return
    _, user_home = actor
    st = load_server_state(data_dir)
    fleet_dir = _resolve_fleet_dir(data_dir, user_home, str(st.get("fleet_repo") or ""))
    servers_file = fleet_dir / "servers.conf"
    if not servers_file.is_file():
        ui.info(t("fl_not_connected"))
        return
    entries = parse_servers_conf(servers_file.read_text(encoding="utf-8", errors="replace"))
    keys_dir = fleet_dir / "keys"
    if not entries:
        ui.info(t("fl_empty"))
        return
    lines: list[str] = []
    for e in entries:
        has_key = (keys_dir / f"{e['alias']}.pub").is_file()
        dot = "●" if has_key else "○"
        port_s = f":{e['port']}" if e.get("port") and e["port"] != "22" else ""
        lines.append(f"  {dot} ssh {e['alias']:<20} {e['user']}@{e['hostname']}{port_s}")
    ui.note_box(t("fl_list_title"), lines)


def action_fleet_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    """Interactive My Servers (SSH Fleet Mesh) menu."""
    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        st = load_server_state(d_dir)
        repo = str(st.get("fleet_repo") or "").strip()
        alias = str(st.get("fleet_alias") or "").strip()
        timer_on = is_fleet_timer_active()

        actor = _resolve_actor(d_dir)
        srv_cnt, key_cnt = 0, 0
        if actor and repo:
            _, uhome = actor
            fdir = _resolve_fleet_dir(d_dir, uhome, repo)
            if (fdir / "servers.conf").is_file():
                srv_cnt = len(parse_servers_conf((fdir / "servers.conf").read_text(encoding="utf-8", errors="replace")))
            if (fdir / "keys").is_dir():
                key_cnt = len(list((fdir / "keys").glob("*.pub")))
            ui.note_box(t("fl_menu_title"), [
                f"{ui.icon('github')}  {t('fl_card_repo')}: {repo}",
                f"{ui.icon('server')}  {t('fl_card_self')}: {alias or '—'}",
                f"{ui.icon('key')}  {t('fl_card_counts', servers=srv_cnt, keys=key_cnt)}",
            ])

        opts: list[tuple[str, str]] = []
        if repo and srv_cnt > 0:
            opts.append(("lazyssh", ui.ico("terminal", t("fl_act_lazyssh"))))
        opts.append(("register", f"{'●' if alias else '○'} {ui.ico('server', t('fl_act_register'))}" + (f" · {alias}" if alias else "")))
        if repo:
            if alias:
                opts.append(("rename", ui.ico("tune", t("fl_act_rename"))))
            opts.append(("sync", ui.ico("sync", t("fl_act_sync"))))
            opts.append(("list", ui.ico("status", t("fl_act_list", count=srv_cnt))))
            opts.append(("timer", f"{'●' if timer_on else '○'} {ui.ico('update', t('fl_act_timer', state=t('sec_on') if timer_on else t('sec_off')))}"))
            opts.append(("remove", ui.ico("remove", t("fl_act_remove"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("fl_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "lazyssh":
                if not shutil.which("lazyssh") and os.geteuid() == 0:
                    with ui.Spinner(t("fl_installing_lazyssh")):
                        install_lazyssh()
                run_fleet_sync(d_dir, pull=False, quiet=True)
                if actor and shutil.which("lazyssh"):
                    _run_as_user(actor[0], actor[1], ["lazyssh"], capture=False)
                else:
                    ui.warn("lazyssh is not installed.")
                    ui.pause()
            elif choice == "register":
                register_this_server(repo_root, d_dir, force_rename=False)
                ui.pause()
            elif choice == "rename":
                register_this_server(repo_root, d_dir, force_rename=True)
                ui.pause()
            elif choice == "sync":
                if not shutil.which("lazyssh") and os.geteuid() == 0:
                    try:
                        with ui.Spinner(t("fl_installing_lazyssh")):
                            install_lazyssh()
                    except Exception:
                        pass
                with ui.Spinner(t("fl_syncing")):
                    ok, s_cnt, k_cnt = run_fleet_sync(d_dir, pull=True, quiet=False)
                if ok:
                    ui.ok(t("fl_synced", servers=s_cnt, keys=k_cnt))
                ui.pause()
            elif choice == "list":
                show_fleet_list(d_dir)
                ui.pause()
            elif choice == "timer":
                if os.geteuid() != 0:
                    ui.err(t("need_root"))
                elif timer_on:
                    disable_fleet_sync_timer()
                    ui.ok(t("fl_timer_disabled"))
                else:
                    enable_fleet_sync_timer(repo_root, d_dir)
                    ui.ok(t("fl_timer_enabled"))
            elif choice == "remove":
                remove_fleet_server(d_dir)
                ui.pause()
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
