#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Safe SSH User Provisioning, GitHub Key Import & Verified Hardening
# ==============================================================================
# Usage:
#   sudo system/ssh.sh provision <user> --github <gh_user>
#   sudo system/ssh.sh provision <user> --key "<ssh-ed25519 ...>"
#   sudo system/ssh.sh verify-session <user> <client_ip> <client_port> [since_epoch]
#   sudo system/ssh.sh verify-recent <user> <since_epoch>
#   sudo system/ssh.sh harden <user> [--verified]
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root." >&2
  exit 1
fi

ensure_prereqs() {
  for pkg_bin in sudo:sudo visudo:sudo python3:python3 curl:curl sshd:openssh-server ssh-keygen:openssh-client; do
    local bin_name="${pkg_bin%%:*}"
    local pkg_name="${pkg_bin##*:}"
    if ! command -v "$bin_name" >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
      while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
        sleep 2
      done
      DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg_name" >/dev/null
    fi
  done
  for dep in sshd ssh-keygen sudo visudo python3; do
    command -v "$dep" >/dev/null || { echo "Missing prerequisite: $dep" >&2; exit 1; }
  done
}

validate_username() {
  local u="${1:-}"
  [[ "$u" != root && "$u" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || {
    echo "Invalid administrator username: ${u}" >&2
    exit 1
  }
}

validate_github_user() {
  local gh="${1:-}"
  [[ "$gh" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]] || {
    echo "Invalid GitHub username: ${gh}" >&2
    exit 1
  }
}

validate_pubkey_line() {
  local line="${1:-}"
  [[ "$line" != *$'\n'* && "$line" != *$'\r'* ]] || return 1
  [[ "$line" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh.com|sk-ecdsa-sha2-nistp256@openssh.com)[[:space:]]+[A-Za-z0-9+/]+={0,3}([[:space:]].*)?$ ]]
}

validate_key_file() {
  local key_file="$1" workdir="$2" count=0 line
  [[ -s "$key_file" ]] || { echo "No SSH public keys found." >&2; exit 1; }
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -n "$line" ]] || continue
    validate_pubkey_line "$line" || { echo "Invalid SSH public key format; nothing changed." >&2; exit 1; }
    printf '%s\n' "$line" > "${workdir}/one.pub"
    ssh-keygen -l -f "${workdir}/one.pub" >/dev/null || { echo "ssh-keygen rejected key; nothing changed." >&2; exit 1; }
    count=$((count + 1))
    (( count <= 100 )) || { echo "Too many keys (>100); refusing import." >&2; exit 1; }
  done < "$key_file"
  (( count > 0 )) || { echo "No valid SSH public keys found." >&2; exit 1; }
}

cmd_provision() {
  ensure_prereqs
  local username="${1:-}"
  shift || true
  validate_username "$username"

  local github_user="" raw_key=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --github) github_user="${2:-}"; shift 2 ;;
      --key)    raw_key="${2:-}"; shift 2 ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
  done

  if [ -z "$github_user" ] && [ -z "$raw_key" ]; then
    echo "Provide --github <username> or --key <ssh-public-key>." >&2
    exit 1
  fi

  local workdir
  workdir=$(mktemp -d)
  trap 'rm -rf "$workdir"' EXIT

  if [ -n "$github_user" ]; then
    validate_github_user "$github_user"
    curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
      --connect-timeout 8 --max-time 25 --max-filesize 1048576 \
      "https://github.com/${github_user}.keys" -o "${workdir}/keys.pub" || {
      echo "Failed to fetch keys from https://github.com/${github_user}.keys" >&2
      exit 1
    }
  else
    [[ "$raw_key" != *$'\n'* && "$raw_key" != *$'\r'* ]] || { echo "Provide a single SSH key." >&2; exit 1; }
    printf '%s\n' "$raw_key" > "${workdir}/keys.pub"
  fi

  validate_key_file "${workdir}/keys.pub" "$workdir"

  printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$username" > "${workdir}/sudoers"
  visudo -cf "${workdir}/sudoers" >/dev/null

  if ! id "$username" >/dev/null 2>&1; then
    if command -v adduser >/dev/null 2>&1; then
      adduser --disabled-password --gecos '' "$username" >/dev/null
    else
      useradd -m -s /bin/bash "$username"
    fi
  fi

  local user_home user_uid user_gid user_group
  user_home=$(getent passwd "$username" | cut -d: -f6)
  user_uid=$(id -u "$username")
  user_gid=$(id -g "$username")
  user_group=$(id -gn "$username")

  [[ "$user_home" = /* && "$user_home" != / && -d "$user_home" && ! -L "$user_home" && \
     ! -L "${user_home}/.ssh" && ! -L "${user_home}/.ssh/authorized_keys" ]] || {
    echo "Unsafe administrator home or SSH path: ${user_home}" >&2
    exit 1
  }

  # Repair home ownership & group/other write permissions so OpenSSH StrictModes accepts keys
  if [ "$(stat -c '%u:%g' "$user_home")" != "${user_uid}:${user_gid}" ]; then
    chown "${user_uid}:${user_gid}" "$user_home"
  fi
  chmod go-w "$user_home"

  usermod -aG sudo "$username"
  install -m 440 "${workdir}/sudoers" "/etc/sudoers.d/90-${username}"
  install -d -m 700 -o "$username" -g "$user_group" "${user_home}/.ssh"
  touch "${user_home}/.ssh/authorized_keys"

  local added=0 line
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -n "$line" ]] || continue
    if ! grep -Fqx -- "$line" "${user_home}/.ssh/authorized_keys"; then
      printf '%s\n' "$line" >> "${user_home}/.ssh/authorized_keys"
      added=$((added + 1))
    fi
  done < "${workdir}/keys.pub"

  chmod 600 "${user_home}/.ssh/authorized_keys"
  chown "${username}:${user_group}" "${user_home}/.ssh/authorized_keys"

  # Verify resulting permissions
  [ "$(stat -c '%u:%g:%a' "${user_home}/.ssh")" = "${user_uid}:${user_gid}:700" ] || {
    echo "Verification failed for .ssh permissions." >&2; exit 1
  }
  [ "$(stat -c '%u:%g:%a' "${user_home}/.ssh/authorized_keys")" = "${user_uid}:${user_gid}:600" ] || {
    echo "Verification failed for authorized_keys permissions." >&2; exit 1
  }

  echo "OK provisioned ${username} (added ${added} key(s))"
}

cmd_verify_session() {
  local username="${1:-}" client_ip="${2:-}" client_port="${3:-}" since_ts="${4:-0}"
  validate_username "$username"
  [[ "$client_ip" =~ ^[0-9a-fA-F.:]+$ && "$client_port" =~ ^[0-9]+$ && "$since_ts" =~ ^[0-9]+$ ]] || {
    echo "Usage: verify-session <user> <client_ip> <client_port> [since_epoch]" >&2
    exit 1
  }

  local ip_escaped="${client_ip//./\\.}"
  local pattern="^Accepted publickey for ${username} from ${ip_escaped} port ${client_port} ssh2"
  if command -v journalctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    local jargs=(--no-pager -o cat _UID=0 _COMM=sshd)
    [ "$since_ts" -gt 0 ] && jargs+=(--since "@${since_ts}")
    if journalctl "${jargs[@]}" 2>/dev/null | grep -Eq -- "$pattern"; then
      echo "VERIFIED_PUBLICKEY journal"
      return 0
    fi
  fi
  if [ -r /var/log/auth.log ] && grep -Eq -- "sshd\\[[0-9]+\\]: Accepted publickey for ${username} from ${ip_escaped} port ${client_port} ssh2" /var/log/auth.log; then
    echo "VERIFIED_PUBLICKEY auth.log"
    return 0
  fi
  echo "No matching Accepted publickey log entry found for ${username} from ${client_ip}:${client_port}." >&2
  return 1
}

cmd_verify_recent() {
  local username="${1:-}" since_ts="${2:-0}"
  validate_username "$username"
  [[ "$since_ts" =~ ^[0-9]+$ ]] || {
    echo "Usage: verify-recent <user> <since_epoch>" >&2
    exit 1
  }

  local pattern="^Accepted publickey for ${username} from [0-9a-fA-F.:]+ port [0-9]+ ssh2"
  if command -v journalctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    local jargs=(--no-pager -o cat _UID=0 _COMM=sshd)
    [ "$since_ts" -gt 0 ] && jargs+=(--since "@${since_ts}")
    if journalctl "${jargs[@]}" 2>/dev/null | grep -Eq -- "$pattern"; then
      echo "VERIFIED_PUBLICKEY journal"
      return 0
    fi
  fi
  if [ -r /var/log/auth.log ] && tail -n 200 /var/log/auth.log | grep -Eq -- "sshd\\[[0-9]+\\]: Accepted publickey for ${username} from [0-9a-fA-F.:]+ port [0-9]+ ssh2"; then
    echo "VERIFIED_PUBLICKEY auth.log"
    return 0
  fi
  echo "No recent Accepted publickey login found for ${username}." >&2
  return 1
}

cmd_harden() {
  ensure_prereqs
  local username="${1:-}"
  shift || true
  validate_username "$username"

  local pre_verified=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --verified) pre_verified=1 ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
    shift
  done

  if [ "$pre_verified" -eq 0 ]; then
    [[ "${SUDO_USER:-}" = "$username" ]] || {
      echo "Run harden via sudo from the verified ${username} SSH session (keep root open until verified)." >&2
      exit 1
    }
    if [ -n "${SSH_CONNECTION:-}" ]; then
      local c_ip c_port _s_ip _s_port _extra
      read -r c_ip c_port _s_ip _s_port _extra <<< "$SSH_CONNECTION"
      if [ -n "${c_ip:-}" ] && [[ "${c_port:-}" =~ ^[0-9]+$ ]]; then
        cmd_verify_session "$username" "$c_ip" "$c_port" 0 >/dev/null || {
          echo "Current ${username} session is not proven as publickey login; refusing to disable passwords." >&2
          exit 1
        }
      fi
    fi
  fi

  local workdir sshd_config=/etc/ssh/sshd_config
  workdir=$(mktemp -d)
  trap 'rm -rf "$workdir"' EXIT

  install -d -m 0755 /run/sshd
  sshd -t

  # Refuse to flatten connection-specific Match policy across nested Includes
  python3 - "$sshd_config" <<'PY'
import glob, pathlib, shlex, sys

def inspect(path, depth=0):
    if depth > 16:
        raise SystemExit('SSH Include depth exceeded; review manually.')
    for line in pathlib.Path(path).read_text().splitlines():
        parts = shlex.split(line, comments=True)
        if not parts:
            continue
        parts = parts[0].split('=', 1) + parts[1:]
        directive = parts[0].lower()
        if directive == 'match':
            raise SystemExit(f'SSH Match policy in {path}; manual hardening required, nothing changed.')
        if directive == 'include':
            for pattern in parts[1:]:
                if not pathlib.Path(pattern).is_absolute():
                    pattern = '/etc/ssh/' + pattern
                for child in sorted(glob.glob(pattern)):
                    inspect(child, depth + 1)
inspect(sys.argv[1])
PY

  cat > "${workdir}/sshd_config" <<'CONFIG'
# BEGIN serverup hardening
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
PubkeyAuthentication yes
X11Forwarding no
MaxAuthTries 4
# END serverup hardening
CONFIG
  sed '/^# BEGIN server-template hardening$/,/^# END server-template hardening$/d' "$sshd_config" \
    | sed '/^# BEGIN serverup hardening$/,/^# END serverup hardening$/d' >> "${workdir}/sshd_config"

  sshd -t -f "${workdir}/sshd_config"
  local effective expected
  effective=$(sshd -T -f "${workdir}/sshd_config")
  for expected in \
    'permitrootlogin no' \
    'passwordauthentication no' \
    'kbdinteractiveauthentication no' \
    'authenticationmethods publickey' \
    'pubkeyauthentication yes' \
    'x11forwarding no' \
    'maxauthtries 4'; do
    grep -Fxq "$expected" <<< "$effective" || {
      echo "Effective SSH setting failed: ${expected}" >&2
      exit 1
    }
  done

  local ssh_service="" ssh_socket_only=0
  if systemctl is-active --quiet ssh; then ssh_service=ssh
  elif systemctl is-active --quiet sshd; then ssh_service=sshd
  elif systemctl is-active --quiet ssh.socket; then ssh_service=ssh; ssh_socket_only=1
  else
    echo "No active SSH service; nothing changed." >&2
    exit 1
  fi

  cp -p "$sshd_config" "${workdir}/original"
  cp -p "$sshd_config" "${sshd_config}.backup_$(date +%Y%m%d%H%M%S)"
  install -m 600 "${workdir}/sshd_config" "$sshd_config"

  reload_ssh() {
    if systemctl is-active --quiet ssh.socket; then
      systemctl daemon-reload
      if [ "$ssh_socket_only" -eq 1 ]; then
        systemctl restart ssh.socket
      else
        systemctl reload "$ssh_service"
      fi
    else
      systemctl reload "$ssh_service"
    fi
  }

  if ! reload_ssh; then
    cp -p "${workdir}/original" "$sshd_config"
    reload_ssh || true
    echo "SSH reload failed; original configuration restored." >&2
    exit 1
  fi

  echo "OK SSH hardened (publickey only, root login disabled)"
}

case "${1:-}" in
  provision)      shift; cmd_provision "$@" ;;
  verify-session) shift; cmd_verify_session "$@" ;;
  verify-recent)  shift; cmd_verify_recent "$@" ;;
  harden)         shift; cmd_harden "$@" ;;
  *)
    echo "Usage: $0 {provision|verify-session|verify-recent|harden} ..." >&2
    exit 64
    ;;
esac
