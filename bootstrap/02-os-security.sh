#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Bootstrap 02 — OS Hardening, zram + Swap, UFW + DOCKER-USER, Reaction (Rust)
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
  ubuntu:22.04|ubuntu:24.04|debian:12) ;;
  *) echo "Supported hosts: Ubuntu 22.04/24.04 or Debian 12 (found ${ID}:${VERSION_ID})." >&2; exit 1 ;;
esac

for dependency in systemctl sshd ss openssl; do
  command -v "$dependency" >/dev/null || { echo "Missing prerequisite: $dependency" >&2; exit 1; }
done

install -d -m 0755 /run/sshd
sshd -t
SSH_CONFIG=$(sshd -T) || { echo 'Cannot read SSH configuration.' >&2; exit 1; }
SSH_PORTS=$(awk '$1 == "port" {print $2}' <<< "$SSH_CONFIG")
[[ -n "$SSH_PORTS" ]] || { echo 'No SSH ports found; firewall unchanged.' >&2; exit 1; }
for SSH_PORT in $SSH_PORTS; do
  [[ "$SSH_PORT" =~ ^[0-9]+$ ]] && ((SSH_PORT >= 1 && SSH_PORT <= 65535)) || { echo 'Invalid SSH port.' >&2; exit 1; }
done

# Read active profiles and ports from .env if present
# Also include any systemd ssh.socket ListenStream ports on Ubuntu 24.04+
if [ -d /run/systemd/system ] && systemctl is-active --quiet ssh.socket 2>/dev/null; then
  SOCKET_PORTS=$(systemctl show ssh.socket -p Listen --value 2>/dev/null | grep -oE ':[0-9]+ \(Stream\)' | grep -oE '[0-9]+' || true)
  for sp in $SOCKET_PORTS; do
    if [[ "$sp" =~ ^[0-9]+$ ]] && ((sp >= 1 && sp <= 65535)) && ! grep -Fxq "$sp" <<< "$SSH_PORTS"; then
      SSH_PORTS="${SSH_PORTS}"$'\n'"${sp}"
    fi
  done
fi

get_env_val() {
  local val=""
  if [ -f .env ]; then
    val=$(sed -n "s/^${1}=//p" .env | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  fi
  printf '%s' "${val:-$2}"
}

validate_port() {
  [[ "$1" =~ ^[0-9]+$ ]] && ((10#$1 >= 1 && 10#$1 <= 65535)) || { echo "Invalid port: $1" >&2; exit 1; }
}

SERVER_TZ=$(get_env_val TZ "Europe/Moscow")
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

echo "🕒 [1/5] Timezone (${SERVER_TZ}) & file descriptor limits..."
timedatectl set-timezone "$SERVER_TZ" >/dev/null 2>&1 || true

cat > /etc/security/limits.d/99-server-v2.conf <<'EOF'
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
EOF

echo "🛡️ [2/5] Kernel hardening (sysctl), zram & 2GB swap..."
# Loose rp_filter (=2) prevents asymmetric packet drops on multi-NIC cloud VPCs & VPNs
cat > /etc/sysctl.d/99-server-hardening.conf <<'EOF'
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.conf.all.rp_filter = 2
net.ipv4.conf.default.rp_filter = 2
vm.swappiness = 15
vm.vfs_cache_pressure = 50
EOF
sysctl --system >/dev/null 2>&1 || true

# 2GB disk swap fallback (prevents OOM during builds on 4 GB VPS)
SWAP_SIZE_KB=$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo)
if [ "${SWAP_SIZE_KB:-0}" -lt 1500000 ]; then
  if [ ! -e /swapfile ]; then
    echo "Creating 2GB /swapfile..."
    if ! fallocate -l 2G /swapfile 2>/dev/null; then
      dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    fi
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon -p 10 /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
    echo "✅ 2GB /swapfile enabled (priority 10)."
  else
    echo "ℹ️ /swapfile already exists; leaving unchanged."
  fi
fi

echo "📦 [3/5] Installing system packages, zram, certbot & unattended-upgrades..."
while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
  echo "⏳ Waiting for apt lock..."
  sleep 3
done

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y \
  sudo ufw nano curl wget git htop ca-certificates gnupg lsb-release \
  age certbot python3 unattended-upgrades

# Enable zram (35% compressed in-RAM swap, higher priority than disk swap) and
# restart zramswap so our zstd/35% config replaces dpkg's ~256MB default immediately
if apt-get install -y zram-tools >/dev/null 2>&1; then
  cat > /etc/default/zramswap <<'EOF'
ALGO=zstd
PERCENT=35
PRIORITY=100
EOF
  systemctl enable zramswap >/dev/null 2>&1 || true
  systemctl restart zramswap >/dev/null 2>&1 || true
  echo "✅ zram compressed swap (zstd, 35%, priority 100) active."
fi

if [ ! -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
fi
systemctl enable --now unattended-upgrades

echo "🦀 [4/5] Installing intrusion prevention (Reaction Rust, fallback to Fail2Ban)..."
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
  - ['sh', '-c', 'iptables -w -C INPUT -j reaction 2>/dev/null || iptables -w -I INPUT -j reaction']
  - ['sh', '-c', 'ip6tables -w -N reaction 2>/dev/null || ip6tables -w -F reaction || true']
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
    cmd: ['journalctl', '-n0', '-f', '-t', 'sshd']
    filters:
      failedlogin_v4:
        regex:
          - 'authentication failure;.*rhost=<ipv4>'
          - 'Failed (?:password|publickey) for .* from <ipv4>'
          - 'Invalid user .* from <ipv4>'
          - 'Connection closed by (?:authenticating|invalid) user .* <ipv4>'
          - 'Disconnected from (?:authenticating|invalid) user .* <ipv4>'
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
          - 'authentication failure;.*rhost=<ipv6>'
          - 'Failed (?:password|publickey) for .* from <ipv6>'
          - 'Invalid user .* from <ipv6>'
          - 'Connection closed by (?:authenticating|invalid) user .* <ipv6>'
          - 'Disconnected from (?:authenticating|invalid) user .* <ipv6>'
        retry: 5
        retryperiod: 10m
        actions:
          ban:
            cmd: ['sh', '-c', 'ip6tables -w -A reaction -s "$1" -j DROP || true', 'sh', '<ipv6>']
          unban:
            after: 1h
            cmd: ['sh', '-c', 'ip6tables -w -D reaction -s "$1" -j DROP || true', 'sh', '<ipv6>']
EOF
  systemctl enable reaction
  if ! [ -f /etc/reaction/config.yml ] || ! cmp -s "$REACTION_TMP" /etc/reaction/config.yml; then
    install -m 644 "$REACTION_TMP" /etc/reaction/config.yml
    systemctl restart reaction
  elif ! systemctl is-active --quiet reaction; then
    systemctl restart reaction
  fi
  rm -f "$REACTION_TMP"
  sleep 1
  systemctl is-active --quiet reaction
  echo "✅ Reaction (Rust IPS, ~6 MiB RAM, IPv4 + IPv6) active."
else
  echo "⚠️ Reaction APT mirror unavailable; falling back to Fail2Ban."
  apt-get install -y fail2ban python3-systemd
  mkdir -p /etc/fail2ban/jail.d
  cat > /etc/fail2ban/jail.d/99-server-template.local <<EOF
[sshd]
enabled = true
bantime = 3600
findtime = 600
maxretry = 5
port = $(tr '\n' ',' <<< "$SSH_PORTS" | sed 's/,$//')
backend = systemd
EOF
  fail2ban-client -t
  systemctl enable --now fail2ban
  systemctl restart fail2ban
  for ((attempt = 0; attempt < 15; attempt++)); do
    fail2ban-client status sshd >/dev/null 2>&1 && break
    sleep 1
  done
  fail2ban-client status sshd >/dev/null
  echo "✅ Fail2Ban active."
fi

echo "🔥 [5/5] Configuring UFW & DOCKER-USER firewall protection..."
for SSH_PORT in $SSH_PORTS; do
  ufw allow "${SSH_PORT}/tcp" comment 'SSH'
done
ufw default deny incoming
ufw default allow outgoing
ufw allow 80/tcp comment 'HTTP'
ufw allow 443/tcp comment 'HTTPS'
ufw allow 443/udp comment 'HTTP/3 QUIC'

if has_profile mail; then
  ufw allow "${MAIL_SMTP_PORT}/tcp" comment 'SMTP'
  ufw allow "${MAIL_SMTPS_PORT}/tcp" comment 'SMTPS'
  ufw allow "${MAIL_SUBMISSION_PORT}/tcp" comment 'Submission'
  ufw allow "${MAIL_IMAPS_PORT}/tcp" comment 'IMAPS'
  ufw allow "${MAIL_SIEVE_PORT}/tcp" comment 'ManageSieve'
else
  for mp in "$MAIL_SMTP_PORT" "$MAIL_SMTPS_PORT" "$MAIL_SUBMISSION_PORT" "$MAIL_IMAPS_PORT" "$MAIL_SIEVE_PORT"; do
    ufw delete allow "${mp}/tcp" >/dev/null 2>&1 || true
  done
fi

if has_profile wg-easy; then
  ufw allow "${WG_UDP_PORT}/udp" comment 'WireGuard VPN'
else
  ufw delete allow "${WG_UDP_PORT}/udp" >/dev/null 2>&1 || true
fi

# Close Docker's default UFW bypass via DOCKER-USER chain (idempotent, flush-on-reload,
# matching pre-DNAT --ctorigdstport and container interfaces instead of RFC1918 source IPs)
build_docker_user_rules() {
  cat <<EOF
# BEGIN SERVER-V2 DOCKER-USER
*filter
:DOCKER-USER - [0:0]
-F DOCKER-USER
-A DOCKER-USER -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A DOCKER-USER -i docker0 ! -m conntrack --ctstate DNAT -j RETURN
-A DOCKER-USER -i br-+ ! -m conntrack --ctstate DNAT -j RETURN
-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 80 -j RETURN
-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN
-A DOCKER-USER -p udp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN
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
# END SERVER-V2 DOCKER-USER
EOF
}

DOCKER_USER_RULES=$(build_docker_user_rules)

for rules_file in /etc/ufw/after.rules /etc/ufw/after6.rules; do
  if [ -f "$rules_file" ]; then
    sed -i '/^# BEGIN SERVER-V2 DOCKER-USER$/,/^# END SERVER-V2 DOCKER-USER$/d' "$rules_file"
    printf '\n%s\n' "$DOCKER_USER_RULES" >> "$rules_file"
  fi
done

ufw --force enable
ufw reload >/dev/null 2>&1 || true
echo "✅ OS security, zram/swap, IPS, and UFW + DOCKER-USER configured."
