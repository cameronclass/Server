#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Self-Contained Installer & Bootstrapper (VPS, macOS, Linux PC)
# ==============================================================================
# One-liner on a fresh VPS:
#   curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
# One-liner on macOS / Linux PC:
#   curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
# Local repo install:
#   ./install.sh
# ==============================================================================

SERVERUP_REPO_URL="${SERVERUP_REPO_URL:-https://github.com/cameronclass/Server.git}"
SERVERUP_BRANCH="${SERVERUP_BRANCH:-main}"

wait_for_apt() {
  if command -v fuser >/dev/null 2>&1; then
    while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
      sleep 2
    done
  fi
}

ensure_prereqs() {
  local missing=()
  command -v git >/dev/null 2>&1 || missing+=(git)
  command -v python3 >/dev/null 2>&1 || missing+=(python3)
  command -v curl >/dev/null 2>&1 || missing+=(curl)

  if [ "${#missing[@]}" -gt 0 ]; then
    if [ "$EUID" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
      echo "Installing prerequisites (${missing[*]})..."
      wait_for_apt
      DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates "${missing[@]}" >/dev/null
    else
      echo "Missing required tools: ${missing[*]}. Install them and re-run." >&2
      exit 1
    fi
  fi

  python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || {
    echo "Python 3.9 or newer is required." >&2
    exit 1
  }
}

main() {
  ensure_prereqs

  local repo_dir="" local_mode=0
  local script_path="${BASH_SOURCE[0]:-}"
  if [ -n "$script_path" ] && [ -f "$script_path" ]; then
    local candidate
    candidate="$(cd "$(dirname "$script_path")" && pwd)"
    if [ -f "${candidate}/cli/main.py" ] && [ -f "${candidate}/compose.yml" ]; then
      repo_dir="$candidate"
      local_mode=1
    fi
  fi

  if [ "$local_mode" -eq 0 ]; then
    if [ "$EUID" -eq 0 ]; then
      repo_dir="${SERVERUP_INSTALL_DIR:-/opt/serverup}"
    else
      repo_dir="${SERVERUP_INSTALL_DIR:-${HOME}/.serverup}"
    fi

    if [ -d "${repo_dir}/.git" ]; then
      echo "Updating serverup in ${repo_dir}..."
      git -C "$repo_dir" -c core.fileMode=false fetch --depth 1 origin "$SERVERUP_BRANCH" >/dev/null 2>&1 || true
      git -C "$repo_dir" -c core.fileMode=false pull --ff-only origin "$SERVERUP_BRANCH" >/dev/null 2>&1 || true
    elif [ -e "$repo_dir" ] && [ -n "$(ls -A "$repo_dir" 2>/dev/null || true)" ]; then
      echo "Target directory already exists and is not a serverup git repo: ${repo_dir}" >&2
      exit 1
    else
      echo "Downloading serverup into ${repo_dir}..."
      git clone --depth 1 --branch "$SERVERUP_BRANCH" "$SERVERUP_REPO_URL" "$repo_dir" >/dev/null
    fi
  fi

  if [[ "$repo_dir" == *[[:space:]]* ]]; then
    echo "Install path must not contain whitespace: ${repo_dir}" >&2
    exit 1
  fi

  chmod +x "${repo_dir}/cli/main.py" "${repo_dir}/install.sh"
  chmod +x "${repo_dir}/system/"*.sh "${repo_dir}/stack/backup/"*.sh "${repo_dir}/stack/backup/backup-failure.py" 2>/dev/null || true

  local target_dir
  if [ "$EUID" -eq 0 ] || [ -w /usr/local/bin ]; then
    target_dir="/usr/local/bin"
  else
    target_dir="${HOME}/.local/bin"
    mkdir -p "$target_dir"
  fi

  local target_bin="${target_dir}/serverup"
  cat > "$target_bin" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export SERVERUP_HOME="${repo_dir}"
exec python3 "${repo_dir}/cli/main.py" "\$@"
EOF
  chmod 755 "$target_bin"

  echo "✓ serverup installed -> ${target_bin}"
  if [[ ":${PATH}:" != *":${target_dir}:"* ]]; then
    echo "  Add to your shell profile to run 'serverup' from any folder:"
    echo "    export PATH=\"${target_dir}:\$PATH\""
  fi

  # When run via `curl ... | bash` in a real terminal, launch the wizard immediately
  if [ "$local_mode" -eq 0 ] && [ "${SERVERUP_NO_RUN:-0}" != "1" ] && [ -t 1 ] && [ -r /dev/tty ]; then
    exec "$target_bin" </dev/tty
  fi
}

main "$@"
