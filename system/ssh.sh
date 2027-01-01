#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Safe SSH User Provisioning, Multi-Mode Auth, Custom Port Staging &
#            Verified Modern-Crypto Hardening (with Rollback)
# ==============================================================================
# Usage:
#   sudo system/ssh.sh provision <user> [--github <gh> | --key "<pub>" | --no-key]
#                                       [--password-stdin] [--sudo-mode nopasswd|password]
#   sudo system/ssh.sh verify-session <user> <client_ip> <client_port> [since_epoch] [key|password]
#   sudo system/ssh.sh verify-recent <user> <since_epoch> [--auth-mode key|password]
#   sudo system/ssh.sh stage-port <port> [current_port]
#   sudo system/ssh.sh stage-password
#   sudo system/ssh.sh unstage
#   sudo system/ssh.sh harden <user> [--verified] [--auth-mode key|password|tailscale] [--port <port>]
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root." >&2
  exit 1
fi

SSH_SOCKET_DROPIN="/etc/systemd/system/ssh.socket.d/serverup-port.conf"
WORKDIR=""
cleanup_workdir() {
  if [ -n "${WORKDIR:-}" ] && [ -d "$WORKDIR" ]; then
    rm -rf "$WORKDIR"
  fi
}
trap cleanup_workdir EXIT

ensure_prereqs() {
  for pkg_bin in sudo:sudo visudo:sudo python3:python3 curl:curl sshd:openssh-server ssh-keygen:openssh-client; do
    local bin_name="${pkg_bin%%:*}"
    local pkg_name="${pkg_bin##*:}"
    if ! command -v "$bin_name" >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
      DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y "$pkg_name" >/dev/null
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

validate_custom_port() {
  local p="${1:-}" allow_22="${2:-1}"
  [[ "$p" =~ ^[0-9]+$ ]] || { echo "Invalid SSH port: ${p}" >&2; exit 1; }
  if [ "$allow_22" -eq 1 ] && [ "$p" -eq 22 ]; then
    return 0
  fi
  (( p >= 1024 && p <= 65535 )) || {
    echo "Custom SSH port must be between 1024 and 65535 (got ${p})." >&2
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

check_no_nested_match() {
  local sshd_config="$1"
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
}

ssh_socket_managed() {
  [ -d /run/systemd/system ] && {
    systemctl is-active --quiet ssh.socket 2>/dev/null || systemctl is-enabled --quiet ssh.socket 2>/dev/null
  }
}

write_socket_port_dropin() {
  local ports=("$@")
  if [ "${#ports[@]}" -eq 1 ] && [ "${ports[0]}" = "22" ]; then
    rm -f "$SSH_SOCKET_DROPIN"
    rmdir "$(dirname "$SSH_SOCKET_DROPIN")" 2>/dev/null || true
    return 0
  fi
  mkdir -p "$(dirname "$SSH_SOCKET_DROPIN")"
  {
    echo "# Managed by serverup — custom SSH socket port override"
    echo "[Socket]"
    echo "ListenStream="
    local p
    for p in "${ports[@]}"; do
      echo "ListenStream=${p}"
    done
  } > "$SSH_SOCKET_DROPIN"
}

restore_socket_dropin() {
  local had_dropin="$1" backup_file="$2"
  if [ "$had_dropin" -eq 1 ]; then
    mkdir -p "$(dirname "$SSH_SOCKET_DROPIN")"
    cp -p "$backup_file" "$SSH_SOCKET_DROPIN"
  else
    rm -f "$SSH_SOCKET_DROPIN"
    rmdir "$(dirname "$SSH_SOCKET_DROPIN")" 2>/dev/null || true
  fi
}

reload_ssh_service() {
  local port_changed="${1:-0}"
  local ssh_service=""
  if systemctl is-active --quiet ssh 2>/dev/null; then
    ssh_service="ssh"
  elif systemctl is-active --quiet sshd 2>/dev/null; then
    ssh_service="sshd"
  fi

  if ssh_socket_managed; then
    systemctl daemon-reload || return 1
    if [ "$port_changed" -eq 1 ] || [ -z "$ssh_service" ]; then
      systemctl restart ssh.socket || return 1
    fi
    if [ -n "$ssh_service" ]; then
      systemctl reload "$ssh_service" || return 1
    fi
    return 0
  fi

  if [ -n "$ssh_service" ]; then
    systemctl reload "$ssh_service" || return 1
    return 0
  fi
  echo "No active SSH service; nothing changed." >&2
  return 1
}

allow_port_in_active_ufw() {
  local port="$1" ts_only="${2:-0}"
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    if [ "$ts_only" -eq 1 ]; then
      ufw allow in on tailscale0 to any port "${port}" proto tcp comment 'SSH via Tailscale' >/dev/null
    else
      ufw allow "${port}/tcp" comment 'serverup:SSH' >/dev/null
    fi
  fi
}

build_kex_list() {
  local base="curve25519-sha256,curve25519-sha256@libssh.org,diffie-hellman-group16-sha512,diffie-hellman-group18-sha512"
  if sshd -T -f /dev/null -o "KexAlgorithms=sntrup761x25519-sha512@openssh.com" >/dev/null 2>&1; then
    printf '%s,%s\n' "sntrup761x25519-sha512@openssh.com" "$base"
  else
    printf '%s\n' "$base"
  fi
}

build_hardening_header() {
  local auth_mode="${1:-key}" custom_port="${2:-}" kex_list="${3:-}"
  if [ -z "$kex_list" ]; then
    kex_list=$(build_kex_list)
  fi
  echo "# BEGIN serverup hardening"
  if [ -n "$custom_port" ]; then
    echo "Port ${custom_port}"
  fi
  echo "PermitRootLogin no"
  case "$auth_mode" in
    key)
      echo "PasswordAuthentication no"
      echo "KbdInteractiveAuthentication no"
      echo "AuthenticationMethods publickey"
      echo "PubkeyAuthentication yes"
      ;;
    password)
      echo "PasswordAuthentication yes"
      echo "PubkeyAuthentication yes"
      ;;
    tailscale)
      echo "PasswordAuthentication no"
      echo "KbdInteractiveAuthentication no"
      echo "PubkeyAuthentication yes"
      ;;
    *)
      echo "Invalid auth mode: ${auth_mode}" >&2
      return 1
      ;;
  esac
  echo "PermitEmptyPasswords no"
  echo "PermitUserEnvironment no"
  echo "HostbasedAuthentication no"
  echo "IgnoreRhosts yes"
  echo "X11Forwarding no"
  echo "Compression no"
  echo "UseDNS no"
  echo "LoginGraceTime 20"
  echo "MaxAuthTries 3"
  echo "ClientAliveInterval 300"
  echo "ClientAliveCountMax 2"
  echo "TCPKeepAlive no"
  echo "LogLevel VERBOSE"
  echo "Banner /etc/issue.net"
  echo "Ciphers chacha20-poly1305@openssh.com,aes256-gcm@openssh.com,aes128-gcm@openssh.com"
  echo "MACs hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com"
  echo "KexAlgorithms ${kex_list}"
  echo "# END serverup hardening"
}

cmd_provision() {
  ensure_prereqs
  local username="${1:-}"
  shift || true
  validate_username "$username"

  local github_user="" raw_key="" no_key=0 password_stdin=0 sudo_mode="nopasswd"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --github)         github_user="${2:-}"; shift 2 ;;
      --key)            raw_key="${2:-}"; shift 2 ;;
      --no-key)         no_key=1; shift ;;
      --password-stdin) password_stdin=1; shift ;;
      --sudo-mode)      sudo_mode="${2:-}"; shift 2 ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
  done

  [[ "$sudo_mode" == "nopasswd" || "$sudo_mode" == "password" ]] || {
    echo "Invalid --sudo-mode (use nopasswd or password): ${sudo_mode}" >&2
    exit 1
  }

  if [ -z "$github_user" ] && [ -z "$raw_key" ] && [ "$no_key" -eq 0 ] && [ "$password_stdin" -eq 0 ]; then
    echo "Provide --github <username>, --key <ssh-public-key>, --no-key, or --password-stdin." >&2
    exit 1
  fi

  local user_pw=""
  if [ "$password_stdin" -eq 1 ]; then
    IFS= read -r user_pw || true
    [[ -n "$user_pw" ]] || {
      echo "Password from stdin cannot be empty." >&2
      exit 1
    }
  fi

  if [ "$sudo_mode" = "password" ] && [ "$password_stdin" -eq 0 ]; then
    local pw_status=""
    if id "$username" >/dev/null 2>&1; then
      pw_status=$(passwd -S "$username" 2>/dev/null | awk '{print $2}' || true)
    fi
    if [ "$pw_status" != "P" ]; then
      echo "Refusing --sudo-mode password: user ${username} has no unlocked password (pass --password-stdin)." >&2
      exit 1
    fi
  fi

  WORKDIR=$(mktemp -d)

  local has_keys=0
  if [ -n "$github_user" ]; then
    validate_github_user "$github_user"
    curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
      --connect-timeout 8 --max-time 25 --max-filesize 1048576 \
      "https://github.com/${github_user}.keys" -o "${WORKDIR}/keys.pub" || {
      echo "Failed to fetch keys from https://github.com/${github_user}.keys" >&2
      exit 1
    }
    validate_key_file "${WORKDIR}/keys.pub" "$WORKDIR"
    has_keys=1
  elif [ -n "$raw_key" ]; then
    [[ "$raw_key" != *$'\n'* && "$raw_key" != *$'\r'* ]] || { echo "Provide a single SSH key." >&2; exit 1; }
    printf '%s\n' "$raw_key" > "${WORKDIR}/keys.pub"
    validate_key_file "${WORKDIR}/keys.pub" "$WORKDIR"
    has_keys=1
  fi

  if [ "$sudo_mode" = "nopasswd" ]; then
    printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$username" > "${WORKDIR}/sudoers"
    visudo -cf "${WORKDIR}/sudoers" >/dev/null
  fi

  if ! id "$username" >/dev/null 2>&1; then
    if command -v adduser >/dev/null 2>&1; then
      adduser --disabled-password --gecos '' "$username" >/dev/null
    else
      useradd -m -s /bin/bash "$username"
    fi
  fi

  if [ "$password_stdin" -eq 1 ]; then
    printf '%s:%s\n' "$username" "$user_pw" | chpasswd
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
  if [ "$sudo_mode" = "nopasswd" ]; then
    install -m 440 "${WORKDIR}/sudoers" "/etc/sudoers.d/90-${username}"
  else
    rm -f "/etc/sudoers.d/90-${username}"
  fi

  local added=0
  if [ "$has_keys" -eq 1 ]; then
    install -d -m 700 -o "$username" -g "$user_group" "${user_home}/.ssh"
    touch "${user_home}/.ssh/authorized_keys"

    local line
    while IFS= read -r line || [[ -n "$line" ]]; do
      [[ -n "$line" ]] || continue
      if ! grep -Fqx -- "$line" "${user_home}/.ssh/authorized_keys"; then
        printf '%s\n' "$line" >> "${user_home}/.ssh/authorized_keys"
        added=$((added + 1))
      fi
    done < "${WORKDIR}/keys.pub"

    chmod 600 "${user_home}/.ssh/authorized_keys"
    chown "${username}:${user_group}" "${user_home}/.ssh/authorized_keys"

    [ "$(stat -c '%u:%g:%a' "${user_home}/.ssh")" = "${user_uid}:${user_gid}:700" ] || {
      echo "Verification failed for .ssh permissions." >&2; exit 1
    }
    [ "$(stat -c '%u:%g:%a' "${user_home}/.ssh/authorized_keys")" = "${user_uid}:${user_gid}:600" ] || {
      echo "Verification failed for authorized_keys permissions." >&2; exit 1
    }
  fi

  echo "OK provisioned ${username} (keys added: ${added}, sudo: ${sudo_mode})"
}

query_ssh_journal() {
  local since_ts="${1:-0}"
  local jargs=(--no-pager -o cat)
  [ "$since_ts" -gt 0 ] && jargs+=(--since "@${since_ts}")
  # OpenSSH < 9.8 logs under _COMM=sshd; OpenSSH 9.8+/10 (Debian 13) uses sshd-session & sshd-auth
  journalctl "${jargs[@]}" _UID=0 _COMM=sshd + _UID=0 _COMM=sshd-session + _UID=0 _COMM=sshd-auth 2>/dev/null
}

cmd_verify_session() {
  local username="${1:-}" client_ip="${2:-}" client_port="${3:-}" since_ts="${4:-0}" auth_mode="${5:-key}"
  validate_username "$username"
  [[ "$client_ip" =~ ^[0-9a-fA-F.:]+$ && "$client_port" =~ ^[0-9]+$ && "$since_ts" =~ ^[0-9]+$ ]] || {
    echo "Usage: verify-session <user> <client_ip> <client_port> [since_epoch] [key|password]" >&2
    exit 1
  }

  local ip_escaped="${client_ip//./\\.}"
  local method_re="publickey"
  [ "$auth_mode" = "password" ] && method_re="(password|publickey)"

  local pattern="^Accepted ${method_re} for ${username} from ${ip_escaped} port ${client_port} ssh2"
  if command -v journalctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    if query_ssh_journal "$since_ts" | grep -Eq -- "$pattern"; then
      echo "VERIFIED_SESSION journal"
      return 0
    fi
    echo "No matching Accepted ${method_re} journal entry found for ${username} from ${client_ip}:${client_port}." >&2
    return 1
  fi
  if [ -r /var/log/auth.log ] && grep -Eq -- "sshd(-session|-auth)?\\[[0-9]+\\]: Accepted ${method_re} for ${username} from ${ip_escaped} port ${client_port} ssh2" /var/log/auth.log; then
    echo "VERIFIED_SESSION auth.log"
    return 0
  fi
  echo "No matching Accepted ${method_re} log entry found for ${username} from ${client_ip}:${client_port}." >&2
  return 1
}

cmd_verify_recent() {
  local username="${1:-}" since_ts="${2:-0}"
  shift 2 || true
  validate_username "$username"
  [[ "$since_ts" =~ ^[0-9]+$ ]] || {
    echo "Usage: verify-recent <user> <since_epoch> [--auth-mode key|password]" >&2
    exit 1
  }

  local auth_mode="key" expected_port=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --auth-mode) auth_mode="${2:-key}"; shift 2 ;;
      --port)      expected_port="${2:-}"; shift 2 ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
  done
  if [ -n "$expected_port" ]; then
    [[ "$expected_port" =~ ^[0-9]+$ ]] && (( 10#$expected_port >= 1 && 10#$expected_port <= 65535 )) || {
      echo "Invalid --port: ${expected_port}" >&2; exit 1
    }
  fi

  local method_re="publickey"
  [ "$auth_mode" = "password" ] && method_re="(password|publickey)"

  local pattern="^Accepted ${method_re} for ${username} from [0-9a-fA-F.:]+ port [0-9]+ ssh2"
  local found_source=""
  if command -v journalctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    if query_ssh_journal "$since_ts" | grep -Eq -- "$pattern"; then
      found_source="journal"
    else
      echo "No recent Accepted ${method_re} journal login found for ${username}." >&2
      return 1
    fi
  elif [ -r /var/log/auth.log ] && tail -n 200 /var/log/auth.log | grep -Eq -- "sshd(-session|-auth)?\\[[0-9]+\\]: Accepted ${method_re} for ${username} from [0-9a-fA-F.:]+ port [0-9]+ ssh2"; then
    found_source="auth.log"
  else
    echo "No recent Accepted ${method_re} login found for ${username}." >&2
    return 1
  fi

  if [ -n "$expected_port" ] && command -v ss >/dev/null 2>&1; then
    if ! ss -H -tnp state established "( sport = :${expected_port} )" 2>/dev/null | grep -Eq 'sshd'; then
      echo "No active SSH connection detected on target port ${expected_port}; connect with -p ${expected_port} and keep that window open." >&2
      return 1
    fi
  fi
  echo "VERIFIED_RECENT ${found_source}"
  return 0
}

cmd_stage_port() {
  ensure_prereqs
  local port="${1:-}" cur_port="22" ts_only=0
  shift || true
  if [ "$#" -gt 0 ] && [[ "$1" =~ ^[0-9]+$ ]]; then
    cur_port="$1"
    shift
  fi
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --tailscale-only) ts_only=1; shift ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
  done
  validate_custom_port "$port" 1
  [[ "$cur_port" =~ ^[0-9]+$ ]] && (( cur_port >= 1 && cur_port <= 65535 )) || cur_port=22

  local sshd_config=/etc/ssh/sshd_config
  WORKDIR=$(mktemp -d)

  install -d -m 0755 /run/sshd
  sshd -t
  check_no_nested_match "$sshd_config"

  allow_port_in_active_ufw "$port" "$ts_only"

  {
    echo "# BEGIN serverup stage-port"
    echo "Port ${cur_port}"
    [ "$port" != "$cur_port" ] && echo "Port ${port}"
    echo "# END serverup stage-port"
  } > "${WORKDIR}/sshd_config"
  sed '/^# BEGIN serverup stage-port$/,/^# END serverup stage-port$/d' "$sshd_config" >> "${WORKDIR}/sshd_config"

  sshd -t -f "${WORKDIR}/sshd_config"

  cp -p "$sshd_config" "${WORKDIR}/original"
  local had_dropin=0
  if [ -f "$SSH_SOCKET_DROPIN" ]; then
    cp -p "$SSH_SOCKET_DROPIN" "${WORKDIR}/original.dropin"
    had_dropin=1
  fi

  install -m 600 "${WORKDIR}/sshd_config" "$sshd_config"
  if ssh_socket_managed; then
    if [ "$port" != "$cur_port" ]; then
      write_socket_port_dropin "$cur_port" "$port"
    else
      write_socket_port_dropin "$port"
    fi
  fi

  if ! reload_ssh_service 1; then
    cp -p "${WORKDIR}/original" "$sshd_config"
    restore_socket_dropin "$had_dropin" "${WORKDIR}/original.dropin"
    reload_ssh_service 1 || true
    echo "SSH dual-port staging failed; original configuration restored." >&2
    exit 1
  fi

  echo "OK SSH listening on ports ${cur_port} and ${port} (verify login on ${port} before locking down)"
}

cmd_stage_password() {
  ensure_prereqs
  local sshd_config=/etc/ssh/sshd_config
  if sshd -T 2>/dev/null | grep -Fxq 'passwordauthentication yes'; then
    echo "OK PasswordAuthentication already enabled"
    return 0
  fi

  WORKDIR=$(mktemp -d)
  install -d -m 0755 /run/sshd
  sshd -t
  check_no_nested_match "$sshd_config"

  {
    echo "# BEGIN serverup stage-auth"
    echo "PasswordAuthentication yes"
    echo "# END serverup stage-auth"
  } > "${WORKDIR}/sshd_config"
  sed '/^# BEGIN serverup stage-auth$/,/^# END serverup stage-auth$/d' "$sshd_config" >> "${WORKDIR}/sshd_config"
  sshd -t -f "${WORKDIR}/sshd_config"

  cp -p "$sshd_config" "${WORKDIR}/original"
  install -m 600 "${WORKDIR}/sshd_config" "$sshd_config"
  if ! reload_ssh_service 0; then
    cp -p "${WORKDIR}/original" "$sshd_config"
    reload_ssh_service 0 || true
    echo "Failed to stage PasswordAuthentication yes; original configuration restored." >&2
    exit 1
  fi
  echo "OK staged PasswordAuthentication yes for verification"
}

cmd_unstage() {
  ensure_prereqs
  local sshd_config=/etc/ssh/sshd_config
  if ! grep -q '^# BEGIN serverup stage-' "$sshd_config" 2>/dev/null; then
    return 0
  fi
  WORKDIR=$(mktemp -d)
  sed '/^# BEGIN serverup stage-port$/,/^# END serverup stage-port$/d' "$sshd_config" \
    | sed '/^# BEGIN serverup stage-auth$/,/^# END serverup stage-auth$/d' > "${WORKDIR}/sshd_config"
  sshd -t -f "${WORKDIR}/sshd_config"
  cp -p "$sshd_config" "${WORKDIR}/original"
  local had_dropin=0
  if [ -f "$SSH_SOCKET_DROPIN" ]; then
    cp -p "$SSH_SOCKET_DROPIN" "${WORKDIR}/original.dropin"
    had_dropin=1
  fi
  install -m 600 "${WORKDIR}/sshd_config" "$sshd_config"
  if ssh_socket_managed; then
    local rem_ports=() p
    while IFS= read -r p; do
      [[ "$p" =~ ^[0-9]+$ ]] && rem_ports+=("$p")
    done < <(sshd -T -f "${WORKDIR}/sshd_config" 2>/dev/null | awk '$1 == "port" {print $2}')
    [ "${#rem_ports[@]}" -gt 0 ] || rem_ports=(22)
    write_socket_port_dropin "${rem_ports[@]}"
    if ! reload_ssh_service 1; then
      cp -p "${WORKDIR}/original" "$sshd_config"
      restore_socket_dropin "$had_dropin" "${WORKDIR}/original.dropin"
      reload_ssh_service 1 || true
      exit 1
    fi
  else
    if ! reload_ssh_service 0; then
      cp -p "${WORKDIR}/original" "$sshd_config"
      reload_ssh_service 0 || true
      exit 1
    fi
  fi
  echo "OK unstaged temporary SSH settings"
}

cmd_harden() {
  ensure_prereqs
  local username="${1:-}"
  shift || true
  validate_username "$username"

  local pre_verified=0 auth_mode="key" custom_port="" ts_only=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --verified)       pre_verified=1; shift ;;
      --auth-mode)      auth_mode="${2:-key}"; shift 2 ;;
      --port)           custom_port="${2:-}"; shift 2 ;;
      --tailscale-only) ts_only=1; shift ;;
      *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
  done

  [[ "$auth_mode" == "key" || "$auth_mode" == "password" || "$auth_mode" == "tailscale" ]] || {
    echo "Invalid --auth-mode (use key, password, or tailscale): ${auth_mode}" >&2
    exit 1
  }
  if [ -n "$custom_port" ]; then
    validate_custom_port "$custom_port" 1
  fi

  if [ "$pre_verified" -eq 0 ]; then
    if [ "$auth_mode" = "tailscale" ]; then
      echo "Refusing tailscale SSH hardening without --verified after live tailscale0 login confirmation." >&2
      exit 1
    fi
    [[ "${SUDO_USER:-}" = "$username" ]] || {
      echo "Run harden via sudo from the verified ${username} SSH session (keep root open until verified)." >&2
      exit 1
    }
    if [ -n "${SSH_CONNECTION:-}" ]; then
      local c_ip c_port _s_ip _s_port _extra
      read -r c_ip c_port _s_ip _s_port _extra <<< "$SSH_CONNECTION"
      if [ -n "${c_ip:-}" ] && [[ "${c_port:-}" =~ ^[0-9]+$ ]]; then
        cmd_verify_session "$username" "$c_ip" "$c_port" 0 "$auth_mode" >/dev/null || {
          echo "Current ${username} session is not proven in system logs; refusing to lock SSH." >&2
          exit 1
        }
      else
        echo "Malformed SSH_CONNECTION; verify login first or pass --verified." >&2
        exit 1
      fi
    else
      echo "SSH_CONNECTION unavailable (stripped by sudo); verify login first and pass --verified." >&2
      exit 1
    fi
  fi

  local sshd_config=/etc/ssh/sshd_config
  WORKDIR=$(mktemp -d)

  install -d -m 0755 /run/sshd
  sshd -t
  check_no_nested_match "$sshd_config"

  build_hardening_header "$auth_mode" "$custom_port" > "${WORKDIR}/sshd_config"
  if [ -n "$custom_port" ]; then
    sed '/^# BEGIN server-template hardening$/,/^# END server-template hardening$/d' "$sshd_config" \
      | sed '/^# BEGIN serverup hardening$/,/^# END serverup hardening$/d' \
      | sed '/^# BEGIN serverup stage-port$/,/^# END serverup stage-port$/d' \
      | sed '/^# BEGIN serverup stage-auth$/,/^# END serverup stage-auth$/d' \
      | sed -E 's/^([[:space:]]*[Pp][Oo][Rr][Tt][[:space:]]+)/# serverup-retired: \1/' >> "${WORKDIR}/sshd_config"
  else
    sed '/^# BEGIN server-template hardening$/,/^# END server-template hardening$/d' "$sshd_config" \
      | sed '/^# BEGIN serverup hardening$/,/^# END serverup hardening$/d' \
      | sed '/^# BEGIN serverup stage-port$/,/^# END serverup stage-port$/d' \
      | sed '/^# BEGIN serverup stage-auth$/,/^# END serverup stage-auth$/d' >> "${WORKDIR}/sshd_config"
  fi

  sshd -t -f "${WORKDIR}/sshd_config"
  local effective expected expected_list=()
  effective=$(sshd -T -f "${WORKDIR}/sshd_config")
  expected_list=('permitrootlogin no' 'permitemptypasswords no' 'pubkeyauthentication yes' 'x11forwarding no' 'compression no' 'logingracetime 20' 'maxauthtries 3' 'loglevel VERBOSE')
  if [ "$auth_mode" = "key" ]; then
    expected_list+=('passwordauthentication no' 'kbdinteractiveauthentication no' 'authenticationmethods publickey')
  elif [ "$auth_mode" = "password" ]; then
    expected_list+=('passwordauthentication yes')
  elif [ "$auth_mode" = "tailscale" ]; then
    expected_list+=('passwordauthentication no' 'kbdinteractiveauthentication no')
  fi
  if [ -n "$custom_port" ]; then
    expected_list+=("port ${custom_port}")
  fi

  for expected in "${expected_list[@]}"; do
    grep -Fxq "$expected" <<< "$effective" || {
      echo "Effective SSH setting failed: ${expected}" >&2
      exit 1
    }
  done

  if [ -n "$custom_port" ]; then
    allow_port_in_active_ufw "$custom_port" "$ts_only"
  fi

  cp -p "$sshd_config" "${WORKDIR}/original"
  cp -p "$sshd_config" "${sshd_config}.backup_$(date +%Y%m%d%H%M%S)"
  local had_dropin=0
  if [ -f "$SSH_SOCKET_DROPIN" ]; then
    cp -p "$SSH_SOCKET_DROPIN" "${WORKDIR}/original.dropin"
    had_dropin=1
  fi

  install -m 600 "${WORKDIR}/sshd_config" "$sshd_config"
  local port_changed=0
  if [ -n "$custom_port" ]; then
    port_changed=1
    if ssh_socket_managed; then
      write_socket_port_dropin "$custom_port"
    fi
  fi

  if ! reload_ssh_service "$port_changed"; then
    cp -p "${WORKDIR}/original" "$sshd_config"
    restore_socket_dropin "$had_dropin" "${WORKDIR}/original.dropin"
    reload_ssh_service "$port_changed" || true
    echo "SSH reload failed; original configuration restored." >&2
    exit 1
  fi

  echo "OK SSH hardened (mode=${auth_mode}, port=${custom_port:-preserved}, modern crypto active)"
}

case "${1:-}" in
  provision)      shift; cmd_provision "$@" ;;
  verify-session) shift; cmd_verify_session "$@" ;;
  verify-recent)  shift; cmd_verify_recent "$@" ;;
  stage-port)     shift; cmd_stage_port "$@" ;;
  stage-password) shift; cmd_stage_password "$@" ;;
  unstage)        shift; cmd_unstage "$@" ;;
  harden)         shift; cmd_harden "$@" ;;
  *)
    echo "Usage: $0 {provision|verify-session|verify-recent|stage-port|stage-password|unstage|harden} ..." >&2
    exit 64
    ;;
esac
