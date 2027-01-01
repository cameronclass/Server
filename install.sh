#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Self-Contained Installer & Bootstrapper (VPS, macOS, Linux PC)
# ==============================================================================
# One-liner on a fresh VPS:
#   curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
# Pinned release version:
#   curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/v5.2.0/install.sh | sudo bash -s -- --version v5.2.0
# One-liner on macOS / Linux PC:
#   curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
# Local repo install:
#   ./install.sh
# ==============================================================================

SERVERUP_REPO_URL="${SERVERUP_REPO_URL:-https://github.com/cameronclass/Server.git}"
SERVERUP_BRANCH="${SERVERUP_BRANCH:-main}"
SERVERUP_VERSION="${SERVERUP_VERSION:-}"

validate_git_ref() {
  local ref="$1"
  [[ -n "$ref" && "$ref" != -* && "$ref" != *".."* && "$ref" != *"//"* && "$ref" != */ && "$ref" != *. ]] || return 1
  [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$ ]]
}

ensure_prereqs() {
  local missing=()
  command -v git >/dev/null 2>&1 || missing+=(git)
  command -v python3 >/dev/null 2>&1 || missing+=(python3)
  command -v curl >/dev/null 2>&1 || missing+=(curl)

  if [ "${#missing[@]}" -gt 0 ]; then
    if [ "$EUID" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
      echo "Installing prerequisites (${missing[*]})..."
      DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y ca-certificates "${missing[@]}" >/dev/null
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

upgrade_non_git_install() {
  local repo_dir="$1" ref="$2" tmp_dir stage backup
  tmp_dir=$(mktemp -d)
  stage="${tmp_dir}/src"
  backup="${tmp_dir}/backup"
  mkdir -p "$backup"

  if ! git clone --depth 1 --branch "$ref" "$SERVERUP_REPO_URL" "$stage"; then
    rm -rf "$tmp_dir"
    echo "Failed to clone ${SERVERUP_REPO_URL} (ref: ${ref})." >&2
    return 1
  fi

  # Preserve DATA_DIR files (.env, state.json, credentials/, caddy/, reports/)
  local code_items=(cli system stack compose.yml .env.example install.sh README.md README.ru.md ADR.md CHANGELOG.md CONTRIBUTING.md LICENSE)
  local swapped=() item
  for item in "${code_items[@]}"; do
    [ -e "${stage}/${item}" ] || continue
    if [ -e "${repo_dir}/${item}" ]; then
      mv "${repo_dir}/${item}" "${backup}/${item}"
    fi
    if cp -a "${stage}/${item}" "${repo_dir}/${item}"; then
      swapped+=("$item")
    else
      echo "Upgrade copy failed on ${item}; rolling back..." >&2
      rm -rf "${repo_dir:?}/${item}"
      for prev in "${swapped[@]}"; do
        rm -rf "${repo_dir:?}/${prev}"
        [ -e "${backup}/${prev}" ] && mv "${backup}/${prev}" "${repo_dir}/${prev}"
      done
      [ -e "${backup}/${item}" ] && mv "${backup}/${item}" "${repo_dir}/${item}"
      rm -rf "$tmp_dir"
      return 1
    fi
  done
  rm -rf "$tmp_dir"
}

main() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --version)
        SERVERUP_VERSION="${2:-}"
        shift 2 || { echo "--version requires a tag or branch argument." >&2; exit 1; }
        ;;
      --help|-h)
        echo "Usage: install.sh [--version <tag|branch>]"
        exit 0
        ;;
      *)
        echo "Unknown argument: $1" >&2
        exit 1
        ;;
    esac
  done

  local target_ref="${SERVERUP_VERSION:-$SERVERUP_BRANCH}"
  validate_git_ref "$target_ref" || {
    echo "Invalid version or branch ref: ${target_ref}" >&2
    exit 1
  }

  # Warn non-root Linux SSH sessions that might have forgotten `sudo` on a VPS
  if [ "$EUID" -ne 0 ] && [ "$(uname -s)" = "Linux" ] && [ -n "${SSH_CONNECTION:-}${SSH_TTY:-}" ]; then
    echo "Note: Running without sudo over SSH installs PC mode in ~/.serverup." >&2
    echo "      To set up THIS VPS, run with sudo instead: curl -fsSL ... | sudo bash" >&2
  fi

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
      echo "Updating serverup in ${repo_dir} (${target_ref})..."
      if [ -n "$(git -C "$repo_dir" -c core.fileMode=false status --porcelain --untracked-files=no)" ]; then
        echo "Refusing to update dirty git tree in ${repo_dir}. Commit or stash changes first." >&2
        exit 1
      fi
      git -C "$repo_dir" -c core.fileMode=false fetch --depth 1 origin "$target_ref"
      if [ -n "$SERVERUP_VERSION" ] || [[ "$target_ref" == v* ]]; then
        git -C "$repo_dir" -c core.fileMode=false checkout --detach FETCH_HEAD
      else
        git -C "$repo_dir" -c core.fileMode=false checkout -B "$target_ref" FETCH_HEAD
      fi
    elif [ -f "${repo_dir}/cli/main.py" ] && [ -f "${repo_dir}/compose.yml" ]; then
      echo "Upgrading non-git serverup installation in ${repo_dir} (${target_ref})..."
      upgrade_non_git_install "$repo_dir" "$target_ref"
    elif [ -e "$repo_dir" ] && [ -n "$(ls -A "$repo_dir" 2>/dev/null || true)" ]; then
      echo "Target directory already exists and is not a serverup repo: ${repo_dir}" >&2
      exit 1
    else
      echo "Downloading serverup (${target_ref}) into ${repo_dir}..."
      git clone --depth 1 --branch "$target_ref" "$SERVERUP_REPO_URL" "$repo_dir"
    fi
  fi

  if [[ "$repo_dir" == *[[:space:]]* ]]; then
    echo "Install path must not contain whitespace: ${repo_dir}" >&2
    exit 1
  fi

  chmod +x "${repo_dir}/cli/main.py" "${repo_dir}/install.sh"
  chmod +x "${repo_dir}/system/"*.sh 2>/dev/null || true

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
if [ "\${1:-}" = "repair" ] && [ -d "${repo_dir}/.git" ]; then
  ref="\${SERVERUP_BRANCH:-main}"
  git -C "${repo_dir}" -c core.fileMode=false fetch --depth 1 origin "\$ref"
  git -C "${repo_dir}" -c core.fileMode=false checkout -B "\$ref" FETCH_HEAD
  chmod +x "${repo_dir}/cli/main.py" "${repo_dir}/install.sh" 2>/dev/null || true
  chmod +x "${repo_dir}/system/"*.sh 2>/dev/null || true
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import cli.main; print("OK serverup repaired -> v" + cli.VERSION)' "${repo_dir}"
  exit 0
fi
exec python3 "${repo_dir}/cli/main.py" "\$@"
EOF
  chmod 755 "$target_bin"

  echo "OK serverup installed -> ${target_bin}"
  if [[ ":${PATH}:" != *":${target_dir}:"* ]]; then
    echo "  Add to your shell profile to run 'serverup' from any folder:"
    echo "    export PATH=\"${target_dir}:\$PATH\""
  fi

  # When run via `curl ... | bash` in a real terminal, clear installer noise and launch cleanly
  if [ "$local_mode" -eq 0 ] && [ "${SERVERUP_NO_RUN:-0}" != "1" ] && [ -t 1 ] && [ -r /dev/tty ]; then
    if [ "${SERVERUP_NO_CLEAR:-0}" != "1" ]; then
      printf '\033[2J\033[3J\033[H'
    fi
    exec "$target_bin" </dev/tty
  fi
}

main "$@"
