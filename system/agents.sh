#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Modular AI Agent Hub Installer, RAM Guardrails, Loopback 24/7
#            systemd Services, Clean Uninstall & Safe Workspace
# ==============================================================================
# Usage:
#   sudo system/agents.sh foundation <user> [--projects-dir <name>]
#   sudo system/agents.sh guardrails <user>
#   sudo system/agents.sh install <user> <tool_id>
#   sudo system/agents.sh uninstall <user> <tool_id>
#   sudo system/agents.sh service <user> <tool_id> <enable|disable|status>
#   sudo system/agents.sh workspace-clone <user> <repo_spec>
#   sudo system/agents.sh workspace-run-installer <user>
#   sudo system/agents.sh skillshare-sync <user>
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0 <cmd> <user> [args...]" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CMD="${1:-}"
TARGET_USER="${2:-}"
shift 2 || { echo "Usage: $0 <cmd> <user> [args...]" >&2; exit 1; }

[[ "$TARGET_USER" != "root" && "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || {
  echo "Invalid target user: ${TARGET_USER}" >&2
  exit 1
}
id "$TARGET_USER" >/dev/null 2>&1 || {
  echo "User does not exist: ${TARGET_USER}" >&2
  exit 1
}

USER_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
USER_UID=$(id -u "$TARGET_USER")
USER_GROUP=$(id -gn "$TARGET_USER")

[[ "$USER_HOME" = /* && "$USER_HOME" != / && -d "$USER_HOME" && ! -L "$USER_HOME" ]] || {
  echo "Unsafe home directory: ${USER_HOME}" >&2
  exit 1
}

USER_PATH="${USER_HOME}/.local/bin:${USER_HOME}/.npm-global/bin:${USER_HOME}/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Standardized non-root execution: clean HOME=$USER_HOME and fail-fast bash -eo pipefail.
run_as_user() {
  local script="$1"
  shift || true
  runuser -u "$TARGET_USER" -- env -i \
    HOME="$USER_HOME" \
    USER="$TARGET_USER" \
    LOGNAME="$TARGET_USER" \
    TERM="${TERM:-xterm-256color}" \
    PATH="$USER_PATH" \
    bash -eo pipefail -c "$script" -- "$@"
}

upsert_path_block() {
  local file="$1"
  [[ ! -L "$file" ]] || return 0
  runuser -u "$TARGET_USER" -- env -i HOME="$USER_HOME" USER="$TARGET_USER" PATH="/usr/local/bin:/usr/bin:/bin" \
    python3 - "$file" <<'PY'
import os, pathlib, sys, tempfile
path = pathlib.Path(sys.argv[1])
if path.is_symlink() or path.parent.is_symlink():
    raise SystemExit(0)
begin, end = "# BEGIN serverup path", "# END serverup path"
block = 'export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"'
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
out.extend([begin, block, end])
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

cmd_foundation() {
  local projects_dir="Github"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --projects-dir) projects_dir="${2:-Github}"; shift 2 ;;
      *) echo "Unknown option for foundation: $1" >&2; exit 1 ;;
    esac
  done

  [[ "$projects_dir" != "." && "$projects_dir" != ".." && "$projects_dir" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]] || {
    echo "Invalid projects directory name: ${projects_dir}" >&2
    exit 1
  }
  case "${projects_dir,,}" in
    server|workspace)
      echo "Reserved folder name cannot be used as projects dir: ${projects_dir}" >&2
      exit 1
      ;;
  esac

  export DEBIAN_FRONTEND=noninteractive
  echo "[1/5] Updating package lists & base tools..."
  apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
  apt-get -o DPkg::Lock::Timeout=120 install -y curl ca-certificates gnupg jq ripgrep git >/dev/null

  # Node.js 22 LTS (official NodeSource apt repository) if missing or < v20
  echo "[2/5] Checking Node.js 22 LTS..."
  local node_major=0
  if command -v node >/dev/null 2>&1; then
    node_major=$(node -v 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/' || echo 0)
  fi
  if ! [[ "$node_major" =~ ^[0-9]+$ ]] || (( node_major < 20 )); then
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
      https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/nodesource.gpg
    chmod a+r /etc/apt/keyrings/nodesource.gpg
    cat > /etc/apt/sources.list.d/nodesource.list <<'EOF'
deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main
EOF
    apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
    apt-get -o DPkg::Lock::Timeout=120 install -y nodejs >/dev/null
  fi

  # GitHub CLI (official apt repository)
  echo "[3/5] Checking GitHub CLI (gh)..."
  if ! command -v gh >/dev/null 2>&1; then
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
      https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg
    chmod a+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list
    apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
    apt-get -o DPkg::Lock::Timeout=120 install -y gh >/dev/null
  fi

  echo "[4/5] Preparing project folders & npm..."
  for dir in "${USER_HOME}/${projects_dir}" "${USER_HOME}/.local" "${USER_HOME}/.local/bin" "${USER_HOME}/.npm-global" "${USER_HOME}/.npm-global/bin"; do
    [[ ! -L "$dir" ]] || { echo "Refusing symlink: ${dir}" >&2; exit 1; }
    mkdir -p "$dir"
    chown -h "${TARGET_USER}:${USER_GROUP}" "$dir"
  done

  run_as_user 'npm config set prefix "$HOME/.npm-global" >/dev/null 2>&1 || true'

  # uv — fast Python package & MCP server runtime installed strictly as TARGET_USER
  echo "[5/5] Installing uv (Python runtime) & shell PATH..."
  run_as_user 'if ! command -v uv >/dev/null 2>&1; then curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 120 https://astral.sh/uv/install.sh | sh >/dev/null; fi'

  # Wire PATH for bash, login shells, and non-interactive zsh
  upsert_path_block "${USER_HOME}/.profile"
  upsert_path_block "${USER_HOME}/.bashrc"
  upsert_path_block "${USER_HOME}/.zshenv"

  echo "OK agent foundation ready for ${TARGET_USER} (Node.js, gh, uv, ~/${projects_dir})"
}

cmd_guardrails() {
  local data_dir avoid_extra="${EARLYOOM_AVOID_EXTRA:-}"
  data_dir="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
  if [ -z "$avoid_extra" ] && [ -f "${data_dir}/state.json" ]; then
    avoid_extra=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("earlyoom_avoid_extra",""))' "${data_dir}/state.json" 2>/dev/null || true)
  fi
  if [ -z "$avoid_extra" ] && [ -f "${data_dir}/.env" ]; then
    avoid_extra=$(sed -n 's/^EARLYOOM_AVOID_EXTRA=//p' "${data_dir}/.env" | tail -n 1 | tr -d "\"'" || true)
  fi

  local ram_mb swap_mb cpus guard_json
  ram_mb=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 2048)
  swap_mb=$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)
  cpus=$(nproc 2>/dev/null || echo 1)

  # Single source of truth in cli/state.py (zero duplicated clamping formulas)
  guard_json=$(python3 "${ROOT_DIR}/cli/state.py" --guardrails-json "$ram_mb" "$swap_mb" "$cpus" "$avoid_extra")

  local mem_high mem_max swap_max cpu_quota tasks_max earlyoom_args
  mem_high=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["mem_high_mb"])' "$guard_json")
  mem_max=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["mem_max_mb"])' "$guard_json")
  swap_max=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["swap_max_mb"])' "$guard_json")
  cpu_quota=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["cpu_quota_pct"])' "$guard_json")
  tasks_max=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["tasks_max"])' "$guard_json")
  earlyoom_args=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["earlyoom_args"])' "$guard_json")

  local slice_dir="/etc/systemd/system/user-${USER_UID}.slice.d"
  echo "[1/3] Writing systemd memory & CPU limits..."
  mkdir -p "$slice_dir"
  {
    echo "# Managed by serverup — keeps ~500 MiB RAM free for OS, sshd & earlyoom"
    echo "[Slice]"
    echo "MemoryHigh=${mem_high}M"
    echo "MemoryMax=${mem_max}M"
    if [ "${swap_max:-0}" -gt 0 ]; then
      echo "MemorySwapMax=${swap_max}M"
    fi
    echo "CPUQuota=${cpu_quota}%"
    echo "TasksMax=${tasks_max}"
  } > "${slice_dir}/50-serverup-limits.conf"

  echo "[2/3] Installing earlyoom..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
  apt-get -o DPkg::Lock::Timeout=120 install -y earlyoom >/dev/null

  cat > /etc/default/earlyoom <<EOF
# Managed by serverup — terminates only runaway agent/build processes before total freeze
EARLYOOM_ARGS="${earlyoom_args}"
EOF

  echo "[3/3] Activating memory guardrails..."
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl daemon-reload
    systemctl enable --now earlyoom >/dev/null 2>&1 || true
    systemctl restart earlyoom >/dev/null 2>&1 || true
  fi

  echo "OK RAM guardrails configured (user-${USER_UID}.slice: ${mem_high}M/${mem_max}M, CPU ${cpu_quota}%)"
}

configure_paseo_base() {
  # Ensure valid Paseo config.json (hostnames=true for Tailscale/proxy, webUi enabled, optional relay)
  local enable_relay="${1:-keep}"
  local cfg_file="${USER_HOME}/.paseo/config.json"
  [[ ! -L "${USER_HOME}/.paseo" && ! -L "$cfg_file" ]] || return 0
  runuser -u "$TARGET_USER" -- env -i HOME="$USER_HOME" USER="$TARGET_USER" PATH="/usr/local/bin:/usr/bin:/bin" \
    python3 - "$cfg_file" "$enable_relay" <<'PY'
import json, os, pathlib, sys, tempfile
cfg_path = pathlib.Path(sys.argv[1])
relay_mode = sys.argv[2]
if cfg_path.is_symlink() or cfg_path.parent.is_symlink():
    raise SystemExit(0)
cfg_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if cfg_path.is_file():
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}
data.setdefault("version", 1)
daemon = data.setdefault("daemon", {})
if not isinstance(daemon, dict):
    daemon = {}
    data["daemon"] = daemon
daemon.setdefault("listen", "127.0.0.1:6767")
daemon["hostnames"] = True
if relay_mode == "on":
    relay = daemon.setdefault("relay", {})
    if not isinstance(relay, dict):
        relay = {}
        daemon["relay"] = relay
    relay["enabled"] = True
features = data.setdefault("features", {})
if not isinstance(features, dict):
    features = {}
    data["features"] = features
webui = features.setdefault("webUi", {})
if not isinstance(webui, dict):
    webui = {}
    features["webUi"] = webui
webui.setdefault("enabled", True)
fd, tmp = tempfile.mkstemp(prefix=".config.", dir=str(cfg_path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_path)
except Exception:
    pathlib.Path(tmp).unlink(missing_ok=True)
    raise
PY
}

configure_paseo_voice() {
  # Auto-wire Paseo dictation to local Voice ASR (127.0.0.1:8765, model="default") or legacy backends
  local backend="${1:-voice-asr}"
  local cfg_file="${USER_HOME}/.paseo/config.json"
  [[ ! -L "${USER_HOME}/.paseo" && ! -L "$cfg_file" ]] || return 0
  runuser -u "$TARGET_USER" -- env -i HOME="$USER_HOME" USER="$TARGET_USER" PATH="/usr/local/bin:/usr/bin:/bin" \
    python3 - "$cfg_file" "$backend" <<'PY'
import json, os, pathlib, sys, tempfile
cfg_path = pathlib.Path(sys.argv[1])
backend = sys.argv[2]
if cfg_path.is_symlink() or cfg_path.parent.is_symlink():
    raise SystemExit(0)
cfg_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if cfg_path.is_file():
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}
data.setdefault("version", 1)
features = data.setdefault("features", {})
if not isinstance(features, dict):
    features = {}
    data["features"] = features
dictation = features.setdefault("dictation", {})
if not isinstance(dictation, dict):
    dictation = {}
    features["dictation"] = dictation
cur_stt = dictation.get("stt")
cur_url = cur_stt.get("baseUrl", "") if isinstance(cur_stt, dict) else ""
can_set = (
    not isinstance(cur_stt, dict)
    or cur_stt.get("provider") in (None, "", "local")
    or cur_url in ("http://127.0.0.1:8765/v1", "http://127.0.0.1:8766/v1")
)
if can_set:
    if backend == "voice-asr":
        dictation["stt"] = {
            "provider": "openai",
            "baseUrl": "http://127.0.0.1:8765/v1",
            "model": "default",
            "apiKey": "local",
        }
    elif backend == "speaches":
        dictation["stt"] = {
            "provider": "openai",
            "baseUrl": "http://127.0.0.1:8766/v1",
            "model": "Systran/faster-whisper-small",
            "apiKey": "local",
        }
    else:
        dictation["stt"] = {
            "provider": "openai",
            "baseUrl": "http://127.0.0.1:8765/v1",
            "model": "tinyasr-en-ru-uk",
        }
fd, tmp = tempfile.mkstemp(prefix=".config.", dir=str(cfg_path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_path)
except Exception:
    pathlib.Path(tmp).unlink(missing_ok=True)
    raise
PY
}

cmd_install() {
  local tool_id="${1:-}"
  case "$tool_id" in
    claude)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 180 https://claude.ai/install.sh | bash'
      ;;
    codex)
      run_as_user 'npm install -g @openai/codex'
      ;;
    opencode)
      run_as_user 'npm install -g opencode-ai'
      ;;
    agy)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 180 https://antigravity.google/cli/install.sh | bash'
      ;;
    omp)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 180 https://omp.sh/install | sh'
      ;;
    command-code)
      run_as_user 'npm install -g command-code@latest'
      ;;
    orca)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 240 https://github.com/stablyai/orca/releases/latest/download/install-orca-server.sh | sh'
      ;;
    paseo)
      echo "[1/3] Installing Paseo CLI..."
      run_as_user 'npm install -g @getpaseo/cli'
      if [ -x "${USER_HOME}/.npm-global/bin/paseo" ] && [ ! -e /usr/local/bin/paseo ]; then
        ln -s "${USER_HOME}/.npm-global/bin/paseo" /usr/local/bin/paseo
      fi
      echo "[2/3] Configuring Paseo daemon & voice..."
      configure_paseo_base keep
      if [ -x "${USER_HOME}/.local/bin/voice-asr-server" ]; then
        configure_paseo_voice voice-asr
      elif [ -x "${USER_HOME}/.local/bin/speaches-server" ]; then
        configure_paseo_voice speaches
      elif [ -x "${USER_HOME}/.local/bin/tinyasr-server" ]; then
        configure_paseo_voice tinyasr
      fi
      echo "[3/3] Starting 24/7 Paseo daemon..."
      cmd_service paseo enable
      ;;
    t3code)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 180 https://t3.codes/install.sh | sh'
      ;;
    voice-asr)
      echo "[1/5] Checking ffmpeg and uv..."
      if ! command -v ffmpeg >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
        apt-get -o DPkg::Lock::Timeout=120 install -y ffmpeg >/dev/null
      fi
      if ! run_as_user 'command -v uv >/dev/null 2>&1'; then
        run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 90 https://astral.sh/uv/install.sh | sh'
      fi
      # Clean up legacy TinyASR or heavy Speaches so port 8765 & ~2.5 GB disk stay clean
      if [ -f /etc/systemd/system/serverup-agent-tinyasr.service ]; then
        systemctl disable --now serverup-agent-tinyasr.service >/dev/null 2>&1 || true
        rm -f /etc/systemd/system/serverup-agent-tinyasr.service
        systemctl daemon-reload >/dev/null 2>&1 || true
      fi
      if command -v docker >/dev/null 2>&1; then
        docker rm -f serverup-speaches >/dev/null 2>&1 || true
        docker volume rm -f serverup-speaches-cache >/dev/null 2>&1 || true
        docker rmi -f ghcr.io/speaches-ai/speaches:latest-cpu >/dev/null 2>&1 || true
      fi
      run_as_user 'rm -f "$HOME/.local/bin/speaches-server"'
      local voice_dir="${USER_HOME}/.local/share/serverup-voice"
      local voice_bin="${USER_HOME}/.local/bin/voice-asr-server"
      [[ ! -L "${USER_HOME}/.local" && ! -L "${USER_HOME}/.local/share" && ! -L "$voice_dir" && ! -L "$voice_bin" ]] || {
        echo "Refusing symlinked Voice ASR path: ${voice_dir}" >&2
        exit 1
      }
      echo "[2/5] Installing lightweight onnx-asr environment (no Docker, no PyTorch)..."
      mkdir -p "$voice_dir" "${USER_HOME}/.local/bin"
      cp -f "${ROOT_DIR}/system/voice_server.py" "${voice_dir}/server.py"
      chmod 755 "${voice_dir}/server.py"
      chown -R "${TARGET_USER}:${USER_GROUP}" "$voice_dir" "${USER_HOME}/.local/bin"
      run_as_user '
        dir="$HOME/.local/share/serverup-voice"
        [ -d "$dir/.venv" ] || uv venv "$dir/.venv" --python 3.12 >/dev/null 2>&1 || uv venv "$dir/.venv" >/dev/null
        uv pip install --python "$dir/.venv/bin/python" --quiet "onnx-asr[cpu,hub]" fastapi uvicorn python-multipart
        cat > "$HOME/.local/bin/voice-asr-server" <<'\''EOF'\''
#!/usr/bin/env bash
set -euo pipefail
exec "$HOME/.local/share/serverup-voice/.venv/bin/python" "$HOME/.local/share/serverup-voice/server.py" "$@"
EOF
        chmod 755 "$HOME/.local/bin/voice-asr-server"
      '
      echo "[3/5] Downloading default GigaAM v4 E2E (int8, ~250 MB) + Silero VAD..."
      run_as_user '
        "$HOME/.local/share/serverup-voice/.venv/bin/python" - <<'\''PY'\''
import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location("voice_server", Path.home() / ".local/share/serverup-voice/server.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.engine.download_model_sync(mod.DEFAULT_PRESETS[0])
PY
      '
      echo "[4/5] Starting Voice ASR service on 127.0.0.1:8765..."
      cmd_service voice-asr enable
      echo "[5/5] Connecting Paseo dictation to Voice ASR (model: default)..."
      if run_as_user 'command -v paseo >/dev/null 2>&1' || [ -d "${USER_HOME}/.paseo" ]; then
        configure_paseo_voice voice-asr
        if [ -d /run/systemd/system ] && systemctl is-active --quiet serverup-agent-paseo.service 2>/dev/null; then
          systemctl restart serverup-agent-paseo.service >/dev/null 2>&1 || true
        fi
      fi
      ;;
    speaches)
      echo "[1/5] Checking Docker..."
      if ! command -v docker >/dev/null 2>&1; then
        bash "${ROOT_DIR}/system/docker.sh"
      elif [ -d /run/systemd/system ] && ! systemctl is-active --quiet docker 2>/dev/null; then
        systemctl enable --now docker >/dev/null
      fi
      local sp_bin="${USER_HOME}/.local/bin/speaches-server"
      [[ ! -L "${USER_HOME}/.local" && ! -L "${USER_HOME}/.local/bin" && ! -L "$sp_bin" ]] || {
        echo "Refusing symlinked Speaches path: ${sp_bin}" >&2
        exit 1
      }
      echo "[2/5] Pulling Speaches CPU image..."
      docker pull ghcr.io/speaches-ai/speaches:latest-cpu
      run_as_user '
        mkdir -p "$HOME/.local/bin"
        cat > "$HOME/.local/bin/speaches-server" <<'\''EOF'\''
#!/usr/bin/env bash
echo "Speaches voice server (Docker: serverup-speaches)"
echo "API:    http://127.0.0.1:8766/v1"
echo "Web UI: http://127.0.0.1:8766"
echo "Model:  Systran/faster-whisper-small"
EOF
        chmod 755 "$HOME/.local/bin/speaches-server"
      '
      echo "[3/5] Starting local Speaches container..."
      cmd_service speaches enable
      echo "[4/5] Waiting for Speaches API on 127.0.0.1:8766..."
      local sp_ready=0
      for _ in $(seq 1 45); do
        if curl -fsS --max-time 2 http://127.0.0.1:8766/health >/dev/null 2>&1; then
          sp_ready=1
          break
        fi
        sleep 1
      done
      if [ "$sp_ready" -eq 1 ]; then
        echo "[5/5] Downloading default Russian/English voice model (Systran/faster-whisper-small)..."
        curl -fsSL --connect-timeout 10 --max-time 600 \
          -X POST "http://127.0.0.1:8766/v1/models/Systran/faster-whisper-small" >/dev/null || true
      fi
      if run_as_user 'command -v paseo >/dev/null 2>&1' || [ -d "${USER_HOME}/.paseo" ]; then
        configure_paseo_voice speaches
      fi
      ;;
    tinyasr)
      echo "[1/3] Checking ffmpeg..."
      if ! command -v ffmpeg >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
        apt-get -o DPkg::Lock::Timeout=120 install -y ffmpeg >/dev/null
      fi
      local tasr_dir="${USER_HOME}/.local/share/tinyasr-openai"
      local tasr_bin="${USER_HOME}/.local/bin/tinyasr-server"
      [[ ! -L "${USER_HOME}/.local" && ! -L "${USER_HOME}/.local/share" && ! -L "$tasr_dir" && ! -L "$tasr_bin" ]] || {
        echo "Refusing symlinked TinyASR path: ${tasr_dir}" >&2
        exit 1
      }
      echo "[2/3] Downloading TinyASR & voice model..."
      run_as_user '
        dir="$HOME/.local/share/tinyasr-openai"
        mkdir -p "$HOME/.local/share" "$HOME/.local/bin"
        if [ -d "$dir/.git" ]; then
          git -C "$dir" pull --ff-only
        else
          rm -rf "$dir"
          git clone --depth 1 https://github.com/lattelix/tinyasr-openai.git "$dir"
        fi
        cd "$dir"
        node assets.mjs
        printf "%s\n" "#!/usr/bin/env bash" "set -euo pipefail" "exec node \"\$HOME/.local/share/tinyasr-openai/server.mjs\" \"\$@\"" > "$HOME/.local/bin/tinyasr-server"
        chmod 755 "$HOME/.local/bin/tinyasr-server"
      '
      echo "[3/3] Starting local TinyASR service..."
      cmd_service tinyasr enable
      if [ ! -x "${USER_HOME}/.local/bin/speaches-server" ] && { run_as_user 'command -v paseo >/dev/null 2>&1' || [ -d "${USER_HOME}/.paseo" ]; }; then
        configure_paseo_voice tinyasr
      fi
      ;;
    skillshare)
      run_as_user 'curl -fsSL --proto "=https" --tlsv1.2 --connect-timeout 10 --max-time 120 https://raw.githubusercontent.com/runkids/skillshare/main/install.sh | sh'
      ;;
    *)
      echo "Unknown tool_id: ${tool_id}" >&2
      exit 1
      ;;
  esac
  echo "OK installed ${tool_id} for ${TARGET_USER}"
}

build_agent_service_unit() {
  local tool_id="$1" bin_path="$2"
  local exec_args="" extra_env="" restart_policy="always" restart_sec="3"
  case "$tool_id" in
    orca)
      local bind_ip="${ORCA_BIND_IP:-127.0.0.1}"
      if [[ ! "$bind_ip" =~ ^(127\.0\.0\.1|100\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
        bind_ip="127.0.0.1"
      fi
      exec_args="serve --bind ${bind_ip} --port 6768 --pairing-address ${bind_ip}" ;;
    paseo)
      local paseo_host="${PASEO_BIND_HOST:-127.0.0.1}"
      if [[ ! "$paseo_host" =~ ^(127\.0\.0\.1|10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
        paseo_host="127.0.0.1"
      fi
      exec_args="daemon run"
      extra_env="Environment=\"PASEO_HOME=${USER_HOME}/.paseo\""$'\n'"Environment=\"PASEO_LISTEN=${paseo_host}:6767\""$'\n''Environment="PASEO_WEB_UI_ENABLED=true"' ;;
    t3code)
      local t3_host="${T3_BIND_HOST:-127.0.0.1}"
      if [[ ! "$t3_host" =~ ^(127\.0\.0\.1|10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
        t3_host="127.0.0.1"
      fi
      exec_args="serve --host ${t3_host} --port 3773" ;;
    opencode) exec_args="serve --hostname 127.0.0.1 --port 4096" ;;
    tinyasr)  exec_args=""; extra_env='Environment="PORT=8765"' ;;
    voice-asr)
      local va_host="${VOICE_ASR_BIND_HOST:-127.0.0.1}"
      if [[ ! "$va_host" =~ ^(127\.0\.0\.1|10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
        va_host="127.0.0.1"
      fi
      exec_args=""
      extra_env="Environment=\"VOICE_HOST=${va_host}\""$'\n''Environment="VOICE_PORT=8765"'$'\n''Environment="VOICE_IDLE_UNLOAD_SEC=300"' ;;
    skillshare-ui)
      local ss_host="${SKILLSHARE_UI_HOST:-127.0.0.1}"
      if [[ ! "$ss_host" =~ ^(127\.0\.0\.1|10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
        ss_host="127.0.0.1"
      fi
      exec_args="ui --host ${ss_host} --port 19420 --no-open"
      if [ -n "${SKILLSHARE_UI_ORIGIN:-}" ] && [[ "${SKILLSHARE_UI_ORIGIN}" =~ ^https://[A-Za-z0-9._-]+$ ]]; then
        exec_args="${exec_args} --trusted-origin ${SKILLSHARE_UI_ORIGIN}"
      fi
      restart_sec="2" ;;
    *) echo "Tool does not support 24/7 background service: ${tool_id}" >&2; return 1 ;;
  esac

  local exec_line="${bin_path}"
  if [ -n "$exec_args" ]; then
    exec_line="${bin_path} ${exec_args}"
  fi

  cat <<EOF
# Managed by serverup — strictly loopback-bound 24/7 AI service (no public firewall ports)
[Unit]
Description=serverup 24/7 AI service (${tool_id})
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
User=${TARGET_USER}
Group=${USER_GROUP}
WorkingDirectory=${USER_HOME}
Environment="HOME=${USER_HOME}"
Environment="USER=${TARGET_USER}"
Environment="PATH=${USER_PATH}"
${extra_env}
ExecStart=${exec_line}
Restart=${restart_policy}
RestartSec=${restart_sec}
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
}

cmd_service() {
  local tool_id="${1:-}" action="${2:-}"

  if [ "$tool_id" = "speaches" ]; then
    case "$action" in
      status)
        if ! command -v docker >/dev/null 2>&1; then
          echo "not-configured"
          return 0
        fi
        local running=""
        running=$(docker inspect -f '{{.State.Running}}' serverup-speaches 2>/dev/null || true)
        if [ "$running" = "true" ]; then
          echo "active"
        elif [ "$running" = "false" ]; then
          echo "inactive"
        else
          echo "not-configured"
        fi
        return 0
        ;;
      disable)
        if command -v docker >/dev/null 2>&1; then
          docker update --restart=no serverup-speaches >/dev/null 2>&1 || true
          docker stop serverup-speaches >/dev/null 2>&1 || true
        fi
        echo "OK disabled 24/7 service serverup-speaches"
        return 0
        ;;
      enable)
        command -v docker >/dev/null 2>&1 || { echo "Docker is required to run Speaches." >&2; exit 1; }
        local sp_host="${SPEACHES_BIND_HOST:-127.0.0.1}"
        if [[ ! "$sp_host" =~ ^(127\.0\.0\.1|10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]{1,3}\.[0-9]{1,3})$ ]]; then
          sp_host="127.0.0.1"
        fi
        # Recreate Speaches automatically if LOOPBACK_HOST_URL is missing (prevents Gradio 401 behind auth proxy)
        if [ "${SERVERUP_NO_RESTART_ACTIVE:-0}" = "1" ] \
          && [ "$(docker inspect -f '{{.State.Running}}' serverup-speaches 2>/dev/null || true)" = "true" ] \
          && docker inspect -f '{{range .Config.Env}}{{.}}{{"\n"}}{{end}}' serverup-speaches 2>/dev/null | grep -qx 'LOOPBACK_HOST_URL=http://127.0.0.1:8000'; then
          echo "OK kept active serverup-speaches running (zero disruption)"
          return 0
        fi
        docker rm -f serverup-speaches >/dev/null 2>&1 || true
        docker run -d \
          --name serverup-speaches \
          --restart unless-stopped \
          --label com.serverup.managed=true \
          --label com.serverup.tool=speaches \
          -p "${sp_host}:8766:8000" \
          -v serverup-speaches-cache:/home/ubuntu/.cache/huggingface/hub \
          -e LOOPBACK_HOST_URL=http://127.0.0.1:8000 \
          -e STT_MODEL_TTL=300 \
          -e TTS_MODEL_TTL=300 \
          -e WHISPER__INFERENCE_DEVICE=cpu \
          -e WHISPER__COMPUTE_TYPE=int8 \
          ghcr.io/speaches-ai/speaches:latest-cpu >/dev/null
        echo "OK enabled 24/7 loopback service serverup-speaches (${sp_host}:8766)"
        return 0
        ;;
      *)
        echo "Usage: $0 service <user> speaches <enable|disable|status>" >&2
        exit 1
        ;;
    esac
  fi

  local bin_name=""
  case "$tool_id" in
    orca)     bin_name="orca-ide" ;;
    paseo)    bin_name="paseo" ;;
    t3code)   bin_name="t3" ;;
    opencode)      bin_name="opencode" ;;
    tinyasr)       bin_name="tinyasr-server" ;;
    voice-asr)     bin_name="voice-asr-server" ;;
    skillshare-ui) bin_name="skillshare" ;;
    *)
      echo "Tool does not support 24/7 service: ${tool_id}" >&2
      exit 1
      ;;
  esac

  local unit_name="serverup-agent-${tool_id}.service"
  local unit_path="/etc/systemd/system/${unit_name}"

  case "$action" in
    status)
      if [ ! -f "$unit_path" ]; then
        echo "not-configured"
      elif systemctl is-active --quiet "$unit_name" 2>/dev/null; then
        echo "active"
      else
        echo "inactive"
      fi
      return 0
      ;;
    disable)
      if [ -d /run/systemd/system ]; then
        systemctl disable --now "$unit_name" >/dev/null 2>&1 || true
      fi
      rm -f "$unit_path"
      if [ -d /run/systemd/system ]; then
        systemctl daemon-reload >/dev/null 2>&1 || true
      fi
      echo "OK disabled 24/7 service ${unit_name}"
      return 0
      ;;
    enable)
      local bin_path=""
      bin_path=$(run_as_user 'command -v "$1" || true' "$bin_name" | tail -n 1)
      if [ -z "$bin_path" ] || [ ! -x "$bin_path" ]; then
        echo "Cannot enable 24/7 service: ${tool_id} (${bin_name}) is not installed for ${TARGET_USER}." >&2
        exit 1
      fi
      if [ "$tool_id" = "paseo" ]; then
        configure_paseo_base "${PASEO_ENABLE_RELAY:-keep}"
      elif [ "$tool_id" = "voice-asr" ] && [ -f "${ROOT_DIR}/system/voice_server.py" ] && [ -d "${USER_HOME}/.local/share/serverup-voice" ]; then
        cp -f "${ROOT_DIR}/system/voice_server.py" "${USER_HOME}/.local/share/serverup-voice/server.py"
        chmod 755 "${USER_HOME}/.local/share/serverup-voice/server.py"
        chown "${TARGET_USER}:${USER_GROUP}" "${USER_HOME}/.local/share/serverup-voice/server.py"
      fi
      build_agent_service_unit "$tool_id" "$bin_path" > "$unit_path"
      chmod 644 "$unit_path"
      if [ -d /run/systemd/system ]; then
        systemctl daemon-reload
        systemctl enable "$unit_name" >/dev/null 2>&1 || true
        if [ "${SERVERUP_NO_RESTART_ACTIVE:-0}" = "1" ] && systemctl is-active --quiet "$unit_name" 2>/dev/null; then
          echo "OK updated unit ${unit_name} without restarting active sessions"
          return 0
        fi
        systemctl restart "$unit_name"
      fi
      echo "OK enabled 24/7 loopback service ${unit_name}"
      return 0
      ;;
    *)
      echo "Usage: $0 service <user> <tool_id> <enable|disable|status>" >&2
      exit 1
      ;;
  esac
}

cmd_uninstall() {
  local tool_id="${1:-}"
  case "$tool_id" in
    claude|codex|agy|opencode|omp|command-code|orca|paseo|t3code|speaches|tinyasr|voice-asr|skillshare) ;;
    *)
      echo "Unknown tool_id: ${tool_id}" >&2
      exit 1
      ;;
  esac

  local unit_name="serverup-agent-${tool_id}.service"
  local unit_path="/etc/systemd/system/${unit_name}"
  if [ -f "$unit_path" ]; then
    [ -d /run/systemd/system ] && systemctl disable --now "$unit_name" >/dev/null 2>&1 || true
    rm -f "$unit_path"
    [ -d /run/systemd/system ] && systemctl daemon-reload >/dev/null 2>&1 || true
  fi

  case "$tool_id" in
    codex)        run_as_user 'npm uninstall -g @openai/codex >/dev/null 2>&1 || true' ;;
    opencode)     run_as_user 'npm uninstall -g opencode-ai >/dev/null 2>&1 || true' ;;
    command-code) run_as_user 'npm uninstall -g command-code >/dev/null 2>&1 || true' ;;
    paseo)
      run_as_user 'npm uninstall -g @getpaseo/cli >/dev/null 2>&1 || true'
      if [ -L /usr/local/bin/paseo ]; then
        rm -f /usr/local/bin/paseo
      fi
      ;;
    claude)       run_as_user 'rm -f "$HOME/.local/bin/claude"' ;;
    agy)          run_as_user 'rm -f "$HOME/.local/bin/agy"' ;;
    omp)          run_as_user 'rm -f "$HOME/.local/bin/omp"' ;;
    orca)         run_as_user 'rm -rf "$HOME/.local/share/orca-server" "$HOME/.local/bin/orca-ide"' ;;
    t3code)       run_as_user 'rm -f "$HOME/.local/bin/t3" "$HOME/.local/bin/t3code"' ;;
    speaches)
      if command -v docker >/dev/null 2>&1; then
        docker rm -f serverup-speaches >/dev/null 2>&1 || true
        docker volume rm -f serverup-speaches-cache >/dev/null 2>&1 || true
        docker rmi -f ghcr.io/speaches-ai/speaches:latest-cpu >/dev/null 2>&1 || true
      fi
      run_as_user 'rm -f "$HOME/.local/bin/speaches-server"'
      ;;
    voice-asr)
      run_as_user 'rm -rf "$HOME/.local/share/serverup-voice" "$HOME/.local/bin/voice-asr-server"'
      ;;
    tinyasr)      run_as_user 'rm -rf "$HOME/.local/share/tinyasr-openai" "$HOME/.local/bin/tinyasr-server"' ;;
    skillshare)   run_as_user 'rm -f "$HOME/.local/bin/skillshare"' ;;
  esac

  echo "OK uninstalled ${tool_id} for ${TARGET_USER} (user data folders untouched)"
}

cmd_workspace_clone() {
  local repo_spec="${1:-}"
  python3 - "$ROOT_DIR" "$repo_spec" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from cli.state import is_valid_repo_spec
if not is_valid_repo_spec(sys.argv[2]):
    sys.exit("Invalid repository identifier.")
PY

  local ws_dir="${USER_HOME}/Workspace"
  if [ -L "$ws_dir" ]; then
    echo "Refusing symlinked Workspace path: ${ws_dir}" >&2
    exit 1
  fi

  if [ -d "${ws_dir}/.git" ]; then
    run_as_user 'git -C "$1" pull --ff-only' "$ws_dir"
    echo "OK updated Workspace in ${ws_dir}"
    return 0
  fi

  if [ -e "$ws_dir" ] && [ -n "$(ls -A "$ws_dir" 2>/dev/null || true)" ]; then
    echo "Directory already exists and is not a git repo: ${ws_dir}" >&2
    exit 1
  fi

  if [[ "$repo_spec" == https://* || "$repo_spec" == git@* ]]; then
    run_as_user 'git clone -- "$1" "$2"' "$repo_spec" "$ws_dir"
  else
    run_as_user 'gh repo clone -- "$1" "$2"' "$repo_spec" "$ws_dir"
  fi
  echo "OK cloned ${repo_spec} into ${ws_dir}"
}

cmd_workspace_run_installer() {
  local installer="${USER_HOME}/Workspace/install.sh"
  if [ ! -f "$installer" ] || [ -L "$installer" ]; then
    echo "No safe install.sh found at ${installer}" >&2
    exit 1
  fi
  run_as_user 'cd "$HOME/Workspace" && bash ./install.sh'
  echo "OK Workspace installer completed"
}

cmd_skillshare_sync() {
  local ws_dir="${USER_HOME}/Workspace"
  run_as_user '
    command -v skillshare >/dev/null 2>&1 || { echo "skillshare not installed" >&2; exit 1; }
    ws="$1"
    if [ -d "$ws/skills" ]; then
      skillshare init --source "$ws/skills" >/dev/null 2>&1 || true
    elif [ -d "$ws" ]; then
      skillshare init --source "$ws" >/dev/null 2>&1 || true
    fi
    skillshare sync
  ' "$ws_dir"
  echo "OK skillshare synced for ${TARGET_USER}"
}

case "$CMD" in
  foundation)              cmd_foundation "$@" ;;
  guardrails)              cmd_guardrails ;;
  install)                 cmd_install "${1:-}" ;;
  uninstall)               cmd_uninstall "${1:-}" ;;
  service)                 cmd_service "${1:-}" "${2:-}" ;;
  workspace-clone)         cmd_workspace_clone "${1:-}" ;;
  workspace-run-installer) cmd_workspace_run_installer ;;
  skillshare-sync)         cmd_skillshare_sync ;;
  *) echo "Unknown command: ${CMD}" >&2; exit 1 ;;
esac
