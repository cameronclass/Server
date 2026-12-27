#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Global CLI Installer (macOS, Linux PC, and Linux VPS)
# ==============================================================================

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$REPO_DIR" == *[[:space:]]* ]]; then
  echo "Install path must not contain whitespace: $REPO_DIR" >&2
  exit 1
fi

# Ensure python3 is present on minimal Ubuntu/Debian VPS images when run as root
if ! command -v python3 >/dev/null 2>&1; then
  if [ "$EUID" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3 curl ca-certificates >/dev/null
  else
    echo "Python 3.9+ is required. Install python3 and re-run ./install.sh" >&2
    exit 1
  fi
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || {
  echo "Python 3.9 or newer is required." >&2
  exit 1
}

chmod +x "${REPO_DIR}/cli/main.py" "${REPO_DIR}/install.sh"
chmod +x "${REPO_DIR}/system/"*.sh "${REPO_DIR}/stack/backup/"*.sh "${REPO_DIR}/stack/backup/backup-failure.py" 2>/dev/null || true

if [ "$EUID" -eq 0 ] || [ -w /usr/local/bin ]; then
  TARGET_DIR="/usr/local/bin"
else
  TARGET_DIR="${HOME}/.local/bin"
  mkdir -p "$TARGET_DIR"
fi

TARGET_BIN="${TARGET_DIR}/serverup"
cat > "$TARGET_BIN" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export SERVERUP_HOME="${REPO_DIR}"
exec python3 "${REPO_DIR}/cli/main.py" "\$@"
EOF
chmod 755 "$TARGET_BIN"

echo "✓ Installed serverup -> ${TARGET_BIN}"
if [[ ":${PATH}:" != *":${TARGET_DIR}:"* ]]; then
  echo "  Add to your shell profile to run 'serverup' from any folder:"
  echo "    export PATH=\"${TARGET_DIR}:\$PATH\""
fi
echo "  Run: serverup"
