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

sshd -t
SSH_CONFIG=$(sshd -T) || { echo 'Cannot read SSH configuration.' >&2; exit 1; }
SSH_PORTS=$(awk '$1 == "port" {print $2}' <<< "$SSH_CONFIG")
[[ -n "$SSH_PORTS" ]] || { echo 'No SSH ports found; firewall unchanged.' >&2; exit 1; }
for SSH_PORT in $SSH_PORTS; do
  [[ "$SSH_PORT" =~ ^[0-9]+$ ]] && ((SSH_PORT >= 1 && SSH_PORT <= 65535)) || { echo 'Invalid SSH port.' >&2; exit 1; }
done

# Read active profiles and timezone from .env if present
SERVER_TZ="Europe/Moscow"
ACTIVE_PROFILES=""
WG_UDP_PORT="51820"
if [ -f .env ]; then
  SERVER_TZ=$(sed -n 's/^TZ=//p' .env | tail -n 1 || true)
  SERVER_TZ=${SERVER_TZ:-Europe/Moscow}
  ACTIVE_PROFILES=$(sed -n 's/^COMPOSE_PROFILES=//p' .env | tail -n 1 || true)
  WG_UDP_PORT=$(sed -n 's/^WG_EASY_UDP_PORT=//p' .env | tail -n 1 || true)
  WG_UDP_PORT=${WG_UDP_PORT:-51820}
fi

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
cat > /etc/sysctl.d/99-server-hardening.conf <<'EOF'
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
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
    swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
    echo "✅ 2GB /swapfile enabled."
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

# Enable zram (compressed in-RAM swap, higher priority than disk swap) when kernel supports it
if apt-get install -y zram-tools >/dev/null 2>&1; then
  cat > /etc/default/zramswap <<'EOF'
ALGO=zstd
PERCENT=50
PRIORITY=100
EOF
  systemctl enable --now zramswap >/dev/null 2>&1 || true
  echo "✅ zram compressed swap configured."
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
  mkdir -p /usr/share/keyrings
  curl -fsSL --connect-timeout 10 --max-time 30 https://azlux.fr/repo.gpg -o /usr/share/keyrings/azlux-archive-keyring.gpg
  cat > /etc/apt/sources.list.d/azlux.sources <<'EOF'
Types: deb
URIs: https://packages.azlux.fr/debian/
Suites: stable
Components: main
Signed-By: /usr/share/keyrings/azlux-archive-keyring.gpg
EOF
  apt-get update -y
  apt-get install -y reaction
}

if command -v reaction >/dev/null 2>&1 || install_reaction >/dev/null 2>&1; then
  mkdir -p /etc/reaction
  cat > /etc/reaction/config.yml <<'EOF'
start:
  - ['sh', '-c', 'iptables -w -N reaction 2>/dev/null || iptables -w -F reaction']
  - ['sh', '-c', 'iptables -w -C INPUT -j reaction 2>/dev/null || iptables -w -I INPUT -j reaction']
stop:
  - ['sh', '-c', 'iptables -w -D INPUT -j reaction 2>/dev/null || true']
  - ['sh', '-c', 'iptables -w -F reaction 2>/dev/null || true']
  - ['sh', '-c', 'iptables -w -X reaction 2>/dev/null || true']
patterns:
  ip:
    regex: '(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)'
streams:
  ssh:
    cmd: ['journalctl', '-n0', '-fu', 'ssh.service']
    filters:
      failedlogin:
        regex:
          - 'authentication failure;.*rhost=<ip>'
          - 'Failed password for .* from <ip>'
          - 'Connection closed by authenticating user .* <ip>'
        retry: 5
        retryperiod: 10m
        actions:
          ban:
            cmd: ['iptables', '-w', '-A', 'reaction', '-s', '<ip>', '-j', 'DROP']
          unban:
            after: 1h
            cmd: ['iptables', '-w', '-D', 'reaction', '-s', '<ip>', '-j', 'DROP']
EOF
  systemctl enable reaction
  systemctl restart reaction
  sleep 1
  systemctl is-active --quiet reaction
  echo "✅ Reaction (Rust IPS, ~6 MiB RAM) active."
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
  ufw allow 25/tcp comment 'SMTP'
  ufw allow 465/tcp comment 'SMTPS'
  ufw allow 587/tcp comment 'Submission'
  ufw allow 993/tcp comment 'IMAPS'
  ufw allow 4190/tcp comment 'ManageSieve'
fi

if has_profile wg-easy; then
  ufw allow "${WG_UDP_PORT}/udp" comment 'WireGuard VPN'
fi

# Close Docker's default UFW bypass via DOCKER-USER chain (idempotent block)
DOCKER_USER_RULES=$(cat <<EOF
# BEGIN SERVER-V2 DOCKER-USER
*filter
:ufw-user-forward - [0:0]
:DOCKER-USER - [0:0]
-A DOCKER-USER -j RETURN -s 10.0.0.0/8
-A DOCKER-USER -j RETURN -s 172.16.0.0/12
-A DOCKER-USER -j RETURN -s 192.168.0.0/16
-A DOCKER-USER -j RETURN -m conntrack --ctstate RELATED,ESTABLISHED
-A DOCKER-USER -p tcp --dport 80 -j RETURN
-A DOCKER-USER -p tcp --dport 443 -j RETURN
-A DOCKER-USER -p udp --dport 443 -j RETURN
$(if has_profile mail; then printf '%s\n' \
  '-A DOCKER-USER -p tcp --dport 25 -j RETURN' \
  '-A DOCKER-USER -p tcp --dport 465 -j RETURN' \
  '-A DOCKER-USER -p tcp --dport 587 -j RETURN' \
  '-A DOCKER-USER -p tcp --dport 993 -j RETURN' \
  '-A DOCKER-USER -p tcp --dport 4190 -j RETURN'; fi)
$(if has_profile wg-easy; then printf '%s\n' \
  "-A DOCKER-USER -p udp --dport ${WG_UDP_PORT} -j RETURN"; fi)
-A DOCKER-USER -j DROP
COMMIT
# END SERVER-V2 DOCKER-USER
EOF
)

if [ -f /etc/ufw/after.rules ]; then
  sed -i '/^# BEGIN SERVER-V2 DOCKER-USER$/,/^# END SERVER-V2 DOCKER-USER$/d' /etc/ufw/after.rules
  printf '\n%s\n' "$DOCKER_USER_RULES" >> /etc/ufw/after.rules
fi

ufw --force enable
ufw reload >/dev/null 2>&1 || true
echo "✅ OS security, zram/swap, IPS, and UFW + DOCKER-USER configured."
