#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — OS Hardening, BBR, zram + Disk-Checked Swap, UFW + DOCKER-USER
#            Kernel Verification, Native Fail2Ban Default & Opt-In CrowdSec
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

# Read active profiles and ports from DATA_DIR/.env and canonical security settings from state.json
DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
ENV_FILE="${SERVER_ENV_FILE:-${DATA_DIR}/.env}"
[ -f "$ENV_FILE" ] || ENV_FILE="${ROOT_DIR}/.env"

SEC_JSON=$(python3 "${ROOT_DIR}/cli/state.py" --security-json "$DATA_DIR" 2>/dev/null || printf '{"ips_engine":"fail2ban","ssh_auth_mode":"key","ssh_tailscale_only":false,"ssh_port":0}')
state_sec_val() {
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); v=d.get(sys.argv[2], sys.argv[3]); print("1" if v is True else ("0" if v is False else v))' "$SEC_JSON" "$1" "$2"
}

IPS_ENGINE="${IPS_ENGINE:-$(state_sec_val ips_engine fail2ban)}"
SSH_AUTH_MODE="${SSH_AUTH_MODE:-$(state_sec_val ssh_auth_mode key)}"
SSH_TAILSCALE_ONLY="${SSH_TAILSCALE_ONLY:-$(state_sec_val ssh_tailscale_only 0)}"
STATE_SSH_PORT=$(state_sec_val ssh_port 0)
if [[ "$STATE_SSH_PORT" =~ ^[0-9]+$ ]] && (( STATE_SSH_PORT >= 1 && STATE_SSH_PORT <= 65535 )); then
  SSH_PORTS=$(printf '%s\n%s\n' "$SSH_PORTS" "$STATE_SSH_PORT" | awk '/^[0-9]+$/ && !seen[$1]++ {print $1}')
fi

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
wait_for_apt() {
  if command -v fuser >/dev/null 2>&1; then
    while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
      sleep 3
    done
  fi
}

wait_for_apt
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

echo "[4/5] Configuring UFW + DOCKER-USER & verifying kernel chains..."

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

TAILSCALE_SSH_VERIFIED=0
if [ "$SSH_TAILSCALE_ONLY" = "1" ]; then
  if ip -4 addr show dev tailscale0 2>/dev/null | grep -Eq 'inet 100\.[0-9]+\.[0-9]+\.[0-9]+/'; then
    TAILSCALE_SSH_VERIFIED=1
    for SSH_PORT in $SSH_PORTS; do
      ufw allow in on tailscale0 to any port "${SSH_PORT}" proto tcp comment 'SSH via Tailscale' >/dev/null
      ufw delete allow "${SSH_PORT}/tcp" >/dev/null 2>&1 || true
      ufw delete allow "${SSH_PORT}" >/dev/null 2>&1 || true
      ufw delete limit "${SSH_PORT}/tcp" >/dev/null 2>&1 || true
      ufw delete limit "${SSH_PORT}" >/dev/null 2>&1 || true
    done
    ufw delete allow 22/tcp >/dev/null 2>&1 || true
    ufw delete allow 22 >/dev/null 2>&1 || true
    ufw delete limit 22/tcp >/dev/null 2>&1 || true
    ufw delete limit 22 >/dev/null 2>&1 || true
    ufw delete allow OpenSSH >/dev/null 2>&1 || true
    ufw delete limit OpenSSH >/dev/null 2>&1 || true
    # Sweep any remaining public numbered rules for SSH ports or OpenSSH (highest index first)
    PORT_ALT=$(printf '%s' "$SSH_PORTS" | tr '\n' '|' | sed 's/|$//')
    REM_NUMS=$(ufw status numbered 2>/dev/null | awk -v pat="^\\[[[:space:]]*[0-9]+\\][[:space:]]+(${PORT_ALT}|22|OpenSSH)(/tcp)?([[:space:]]|$)" '
      $0 ~ pat && $0 ~ /(ALLOW|LIMIT)/ && $0 !~ /tailscale0/ {
        sub(/^\[[[:space:]]*/, ""); sub(/\].*$/, ""); print
      }' | sort -rn || true)
    for num in $REM_NUMS; do
      [[ "$num" =~ ^[0-9]+$ ]] && ufw --force delete "$num" >/dev/null 2>&1 || true
    done
  else
    echo "Warning: SSH_TAILSCALE_ONLY=1 requested, but tailscale0 has no active 100.x IPv4; keeping public SSH open." >&2
  fi
fi

if [ "$TAILSCALE_SSH_VERIFIED" -eq 0 ]; then
  for SSH_PORT in $SSH_PORTS; do
    ufw allow "${SSH_PORT}/tcp" comment 'SSH' >/dev/null
  done
fi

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
    if [ "$TAILSCALE_SSH_VERIFIED" -eq 1 ]; then
      iptables -S ufw-user-input 2>/dev/null | grep -Eq -- "-i tailscale0 .*-p tcp .*--dport ${SSH_PORT} .*-j ACCEPT" || {
        echo "Kernel iptables verification failed: Tailscale SSH port ${SSH_PORT}/tcp missing in ufw-user-input." >&2
        exit 1
      }
      if iptables -S ufw-user-input 2>/dev/null | grep -v -- "-i tailscale0 " | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j (ACCEPT|ufw-user-limit)"; then
        echo "Kernel iptables verification failed: public SSH rule for port ${SSH_PORT}/tcp survived in ufw-user-input." >&2
        exit 1
      fi
      if command -v ip6tables >/dev/null 2>&1 && ip6tables -S ufw6-user-input 2>/dev/null | grep -v -- "-i tailscale0 " | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j (ACCEPT|ufw6-user-limit)"; then
        echo "Kernel ip6tables verification failed: public IPv6 SSH rule for port ${SSH_PORT}/tcp survived in ufw6-user-input." >&2
        exit 1
      fi
    else
      iptables -S ufw-user-input 2>/dev/null | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j ACCEPT" || {
        echo "Kernel iptables verification failed: SSH port ${SSH_PORT}/tcp missing in ufw-user-input." >&2
        exit 1
      }
    fi
  done
  iptables -S DOCKER-USER 2>/dev/null | grep -Fqx -- "-A DOCKER-USER -j DROP" || {
    echo "Kernel iptables verification failed: DOCKER-USER default DROP rule missing." >&2
    exit 1
  }
fi

echo "[5/5] Configuring intrusion prevention (${IPS_ENGINE}) after UFW reload..."

disable_ips_units() {
  local unit
  for unit in "$@"; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
  done
}

configure_crowdsec_bouncer_yaml() {
  local yaml_path="$1" disable_v6="${2:-0}"
  python3 - "$yaml_path" "$disable_v6" <<'PY'
import os, pathlib, sys, tempfile

path = pathlib.Path(sys.argv[1])
disable_v6 = sys.argv[2] == "1"
if not path.is_file() or path.is_symlink():
    raise SystemExit(f"Missing or unsafe bouncer config: {path}")

lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
out = []
in_chains = False
saw_chains = False
has_docker_user = False
saw_disable_v6 = False

for line in lines:
    stripped = line.strip()
    if stripped.startswith("disable_ipv6:"):
        saw_disable_v6 = True
        out.append(f"disable_ipv6: {'true' if disable_v6 else 'false'}")
        continue
    if stripped.startswith("iptables_chains:"):
        saw_chains = True
        in_chains = True
        out.append(line)
        continue
    if in_chains:
        if stripped.startswith("- "):
            if "DOCKER-USER" in stripped:
                has_docker_user = True
            out.append(line)
            continue
        if stripped and not stripped.startswith("#"):
            if not has_docker_user:
                out.append("  - DOCKER-USER")
                has_docker_user = True
            in_chains = False
    out.append(line)

if in_chains and not has_docker_user:
    out.append("  - DOCKER-USER")
elif not saw_chains:
    out.extend(["iptables_chains:", "  - INPUT", "  - DOCKER-USER"])

if not saw_disable_v6 and disable_v6:
    out.append("disable_ipv6: true")

fd, tmp_name = tempfile.mkstemp(prefix=".cs-bouncer.", dir=str(path.parent))
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp_name, path)
except Exception:
    pathlib.Path(tmp_name).unlink(missing_ok=True)
    raise
PY
}

setup_fail2ban() {
  disable_ips_units reaction crowdsec-firewall-bouncer crowdsec
  wait_for_apt
  apt-get install -y fail2ban python3-systemd >/dev/null
  mkdir -p /etc/fail2ban/jail.d
  local maxretry=5
  [ "$SSH_AUTH_MODE" = "password" ] && maxretry=3
  cat > /etc/fail2ban/jail.d/99-serverup.local <<EOF
[sshd]
enabled = true
bantime = 3600
findtime = 600
maxretry = ${maxretry}
port = $(tr '\n' ',' <<< "$SSH_PORTS" | sed 's/,$//')
backend = systemd
EOF
  fail2ban-client -t >/dev/null
  systemctl enable --now fail2ban >/dev/null
  systemctl restart fail2ban
  local attempt
  for ((attempt = 0; attempt < 15; attempt++)); do
    fail2ban-client status sshd >/dev/null 2>&1 && break
    sleep 1
  done
  fail2ban-client status sshd >/dev/null
}

setup_crowdsec() {
  if ! command -v cscli >/dev/null 2>&1 || ! [ -f /etc/crowdsec/bouncers/crowdsec-firewall-bouncer.yaml ]; then
    local cs_tmp
    cs_tmp=$(mktemp)
    if ! curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 https://install.crowdsec.net -o "$cs_tmp"; then
      rm -f "$cs_tmp"
      return 1
    fi
    if ! bash "$cs_tmp" >/dev/null 2>&1; then
      rm -f "$cs_tmp"
      return 1
    fi
    rm -f "$cs_tmp"
    wait_for_apt
    apt-get install -y crowdsec crowdsec-firewall-bouncer-iptables >/dev/null || return 1
  fi

  local bouncer_cfg="/etc/crowdsec/bouncers/crowdsec-firewall-bouncer.yaml"
  [ -f "$bouncer_cfg" ] || return 1

  local disable_v6=0
  if ! command -v ip6tables >/dev/null 2>&1 || ! ip6tables -L DOCKER-USER >/dev/null 2>&1; then
    disable_v6=1
  fi
  configure_crowdsec_bouncer_yaml "$bouncer_cfg" "$disable_v6" || return 1

  disable_ips_units reaction fail2ban
  systemctl enable --now crowdsec >/dev/null 2>&1 || return 1
  systemctl enable crowdsec-firewall-bouncer >/dev/null 2>&1 || return 1
  # Always restart bouncer AFTER ufw reload so UFW never wipes CrowdSec iptables chains
  systemctl restart crowdsec-firewall-bouncer >/dev/null 2>&1 || return 1
  sleep 1
  systemctl is-active --quiet crowdsec && systemctl is-active --quiet crowdsec-firewall-bouncer
}

if [ "$IPS_ENGINE" = "crowdsec" ]; then
  if ! setup_crowdsec; then
    echo "CrowdSec setup or bouncer check failed; falling back to native Fail2Ban..." >&2
    setup_fail2ban
  fi
else
  setup_fail2ban
fi

echo "OK OS hardened (BBR, zram/swap, UFW + DOCKER-USER verified in kernel, IPS active)"
