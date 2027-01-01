#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Clean Minimal Terminal Shell (zsh + Starship + 2 lightweight plugins),
#            Optional Zero-Dependency SSH MOTD & Role-Based Home Folder Provisioning
# ==============================================================================
# Usage:
#   sudo system/shell.sh <user> [--style nerd|plain] [--folders Server,Github] [--folders-only] [--motd]
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0 <user> [options]" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_USER="${1:-}"
shift || true

STYLE="nerd"
FOLDERS=""
FOLDERS_ONLY=0
INSTALL_MOTD=0
DISABLE_MOTD=0
MOTD_ONLY=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --style)        STYLE="${2:-nerd}"; shift 2 ;;
    --folders)      FOLDERS="${2:-}"; shift 2 ;;
    --folders-only) FOLDERS_ONLY=1; shift ;;
    --motd)         INSTALL_MOTD=1; DISABLE_MOTD=0; shift ;;
    --no-motd)      DISABLE_MOTD=1; INSTALL_MOTD=0; shift ;;
    --motd-only)    MOTD_ONLY=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

[[ "$TARGET_USER" != "root" && "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || {
  echo "Invalid target user: ${TARGET_USER}" >&2
  exit 1
}
[[ "$STYLE" == "nerd" || "$STYLE" == "plain" ]] || {
  echo "Invalid style (use nerd or plain): ${STYLE}" >&2
  exit 1
}

id "$TARGET_USER" >/dev/null 2>&1 || {
  echo "User does not exist: ${TARGET_USER}" >&2
  exit 1
}

USER_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
USER_GROUP=$(id -gn "$TARGET_USER")

[[ "$USER_HOME" = /* && "$USER_HOME" != / && -d "$USER_HOME" && ! -L "$USER_HOME" ]] || {
  echo "Unsafe home directory: ${USER_HOME}" >&2
  exit 1
}

ensure_user_dir() {
  local dir="$1"
  [[ ! -L "$dir" ]] || { echo "Refusing symlinked directory: ${dir}" >&2; exit 1; }
  mkdir -p "$dir"
  chown -h "${TARGET_USER}:${USER_GROUP}" "$dir"
}

run_as_user_write() {
  local target="$1"
  [[ ! -L "$target" ]] || { echo "Refusing symlink: ${target}" >&2; exit 1; }
  runuser -u "$TARGET_USER" -- env -i HOME="$USER_HOME" USER="$TARGET_USER" PATH="/usr/local/bin:/usr/bin:/bin" \
    bash -eo pipefail -c 'cat > "$1" && chmod 644 "$1"' -- "$target"
}

validate_folder_name() {
  local name="$1"
  [[ "$name" != "." && "$name" != ".." && "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]]
}

if [ -n "$FOLDERS" ]; then
  IFS=',' read -ra _folder_list <<< "$FOLDERS"
  for folder in "${_folder_list[@]}"; do
    [ -n "$folder" ] || continue
    validate_folder_name "$folder" || {
      echo "Unsupported home folder name: ${folder}" >&2
      exit 1
    }
    ensure_user_dir "${USER_HOME}/${folder}"
  done
fi

if [ "$FOLDERS_ONLY" -eq 1 ]; then
  echo "OK home folders ready for ${TARGET_USER}"
  exit 0
fi

apply_motd_state() {
  local motd_script="/etc/update-motd.d/99-serverup"
  if [ "$INSTALL_MOTD" -eq 1 ]; then
    # Silence ALL default Ubuntu/Debian MOTD noise scripts so only the clean serverup passport shows on SSH login
    for spam in /etc/update-motd.d/*; do
      [ -e "$spam" ] || continue
      [ "$(basename "$spam")" = "99-serverup" ] && continue
      chmod -x "$spam" 2>/dev/null || true
    done
    if [ -f /etc/motd ] && [ ! -L /etc/motd ]; then
      : > /etc/motd
    fi
    mkdir -p /etc/update-motd.d
    local sysinfo_script="${ROOT_DIR}/cli/sysinfo.py"
    cat > "$motd_script" <<EOF
#!/usr/bin/env bash
if [ -r "${sysinfo_script}" ] && command -v python3 >/dev/null 2>&1; then
  python3 "${sysinfo_script}" --motd 2>/dev/null || true
fi
EOF
    chmod 755 "$motd_script"
  elif [ "$DISABLE_MOTD" -eq 1 ]; then
    rm -f "$motd_script"
  fi
}

if [ "$MOTD_ONLY" -eq 1 ]; then
  apply_motd_state
  echo "OK SSH MOTD updated"
  exit 0
fi

export DEBIAN_FRONTEND=noninteractive
echo "[1/3] Installing zsh & plugins..."
apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
apt-get -o DPkg::Lock::Timeout=120 install -y zsh zsh-autosuggestions zsh-syntax-highlighting curl ca-certificates >/dev/null

echo "[2/3] Installing Starship prompt..."
if ! command -v starship >/dev/null 2>&1; then
  tmp_installer=$(mktemp)
  trap 'rm -f "$tmp_installer"' EXIT
  curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
    https://starship.rs/install.sh -o "$tmp_installer"
  sh "$tmp_installer" -y >/dev/null
  rm -f "$tmp_installer"
  trap - EXIT
fi

if ! command -v lazyssh >/dev/null 2>&1; then
  lssh_arch=""
  case "$(uname -m)" in
    x86_64|amd64)  lssh_arch="x86_64" ;;
    aarch64|arm64) lssh_arch="arm64" ;;
  esac
  if [ -n "$lssh_arch" ]; then
    lssh_tmp=$(mktemp -d)
    (
      set -e
      tag=$(curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 8 --max-time 15 \
        https://api.github.com/repos/Adembc/lazyssh/releases/latest 2>/dev/null \
        | sed -n 's/.*"tag_name":[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1 || true)
      tag="${tag:-v0.3.0}"
      asset="lazyssh_Linux_${lssh_arch}.tar.gz"
      base="https://github.com/Adembc/lazyssh/releases/download/${tag}"
      curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 "${base}/${asset}" -o "${lssh_tmp}/${asset}"
      curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 20 "${base}/checksums.txt" -o "${lssh_tmp}/checksums.txt"
      expected=$(awk -v f="$asset" '$2 == f || $2 == ("*" f) {print $1; exit}' "${lssh_tmp}/checksums.txt")
      actual=$(sha256sum "${lssh_tmp}/${asset}" | awk '{print $1}')
      [ -n "$expected" ] && [ "$expected" = "$actual" ]
      tar -xzf "${lssh_tmp}/${asset}" -C "$lssh_tmp" lazyssh
      install -m 0755 "${lssh_tmp}/lazyssh" /usr/local/bin/lazyssh
    ) >/dev/null 2>&1 || true
    rm -rf "$lssh_tmp"
  fi
fi

ensure_user_dir "${USER_HOME}/.config"
ensure_user_dir "${USER_HOME}/.cache"
ensure_user_dir "${USER_HOME}/.cache/zsh"
ensure_user_dir "${USER_HOME}/.local"
ensure_user_dir "${USER_HOME}/.local/bin"

echo "[3/3] Writing Starship & zsh configuration..."
STARSHIP_CONF="${USER_HOME}/.config/starship.toml"
[[ ! -L "$STARSHIP_CONF" ]] || { echo "Refusing symlink: ${STARSHIP_CONF}" >&2; exit 1; }

if [ "$STYLE" = "nerd" ]; then
  # Crisp Nerd Font icons (zero color emojis). Recommended font: JetBrainsMono Nerd Font.
  run_as_user_write "$STARSHIP_CONF" <<'EOF'
# serverup — Crisp Nerd Font Starship preset (zero color emojis)
# Recommended terminal font: JetBrainsMono Nerd Font
add_newline = true
scan_timeout = 30
command_timeout = 500

format = """
$os$username$hostname$directory$git_branch$git_status$cmd_duration
$character"""

[os]
disabled = false
style = "bold cyan"
format = "[$symbol]($style) "

[os.symbols]
Ubuntu = "\uf31b"
Debian = "\uf306"
Linux = "\uf17c"
Alpine = "\uf300"

[username]
show_always = true
style_user = "bold cyan"
style_root = "bold red"
format = "[$user]($style)"

[hostname]
ssh_only = false
style = "dim white"
format = "[@$hostname]($style) "

[directory]
style = "bold blue"
truncation_length = 3
truncate_to_repo = true
read_only = " \uf023"
format = "[\uf07c $path]($style)[$read_only](red) "

[git_branch]
symbol = "\ue0a0 "
style = "bold purple"
format = "[$symbol$branch]($style) "

[git_status]
style = "yellow"
format = "([$all_status$ahead_behind]($style) )"
conflicted = "!"
ahead = "↑${count}"
behind = "↓${count}"
diverged = "↕"
untracked = "?"
stashed = "*"
modified = "~"
staged = "+"
renamed = "»"
deleted = "×"

[cmd_duration]
min_time = 2000
style = "dim yellow"
format = "[$duration]($style) "

[character]
success_symbol = "[❯](bold green)"
error_symbol = "[❯](bold red)"
EOF
else
  # Universal crisp geometric Unicode preset (works cleanly without Nerd Fonts, zero emojis).
  run_as_user_write "$STARSHIP_CONF" <<'EOF'
# serverup — Crisp plain-geometric Starship preset (zero emojis, no Nerd Font required)
add_newline = true
scan_timeout = 30
command_timeout = 500

format = """
$username$hostname$directory$git_branch$git_status$cmd_duration
$character"""

[username]
show_always = true
style_user = "bold cyan"
style_root = "bold red"
format = "[◆ $user]($style)"

[hostname]
ssh_only = false
style = "dim white"
format = "[@$hostname]($style) "

[directory]
style = "bold blue"
truncation_length = 3
truncate_to_repo = true
format = "[$path]($style) "

[git_branch]
symbol = "git:"
style = "bold purple"
format = "[$symbol$branch]($style) "

[git_status]
style = "yellow"
format = "([$all_status$ahead_behind]($style) )"
conflicted = "!"
ahead = "↑${count}"
behind = "↓${count}"
diverged = "↕"
untracked = "?"
stashed = "*"
modified = "~"
staged = "+"
renamed = "»"
deleted = "×"

[cmd_duration]
min_time = 2000
style = "dim yellow"
format = "[$duration]($style) "

[character]
success_symbol = "[❯](bold green)"
error_symbol = "[❯](bold red)"
EOF
fi

upsert_block() {
  local file="$1" begin="$2" end="$3" content="$4"
  [[ ! -L "$file" ]] || { echo "Refusing symlink: ${file}" >&2; exit 1; }
  runuser -u "$TARGET_USER" -- env -i HOME="$USER_HOME" USER="$TARGET_USER" PATH="/usr/local/bin:/usr/bin:/bin" \
    python3 - "$file" "$begin" "$end" "$content" <<'PY'
import os, pathlib, sys, tempfile
path = pathlib.Path(sys.argv[1])
if path.is_symlink() or path.parent.is_symlink():
    raise SystemExit(f"Refusing symlink: {path}")
begin, end, block = sys.argv[2], sys.argv[3], sys.argv[4]
text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
out, skipping = [], False
for line in text.splitlines():
    if line.strip() == begin:
        skipping = True
        continue
    if skipping and line.strip() == end:
        skipping = False
        continue
    if not skipping:
        out.append(line)
while out and not out[-1].strip():
    out.pop()
if out:
    out.append("")
out.append(begin)
out.extend(block.splitlines())
out.append(end)
fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp_name, path)
except Exception:
    pathlib.Path(tmp_name).unlink(missing_ok=True)
    raise
PY
}

PATH_BLOCK='export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"'
upsert_block "${USER_HOME}/.zshenv" "# BEGIN serverup path" "# END serverup path" "$PATH_BLOCK"

ZSHRC_BLOCK=$(cat <<'EOF'
[[ -o interactive ]] || return

HISTFILE="${HOME}/.cache/zsh/history"
HISTSIZE=10000
SAVEHIST=10000
setopt APPEND_HISTORY SHARE_HISTORY HIST_IGNORE_DUPS HIST_IGNORE_SPACE

autoload -Uz compinit
compinit -d "${HOME}/.cache/zsh/zcompdump"

[ -r /usr/share/zsh-autosuggestions/zsh-autosuggestions.zsh ] && source /usr/share/zsh-autosuggestions/zsh-autosuggestions.zsh
[ -r /usr/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh ] && source /usr/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh

command -v starship >/dev/null 2>&1 && eval "$(starship init zsh)"
EOF
)
upsert_block "${USER_HOME}/.zshrc" "# BEGIN serverup shell" "# END serverup shell" "$ZSHRC_BLOCK"

apply_motd_state

ZSH_BIN=$(command -v zsh)
chsh -s "$ZSH_BIN" "$TARGET_USER" >/dev/null 2>&1 || usermod -s "$ZSH_BIN" "$TARGET_USER"

echo "OK zsh + Starship (${STYLE}) ready for ${TARGET_USER}"
