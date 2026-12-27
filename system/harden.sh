#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — OS Hardening, BBR, zram + Disk-Checked Swap, Reaction/Fail2Ban,
#            UFW + DOCKER-USER & Kernel Runtime Verification
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

[[ "$(uname -s)" = Linux && -f /etc/os-release ]] || { echo 'Supported Linux host required.' >&2; exit 1; }
# shellcheck source=/dev/null
. /etc/os-release
case "${ID}:${VERSION_ID}" in
  ubuntu:22.04|ubuntu:24.04|debian:12|debian:13) ;;
  *) echo "Supported hosts: Ubuntu 22.04/24.04 or Debian 12/13 (found ${ID}:${VERSION_ID})." >&2; exit 1 ;;
esac

for dependency in systemctl sshd ss openssl; do
  command -v "$dependency" >/dev/null || { echo "Missing prerequisite: $dependency" >&2; exit 1; }
done

# Multi-source SSH port discovery:
# 1) sshd -T effective config  2) systemd ssh.socket (Ubuntu 24.04+)
# 3) live ss -lntp sshd sockets  4) active $SSH_CONNECTION server port
install -d -m 0755 /run/sshd
sshd -t
SSH_CONFIG=$(sshd -T) || { echo 'Cannot read SSH configuration.' >&2; exit 1; }
SSH_PORTS=$(awk '$1 == "port" {print $2}' <<< "$SSH_CONFIG")
[[ -n "$SSH_PORTS" ]] || { echo 'No SSH ports found; firewall unchanged.' >&2; exit 1; }

if [ -d /run/systemd/system ] && systemctl is-active --quiet ssh.socket 2>/dev/null; then
  SOCKET_PORTS=$(systemctl show ssh.socket -p Listen --value 2>/dev/null | grep -oE ':[0-9]+ \(Stream\)' | grep -oE '[0-9]+' || true)
  for sp in $SOCKET_PORTS; do
    SSH_PORTS="${SSH_PORTS}"$'\n'"${sp}"
  done
fi

LIVE_PORTS=$(ss -H -lntp 2>/dev/null | awk '/\(\("sshd"/ {print $4}' | awk -F: '{print $NF}' || true)
for lp in $LIVE_PORTS; do
  SSH_PORTS="${SSH_PORTS}"$'\n'"${lp}"
done

if [ -n "${SSH_CONNECTION:-}" ]; then
  read -r _ _ _ CONN_PORT _extra <<< "$SSH_CONNECTION"
  if [ -z "${_extra:-}" ] && [[ "${CONN_PORT:-}" =~ ^[0-9]+$ ]]; then
    SSH_PORTS="${SSH_PORTS}"$'\n'"${CONN_PORT}"
  fi
fi

SSH_PORTS=$(awk '/^[0-9]+$/ && !seen[$1]++ {print $1}' <<< "$SSH_PORTS")
[[ -n "$SSH_PORTS" ]] || { echo 'No SSH ports confirmed; firewall unchanged.' >&2; exit 1; }
for SSH_PORT in $SSH_PORTS; do
  [[ "$SSH_PORT" =~ ^[0-9]+$ ]] && ((SSH_PORT >= 1 && SSH_PORT <= 65535)) || { echo "Invalid SSH port: ${SSH_PORT}" >&2; exit 1; }
done

# Read active profiles and ports from DATA_DIR/.env if present
DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
ENV_FILE="${SERVER_ENV_FILE:-${DATA_DIR}/.env}"
[ -f "$ENV_FILE" ] || ENV_FILE="${ROOT_DIR}/.env"

get_env_val() {
  local val=""
  if [ -f "$ENV_FILE" ]; then
    val=$(sed -n "s/^${1}=//p" "$ENV_FILE" | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  fi
  printf '%s' "${val:-$2}"
}

validate_port() {
  [[ "$1" =~ ^[0-9]+$ ]] && ((10#$1 >= 1 && 10#$1 <= 65535)) || { echo "Invalid port: $1" >&2; exit 1; }
}

SERVER_TZ=$(get_env_val TZ "UTC")
ACTIVE_PROFILES=$(get_env_val COMPOSE_PROFILES "")
WG_UDP_PORT=$(get_env_val WG_EASY_UDP_PORT "51820")
MAIL_SMTP_PORT=$(get_env_val MAIL_SMTP_PORT "25")
MAIL_SMTPS_PORT=$(get_env_val MAIL_SMTPS_PORT "465")
MAIL_SUBMISSION_PORT=$(get_env_val MAIL_SUBMISSION_PORT "587")
MAIL_IMAPS_PORT=$(get_env_val MAIL_IMAPS_PORT "993")
MAIL_SIEVE_PORT=$(get_env_val MAIL_SIEVE_PORT "4190")

for p in "$WG_UDP_PORT" "$MAIL_SMTP_PORT" "$MAIL_SMTPS_PORT" "$MAIL_SUBMISSION_PORT" "$MAIL_IMAPS_PORT" "$MAIL_SIEVE_PORT"; do
  validate_port "$p"
done

has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

echo "[1/5] Timezone (${SERVER_TZ}) & file descriptor limits..."
timedatectl set-timezone "$SERVER_TZ" >/dev/null 2>&1 || true

cat > /etc/security/limits.d/99-serverup.conf <<'EOF'
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
EOF

echo "[2/5] Kernel hardening (sysctl + BBR) & disk-checked swap..."
BBR_LINES=""
modprobe tcp_bbr >/dev/null 2>&1 || true
if sysctl -n net.ipv4.tcp_available_congestion_control 2>/dev/null | grep -qw bbr; then
  BBR_LINES=$'net.core.default_qdisc = fq\nnet.ipv4.tcp_congestion_control = bbr'
fi

cat > /etc/sysctl.d/99-serverup-hardening.conf <<EOF
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.conf.all.rp_filter = 2
net.ipv4.conf.default.rp_filter = 2
vm.swappiness = 15
vm.vfs_cache_pressure = 50
${BBR_LINES}
EOF
sysctl --system >/dev/null 2>&1 || true

# 2GB disk swap fallback (checks >= 2560 MB free to preserve at least 512 MB safety reserve)
SWAP_SIZE_KB=$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo)
if [ "${SWAP_SIZE_KB:-0}" -lt 1500000 ]; then
  if [ ! -e /swapfile ]; then
    AVAIL_MB=$(df -Pm / 2>/dev/null | awk 'NR==2 {print $4; exit}')
    if [[ "${AVAIL_MB:-0}" =~ ^[0-9]+$ ]] && (( AVAIL_MB >= 2560 )); then
      echo "Creating 2GB /swapfile..."
      if ! fallocate -l 2G /swapfile 2>/dev/null; then
        dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      fi
      chmod 600 /swapfile
      mkswap /swapfile >/dev/null
      swapon -p 10 /swapfile
      grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
    else
      echo "Skipping /swapfile creation: insufficient free disk space (${AVAIL_MB:-0} MB free; need >= 2560 MB)." >&2
    fi
  fi
fi

echo "[3/5] Installing security packages, zram & unattended-upgrades..."
while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
  sleep 3
done

export DEBIAN_FRONTEND=noninteractive
apt-get update -y >/dev/null
BASE_PKGS=(sudo ufw nano curl wget git ca-certificates gnupg lsb-release python3 unattended-upgrades)
has_profile openship && BASE_PKGS+=(certbot)
has_profile sso && BASE_PKGS+=(apache2-utils)
has_profile backup-cli && BASE_PKGS+=(age)
apt-get install -y "${BASE_PKGS[@]}" >/dev/null

if apt-get install -y zram-tools >/dev/null 2>&1; then
  cat > /etc/default/zramswap <<'EOF'
ALGO=zstd
PERCENT=35
PRIORITY=100
EOF
  systemctl enable zramswap >/dev/null 2>&1 || true
  systemctl restart zramswap >/dev/null 2>&1 || true
fi

if [ ! -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
fi
systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true

echo "[4/5] Configuring intrusion prevention (Reaction Rust, fallback Fail2Ban)..."
install_reaction() {
  mkdir -p /usr/share/keyrings &&
  curl -fsSL --connect-timeout 10 --max-time 30 https://azlux.fr/repo.gpg -o /usr/share/keyrings/azlux-archive-keyring.gpg &&
  cat > /etc/apt/preferences.d/azlux.pref <<'PREF' &&
Package: *
Pin: origin packages.azlux.fr
Pin-Priority: 100

Package: reaction
Pin: origin packages.azlux.fr
Pin-Priority: 500
PREF
  cat > /etc/apt/sources.list.d/azlux.sources <<'SRC' &&
Types: deb
URIs: https://packages.azlux.fr/debian/
Suites: stable
Components: main
Signed-By: /usr/share/keyrings/azlux-archive-keyring.gpg
SRC
  apt-get update -y &&
  apt-get install -y reaction || {
    rm -f /etc/apt/sources.list.d/azlux.sources /etc/apt/preferences.d/azlux.pref /usr/share/keyrings/azlux-archive-keyring.gpg
    return 1
  }
}

if command -v reaction >/dev/null 2>&1 || install_reaction >/dev/null 2>&1; then
  mkdir -p /etc/reaction
  REACTION_TMP=$(mktemp)
  cat > "$REACTION_TMP" <<'EOF'
start:
  - ['sh', '-c', 'iptables -w -N reaction 2>/dev/null || iptables -w -F reaction']
  - ['sh', '-c', 'iptables -w -A reaction -i lo -j RETURN']
  - ['sh', '-c', 'iptables -w -C INPUT -j reaction 2>/dev/null || iptables -w -I INPUT -j reaction']
  - ['sh', '-c', 'ip6tables -w -N reaction 2>/dev/null || ip6tables -w -F reaction || true']
  - ['sh', '-c', 'ip6tables -w -A reaction -i lo -j RETURN || true']
  - ['sh', '-c', 'ip6tables -w -C INPUT -j reaction 2>/dev/null || ip6tables -w -I INPUT -j reaction || true']
stop:
  - ['sh', '-c', 'iptables -w -D INPUT -j reaction 2>/dev/null || true']
  - ['sh', '-c', 'iptables -w -F reaction 2>/dev/null || true']
  - ['sh', '-c', 'iptables -w -X reaction 2>/dev/null || true']
  - ['sh', '-c', 'ip6tables -w -D INPUT -j reaction 2>/dev/null || true']
  - ['sh', '-c', 'ip6tables -w -F reaction 2>/dev/null || true']
  - ['sh', '-c', 'ip6tables -w -X reaction 2>/dev/null || true']
patterns:
  ipv4:
    regex: '(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)'
  ipv6:
    regex: '(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}'
streams:
  ssh:
    cmd: ['journalctl', '-n0', '-f', '-o', 'cat', '_UID=0', '_COMM=sshd']
    filters:
      failedlogin_v4:
        regex:
          - '^Failed (?:password|publickey) for (?:invalid user )?.* from <ipv4> port [0-9]+(?: ssh2)?$'
          - '^Invalid user .* from <ipv4> port [0-9]+$'
          - '^Connection closed by (?:authenticating|invalid) user .* <ipv4> port [0-9]+(?: \[preauth\])?$'
          - '^Disconnected from (?:authenticating|invalid) user .* <ipv4> port [0-9]+(?: \[preauth\])?$'
        retry: 5
        retryperiod: 10m
        actions:
          ban:
            cmd: ['iptables', '-w', '-A', 'reaction', '-s', '<ipv4>', '-j', 'DROP']
          unban:
            after: 1h
            cmd: ['iptables', '-w', '-D', 'reaction', '-s', '<ipv4>', '-j', 'DROP']
      failedlogin_v6:
        regex:
          - '^Failed (?:password|publickey) for (?:invalid user )?.* from <ipv6> port [0-9]+(?: ssh2)?$'
          - '^Invalid user .* from <ipv6> port [0-9]+$'
          - '^Connection closed by (?:authenticating|invalid) user .* <ipv6> port [0-9]+(?: \[preauth\])?$'
          - '^Disconnected from (?:authenticating|invalid) user .* <ipv6> port [0-9]+(?: \[preauth\])?$'
        retry: 5
        retryperiod: 10m
        actions:
          ban:
            cmd: ['sh', '-c', 'ip6tables -w -A reaction -s "$1" -j DROP || true', 'sh', '<ipv6>']
          unban:
            after: 1h
            cmd: ['sh', '-c', 'ip6tables -w -D reaction -s "$1" -j DROP || true', 'sh', '<ipv6>']
EOF
  systemctl enable reaction >/dev/null 2>&1
  if ! [ -f /etc/reaction/config.yml ] || ! cmp -s "$REACTION_TMP" /etc/reaction/config.yml; then
    install -m 644 "$REACTION_TMP" /etc/reaction/config.yml
    systemctl restart reaction
  elif ! systemctl is-active --quiet reaction; then
    systemctl restart reaction
  fi
  rm -f "$REACTION_TMP"
  sleep 1
  systemctl is-active --quiet reaction
else
  apt-get install -y fail2ban python3-systemd >/dev/null
  mkdir -p /etc/fail2ban/jail.d
  cat > /etc/fail2ban/jail.d/99-serverup.local <<EOF
[sshd]
enabled = true
bantime = 3600
findtime = 600
maxretry = 5
port = $(tr '\n' ',' <<< "$SSH_PORTS" | sed 's/,$//')
backend = systemd
EOF
  fail2ban-client -t >/dev/null
  systemctl enable --now fail2ban >/dev/null
  systemctl restart fail2ban
  for ((attempt = 0; attempt < 15; attempt++)); do
    fail2ban-client status sshd >/dev/null 2>&1 && break
    sleep 1
  done
  fail2ban-client status sshd >/dev/null
fi

echo "[5/5] Configuring UFW + DOCKER-USER & verifying kernel chains..."

# Resolve canonical systemd unit to avoid alias blind spots (inspired by vps-secure-script)
canonical_unit() {
  local unit="$1" frag resolved
  frag=$(systemctl show "$unit" --property=FragmentPath --value 2>/dev/null || true)
  if [[ "$frag" == /* && "$frag" != *$'\n'* ]]; then
    resolved=$(readlink -f -- "$frag" 2>/dev/null || true)
    [[ "$resolved" == /* && "$resolved" == *.service ]] && unit="${resolved##*/}"
  fi
  printf '%s\n' "$unit"
}

# Disable competing boot-time firewall persistence units without flushing active tables
seen_units=$'\n'
for unit in netfilter-persistent.service iptables-persistent.service nftables.service firewalld.service; do
  canon=$(canonical_unit "$unit")
  [[ "$seen_units" == *$'\n'"$canon"$'\n'* ]] && continue
  seen_units+="${canon}"$'\n'
  if systemctl is-enabled --quiet "$canon" 2>/dev/null; then
    echo "Disabling competing firewall persistence unit at boot: ${canon}"
    systemctl disable "$canon" >/dev/null 2>&1 || true
  fi
done

for SSH_PORT in $SSH_PORTS; do
  ufw allow "${SSH_PORT}/tcp" comment 'SSH' >/dev/null
done
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null

if has_profile openship; then
  ufw allow 80/tcp comment 'HTTP' >/dev/null
  ufw allow 443/tcp comment 'HTTPS' >/dev/null
  ufw allow 443/udp comment 'HTTP/3 QUIC' >/dev/null
else
  ufw delete allow 80/tcp >/dev/null 2>&1 || true
  ufw delete allow 443/tcp >/dev/null 2>&1 || true
  ufw delete allow 443/udp >/dev/null 2>&1 || true
fi

if has_profile mail; then
  ufw allow "${MAIL_SMTP_PORT}/tcp" comment 'SMTP' >/dev/null
  ufw allow "${MAIL_SMTPS_PORT}/tcp" comment 'SMTPS' >/dev/null
  ufw allow "${MAIL_SUBMISSION_PORT}/tcp" comment 'Submission' >/dev/null
  ufw allow "${MAIL_IMAPS_PORT}/tcp" comment 'IMAPS' >/dev/null
  ufw allow "${MAIL_SIEVE_PORT}/tcp" comment 'ManageSieve' >/dev/null
else
  for mp in "$MAIL_SMTP_PORT" "$MAIL_SMTPS_PORT" "$MAIL_SUBMISSION_PORT" "$MAIL_IMAPS_PORT" "$MAIL_SIEVE_PORT"; do
    ufw delete allow "${mp}/tcp" >/dev/null 2>&1 || true
  done
fi

if has_profile wg-easy; then
  ufw allow "${WG_UDP_PORT}/udp" comment 'WireGuard VPN' >/dev/null
else
  ufw delete allow "${WG_UDP_PORT}/udp" >/dev/null 2>&1 || true
fi

build_docker_user_rules() {
  cat <<EOF
# BEGIN SERVERUP DOCKER-USER
*filter
:DOCKER-USER - [0:0]
-F DOCKER-USER
-A DOCKER-USER -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A DOCKER-USER -i docker0 ! -m conntrack --ctstate DNAT -j RETURN
-A DOCKER-USER -i br-+ ! -m conntrack --ctstate DNAT -j RETURN
$(if has_profile openship; then printf '%s\n' \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 80 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN" \
  "-A DOCKER-USER -p udp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN"; fi)
$(if has_profile mail; then printf '%s\n' \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport ${MAIL_SMTP_PORT} -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport ${MAIL_SMTPS_PORT} -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport ${MAIL_SUBMISSION_PORT} -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport ${MAIL_IMAPS_PORT} -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport ${MAIL_SIEVE_PORT} -j RETURN"; fi)
$(if has_profile wg-easy; then printf '%s\n' \
  "-A DOCKER-USER -p udp -m conntrack --ctstate DNAT --ctorigdstport ${WG_UDP_PORT} -j RETURN"; fi)
-A DOCKER-USER -j DROP
COMMIT
# END SERVERUP DOCKER-USER
EOF
}

DOCKER_USER_RULES=$(build_docker_user_rules)

for rules_file in /etc/ufw/after.rules /etc/ufw/after6.rules; do
  if [ -f "$rules_file" ]; then
    sed -i '/^# BEGIN SERVER-V2 DOCKER-USER$/,/^# END SERVER-V2 DOCKER-USER$/d' "$rules_file"
    sed -i '/^# BEGIN SERVERUP DOCKER-USER$/,/^# END SERVERUP DOCKER-USER$/d' "$rules_file"
    printf '\n%s\n' "$DOCKER_USER_RULES" >> "$rules_file"
  fi
done

systemctl enable ufw >/dev/null 2>&1 || true
ufw --force enable >/dev/null
ufw reload >/dev/null

# Verify real kernel firewall state (do not trust `ufw status` alone)
if command -v iptables >/dev/null 2>&1; then
  for SSH_PORT in $SSH_PORTS; do
    iptables -S ufw-user-input 2>/dev/null | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j ACCEPT" || {
      echo "Kernel iptables verification failed: SSH port ${SSH_PORT}/tcp missing in ufw-user-input." >&2
      exit 1
    }
  done
  iptables -S DOCKER-USER 2>/dev/null | grep -Fqx -- "-A DOCKER-USER -j DROP" || {
    echo "Kernel iptables verification failed: DOCKER-USER default DROP rule missing." >&2
    exit 1
  }
fi

echo "OK OS hardened (BBR, zram/swap, IPS, UFW + DOCKER-USER verified in kernel)"
