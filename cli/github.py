"""Full & scoped GitHub + Git setup for Linux VPS users (gh device login, SSH keys, git identity)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess

from cli import ui
from cli.actions import require_root, run_cmd
from cli.i18n import t
from cli.state import REPO_ROOT, atomic_write_text, get_server_user, get_user_home, resolve_data_dir

# Official GitHub Ed25519 SSH host key (https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)
GITHUB_ED25519_HOST_KEY = (
    "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
)


def _user_env_prefix(user: str, user_home: Path) -> list[str]:
    return [
        "runuser", "-u", user, "--", "env", "-i",
        f"HOME={user_home}",
        f"USER={user}",
        f"LOGNAME={user}",
        f"TERM={os.environ.get('TERM', 'xterm-256color')}",
        f"PATH={user_home}/.local/bin:{user_home}/.npm-global/bin:/usr/local/bin:/usr/bin:/bin",
    ]


def _run_as_user(
    user: str,
    user_home: Path,
    cmd: list[str],
    *,
    capture: bool = True,
    check: bool = False,
    timeout: int | None = None,
) -> subprocess.CompletedProcess:
    full_cmd = [*_user_env_prefix(user, user_home), *cmd] if (os.geteuid() == 0 and user and user != "root") else list(cmd)
    res = subprocess.run(full_cmd, capture_output=capture, text=True, check=False, timeout=timeout)
    if check and res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    return res


def _resolve_actor(data_dir: Path) -> tuple[str, Path] | None:
    user = get_server_user(data_dir)
    if user:
        uhome = get_user_home(user)
        if uhome:
            return user, uhome
    if os.geteuid() != 0:
        return os.environ.get("USER", ""), Path.home()
    ui.err(t("ai_no_user"))
    return None


def ensure_gh_installed() -> bool:
    """Install official GitHub CLI (gh) via GitHub's signed apt repository if missing."""
    if shutil.which("gh"):
        return True
    if not require_root():
        return False
    install_script = (
        "set -euo pipefail; "
        "export DEBIAN_FRONTEND=noninteractive; "
        'echo "[1/3] Adding GitHub CLI keyring..."; '
        "install -m 0755 -d /etc/apt/keyrings; "
        "curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 "
        "https://cli.github.com/packages/githubcli-archive-keyring.gpg "
        "-o /etc/apt/keyrings/githubcli-archive-keyring.gpg; "
        "chmod a+r /etc/apt/keyrings/githubcli-archive-keyring.gpg; "
        'echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] '
        'https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list; '
        'echo "[2/3] Updating package index..."; '
        "apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null; "
        'echo "[3/3] Installing gh..."; '
        "apt-get -o DPkg::Lock::Timeout=120 install -y gh >/dev/null"
    )
    ui.run_progress(t("gh_installing"), ["bash", "-c", install_script])
    return bool(shutil.which("gh"))


def ensure_server_ssh_key(user: str, user_home: Path, key_name: str = "id_ed25519") -> str:
    """Ensure ~/.ssh/<key_name> exists (symlink-safe, chmod 600), pin github.com host key, return public key."""
    comment = f"serverup-{key_name}-{socket.gethostname()}"
    if os.geteuid() == 0 and user and user != "root":
        script = (
            'set -euo pipefail; '
            'ssh_dir="$HOME/.ssh"; '
            '[ ! -L "$ssh_dir" ] || { echo "Refusing symlink: $ssh_dir" >&2; exit 1; }; '
            'mkdir -p "$ssh_dir" && chmod 700 "$ssh_dir"; '
            'key="$ssh_dir/$1"; pub="${key}.pub"; kh="$ssh_dir/known_hosts"; '
            '[ ! -L "$key" ] && [ ! -L "$pub" ] && [ ! -L "$kh" ] || { echo "Refusing symlink in ~/.ssh" >&2; exit 1; }; '
            'if [ ! -e "$key" ]; then ssh-keygen -q -t ed25519 -C "$2" -f "$key" -N ""; chmod 600 "$key"; fi; '
            'ssh-keygen -y -P "" -f "$key" > "${pub}.tmp" && chmod 644 "${pub}.tmp" && mv "${pub}.tmp" "$pub"; '
            'touch "$kh" && chmod 644 "$kh"; '
            'grep -Fq "$3" "$kh" || printf "%s\\n" "$3" >> "$kh"; '
            'cat "$pub"'
        )
        res = _run_as_user(
            user, user_home,
            ["bash", "-c", script, "--", key_name, comment, GITHUB_ED25519_HOST_KEY],
            capture=True, check=True,
        )
        return res.stdout.strip()

    ssh_dir = user_home / ".ssh"
    if ssh_dir.is_symlink():
        raise RuntimeError(f"Refusing symlink: {ssh_dir}")
    ssh_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    key_path, pub_path, kh_path = ssh_dir / key_name, ssh_dir / f"{key_name}.pub", ssh_dir / "known_hosts"
    if any(p.is_symlink() for p in (key_path, pub_path, kh_path)):
        raise RuntimeError(f"Refusing symlink inside {ssh_dir}")
    if not key_path.exists():
        run_cmd(["ssh-keygen", "-q", "-t", "ed25519", "-C", comment, "-f", str(key_path), "-N", ""], capture=True)
        os.chmod(key_path, 0o600)
    pub = subprocess.check_output(["ssh-keygen", "-y", "-P", "", "-f", str(key_path)], text=True).strip()
    atomic_write_text(pub_path, pub + "\n", mode=0o644, chown_owner=False)
    existing_kh = kh_path.read_text(encoding="utf-8", errors="ignore") if kh_path.is_file() else ""
    if GITHUB_ED25519_HOST_KEY not in existing_kh:
        atomic_write_text(kh_path, (existing_kh.rstrip("\n") + "\n" if existing_kh.strip() else "") + GITHUB_ED25519_HOST_KEY + "\n", mode=0o644, chown_owner=False)
    return pub


def list_gh_accounts(user: str, user_home: Path) -> list[tuple[str, bool]]:
    """Return [(account_login, is_active), ...] parsed from `gh auth status`."""
    if not shutil.which("gh"):
        return []
    res = _run_as_user(user, user_home, ["gh", "auth", "status"], capture=True, timeout=8)
    combined = (res.stdout or "") + "\n" + (res.stderr or "")
    accounts: list[tuple[str, bool]] = []
    cur: str | None = None
    cur_active = False
    for line in combined.splitlines():
        m = re.search(r"Logged in to github\.com(?:\s+account|\s+as)\s+([A-Za-z0-9-]+)", line)
        if m:
            if cur is not None:
                accounts.append((cur, cur_active))
            cur = m.group(1)
            cur_active = True
            continue
        if cur is not None and "Active account:" in line:
            cur_active = "true" in line.lower()
    if cur is not None:
        accounts.append((cur, cur_active))
    return accounts


def _get_gh_account(user: str, user_home: Path) -> str:
    """Return active authenticated GitHub login for <user>, or '' if not logged in."""
    accts = list_gh_accounts(user, user_home)
    for name, active in accts:
        if active:
            return name
    return accts[0][0] if accts else ""


def get_github_badge(data_dir: Path = REPO_ROOT) -> str:
    """Fast local active GitHub username for menu labels (never makes network calls)."""
    user = get_server_user(data_dir)
    uhome = get_user_home(user) if user else (Path.home() if os.geteuid() != 0 else None)
    if not uhome:
        return ""
    return _get_gh_account(user or os.environ.get("USER", ""), uhome)


def is_github_authenticated(user: str) -> bool:
    """Return True if <user> already has an active gh session on github.com."""
    if not user:
        return False
    uhome = get_user_home(user)
    return bool(uhome and _get_gh_account(user, uhome))


def _test_github_ssh(user: str, user_home: Path) -> tuple[bool, str]:
    """Verify live `ssh -T git@github.com` authentication and return (ok, account)."""
    try:
        res = _run_as_user(
            user, user_home,
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=8", "git@github.com"],
            capture=True, timeout=12,
        )
    except (OSError, subprocess.SubprocessError):
        return False, ""
    out = (res.stdout or "") + "\n" + (res.stderr or "")
    m = re.search(r"Hi\s+([A-Za-z0-9_-]+)!\s+You've successfully authenticated", out)
    if m:
        return True, m.group(1)
    return False, ""


def _read_git_identity(user: str, user_home: Path) -> tuple[str, str]:
    name = _run_as_user(user, user_home, ["git", "config", "--global", "--get", "user.name"], capture=True, timeout=5).stdout.strip()
    email = _run_as_user(user, user_home, ["git", "config", "--global", "--get", "user.email"], capture=True, timeout=5).stdout.strip()
    return name, email


def _sync_git_identity_from_gh(user: str, user_home: Path) -> tuple[str, str]:
    """Populate missing global git user.name and noreply user.email from `gh api user`."""
    cur_name, cur_email = _read_git_identity(user, user_home)
    if cur_name and cur_email:
        return cur_name, cur_email
    res = _run_as_user(user, user_home, ["gh", "api", "user"], capture=True, timeout=10)
    if res.returncode != 0:
        return cur_name, cur_email
    try:
        profile = json.loads(res.stdout)
    except json.JSONDecodeError:
        return cur_name, cur_email
    login = str(profile.get("login") or "").strip()
    uid = profile.get("id")
    gh_name = str(profile.get("name") or login).strip()
    gh_email = f"{uid}+{login}@users.noreply.github.com" if (uid and login) else ""
    if not cur_name and gh_name:
        _run_as_user(user, user_home, ["git", "config", "--global", "user.name", gh_name], capture=True, timeout=5)
        cur_name = gh_name
    if not cur_email and gh_email:
        _run_as_user(user, user_home, ["git", "config", "--global", "user.email", gh_email], capture=True, timeout=5)
        cur_email = gh_email
    return cur_name, cur_email


def _upload_ssh_key_via_gh(user: str, user_home: Path, pub_key: str) -> bool:
    """Idempotently upload ~/.ssh/id_ed25519.pub to GitHub via `gh ssh-key add`."""
    key_parts = pub_key.split()
    key_blob = key_parts[1] if len(key_parts) >= 2 else ""
    if key_blob:
        existing = _run_as_user(user, user_home, ["gh", "ssh-key", "list"], capture=True, timeout=10)
        if existing.returncode == 0 and key_blob in (existing.stdout or ""):
            return True
    title = f"{socket.gethostname()} (serverup)"
    pub_path = str(user_home / ".ssh/id_ed25519.pub")
    add_res = _run_as_user(user, user_home, ["gh", "ssh-key", "add", pub_path, "--title", title], capture=True, timeout=15)
    if add_res.returncode == 0:
        return True
    err_txt = ((add_res.stderr or "") + "\n" + (add_res.stdout or "")).lower()
    return "already in use" in err_txt


def setup_github_full(data_dir: Path = REPO_ROOT, *, force_login: bool = False) -> bool:
    """Full GitHub access via gh web device code + auto SSH key upload + git identity."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return False
    user, user_home = actor

    if not ensure_gh_installed():
        return False

    existing_acct = _get_gh_account(user, user_home)
    need_login = force_login or not existing_acct

    if need_login:
        ui.note_box(t("gh_full_code_title"), [t("gh_full_code_line1"), t("gh_full_code_line2")])
        login_res = _run_as_user(
            user, user_home,
            ["gh", "auth", "login", "--web", "-h", "github.com", "-p", "https", "-s", "admin:public_key,workflow"],
            capture=False,
        )
        if login_res.returncode != 0:
            ui.warn(t("gh_login_cancelled"))
            return False

    with ui.Spinner(t("gh_configuring_git")) as sp:
        sp.update(pct=20)
        pub_key = ensure_server_ssh_key(user, user_home, key_name="id_ed25519")
        sp.update(pct=45)
        key_uploaded = _upload_ssh_key_via_gh(user, user_home, pub_key)
        sp.update(pct=65)
        _run_as_user(user, user_home, ["gh", "config", "set", "git_protocol", "ssh", "-h", "github.com"], capture=True, timeout=8)
        _run_as_user(user, user_home, ["gh", "auth", "setup-git"], capture=True, timeout=8)
        sp.update(pct=80)
        git_name, git_email = _sync_git_identity_from_gh(user, user_home)
        ssh_ok, ssh_user = _test_github_ssh(user, user_home)
        sp.update(pct=100)

    acct = ssh_user or _get_gh_account(user, user_home) or existing_acct or "github.com"
    lines = [
        t("gh_status_acct", account=acct),
        t("gh_status_ssh_ok", account=ssh_user) if ssh_ok else t("gh_status_ssh_fail"),
        t("gh_status_git_id", name=git_name or "—", email=git_email or "—"),
        "",
        t("gh_ready_tip"),
    ]
    if not key_uploaded and not ssh_ok:
        lines.extend(["", t("gh_key_manual_fallback"), f"  {pub_key}"])
    ui.note_box(t("gh_done_title"), lines)
    return True


def switch_github_account(data_dir: Path = REPO_ROOT) -> bool:
    """Switch active gh account among already logged-in accounts and sync Git identity."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return False
    user, user_home = actor
    accts = list_gh_accounts(user, user_home)
    if len(accts) < 2:
        return False
    opts = [(name, f"@{name}" + (f" · {t('gh_active_tag')}" if active else "")) for name, active in accts] + [("back", t("back"))]
    picked = ui.select(t("gh_switch_prompt"), opts, allow_cancel=True)
    if picked in (None, "back"):
        return False
    res = _run_as_user(user, user_home, ["gh", "auth", "switch", "-h", "github.com", "-u", picked], capture=True, timeout=10)
    if res.returncode != 0:
        ui.err((res.stderr or res.stdout or "").strip() or "Failed to switch GitHub account.")
        return False
    _run_as_user(user, user_home, ["gh", "auth", "setup-git"], capture=True, timeout=8)
    _sync_git_identity_from_gh(user, user_home)
    ui.ok(t("gh_switched_ok", account=picked))
    return True


def logout_github_account(data_dir: Path = REPO_ROOT) -> bool:
    """Disconnect a logged-in GitHub account from this server."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return False
    user, user_home = actor
    accts = list_gh_accounts(user, user_home)
    if not accts:
        return False
    target = accts[0][0]
    if len(accts) > 1:
        picked = ui.select(
            t("gh_logout_pick"),
            [(name, f"@{name}") for name, _ in accts] + [("back", t("back"))],
            allow_cancel=True,
        )
        if picked in (None, "back"):
            return False
        target = picked
    if not ui.confirm(t("gh_logout_confirm", account=target), default=False):
        return False
    res = _run_as_user(user, user_home, ["gh", "auth", "logout", "-h", "github.com", "-u", target], capture=True, timeout=10)
    if res.returncode != 0:
        res = _run_as_user(user, user_home, ["gh", "auth", "logout", "-h", "github.com"], capture=True, timeout=10)
    if res.returncode == 0:
        ui.ok(t("gh_logout_ok", account=target))
        return True
    ui.err((res.stderr or res.stdout or "").strip() or "Logout failed.")
    return False


def setup_github_ssh_manual(data_dir: Path = REPO_ROOT) -> bool:
    """Create a write-capable server SSH key without storing a GitHub token, then verify."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return False
    user, user_home = actor

    pub_key = ensure_server_ssh_key(user, user_home, key_name="id_ed25519")
    ui.note_box(t("gh_manual_title"), [
        t("gh_manual_step1"),
        "",
        pub_key,
        "",
        t("gh_manual_step2", host=socket.gethostname()),
    ])

    cur_name, cur_email = _read_git_identity(user, user_home)
    if not cur_name:
        name_val = ui.prompt_text(t("gh_git_name_prompt"), default=user)
        if name_val:
            _run_as_user(user, user_home, ["git", "config", "--global", "user.name", name_val], capture=True, timeout=5)
    if not cur_email:
        email_val = ui.prompt_text(t("gh_git_email_prompt"), default=f"{user}@users.noreply.github.com")
        if email_val:
            _run_as_user(user, user_home, ["git", "config", "--global", "user.email", email_val], capture=True, timeout=5)

    ui.pause()
    with ui.Spinner(t("gh_testing_ssh")):
        ssh_ok, ssh_user = _test_github_ssh(user, user_home)
    if ssh_ok:
        ui.ok(t("gh_status_ssh_ok", account=ssh_user))
    else:
        ui.warn(t("gh_manual_not_yet"))
    return ssh_ok


def action_git_deploy_key(data_dir: Path = REPO_ROOT) -> None:
    """Create a scoped read-only GitHub Deploy Key for a single repository."""
    key_name = ui.prompt_text(
        t("gh_deploy_name_prompt"),
        default="serverup",
        validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", v) else t("gh_deploy_name_err"),
    )
    actor = _resolve_actor(data_dir)
    if not actor:
        return
    user, user_home = actor
    pub = ensure_server_ssh_key(user, user_home, key_name=key_name)
    ui.note_box(t("gh_deploy_title"), [pub, "", t("gh_deploy_hint")])


def show_github_status(data_dir: Path = REPO_ROOT) -> None:
    """Display current gh login, live SSH authentication, and Git commit identity."""
    actor = _resolve_actor(data_dir)
    if not actor:
        return
    user, user_home = actor
    with ui.Spinner(t("gh_checking_status")):
        gh_acct = _get_gh_account(user, user_home)
        ssh_ok, ssh_user = _test_github_ssh(user, user_home)
        git_name, git_email = _read_git_identity(user, user_home)
        has_key = (user_home / ".ssh/id_ed25519.pub").is_file()

    lines = [
        t("gh_status_acct", account=gh_acct) if gh_acct else t("gh_status_no_gh"),
        t("gh_status_ssh_ok", account=ssh_user) if ssh_ok else (t("gh_status_ssh_key_unlinked") if has_key else t("gh_status_ssh_fail")),
        t("gh_status_git_id", name=git_name or "—", email=git_email or "—"),
    ]
    ui.note_box(t("gh_status_title"), lines)


def action_github_menu(data_dir: Path = REPO_ROOT) -> bool:
    """State-aware GitHub & Git menu: shows active account, add/switch/logout, SSH & Deploy Key."""
    d_dir = data_dir or resolve_data_dir(REPO_ROOT)
    while True:
        actor = _resolve_actor(d_dir)
        accts: list[tuple[str, bool]] = []
        git_name, git_email = "", ""
        if actor:
            user, user_home = actor
            accts = list_gh_accounts(user, user_home)
            git_name, git_email = _read_git_identity(user, user_home)
            if accts:
                active = next((n for n, a in accts if a), accts[0][0])
                others = [f"@{n}" for n, a in accts if not a]
                lines = [t("gh_status_acct", account=f"@{active}")]
                if others:
                    lines.append(t("gh_other_accts", accounts=", ".join(others)))
                if git_name or git_email:
                    lines.append(t("gh_status_git_id", name=git_name or "—", email=git_email or "—"))
                ui.note_box(t("gh_menu_title"), lines)

        opts: list[tuple[str, str, str]] = []
        if accts:
            opts.append(("add", ui.ico("plus", t("gh_opt_add_title")), t("gh_opt_add_hint")))
            if len(accts) > 1:
                opts.append(("switch", ui.ico("port", t("gh_opt_switch_title")), ""))
            opts.append(("sync", ui.ico("sync", t("gh_opt_sync_title")), t("gh_opt_sync_hint")))
            opts.append(("logout", ui.ico("logout", t("gh_opt_logout_title")), ""))
            opts.append(("status", ui.ico("check", t("gh_opt_status_title")), ""))
        else:
            opts.append(("full", ui.ico("github", t("gh_opt_full_title")), t("gh_opt_full_hint")))
            opts.append(("ssh", ui.ico("key", t("gh_opt_ssh_title")), t("gh_opt_ssh_hint")))
        opts.append(("deploy", ui.ico("lock", t("gh_opt_deploy_title")), t("gh_opt_deploy_hint")))
        opts.append(("back", ui.ico("back", t("back")), ""))

        choice = ui.select(t("gh_menu_title"), opts, default=0, allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "full":
                setup_github_full(d_dir, force_login=True)
            elif choice == "add":
                setup_github_full(d_dir, force_login=True)
            elif choice == "sync":
                setup_github_full(d_dir, force_login=False)
            elif choice == "switch":
                switch_github_account(d_dir)
            elif choice == "logout":
                logout_github_account(d_dir)
            elif choice == "ssh":
                setup_github_ssh_manual(d_dir)
            elif choice == "deploy":
                action_git_deploy_key(d_dir)
            elif choice == "status":
                show_github_status(d_dir)
            ui.pause()
        except ui.GoBack:
            continue
