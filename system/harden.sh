#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — OS Hardening, BBR, Btrfs/LXC-Safe Swap + zram, Engine-Aware UFW &
#            DOCKER-USER Kernel Verification, Native Fail2Ban & Opt-In CrowdSec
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

# Read active profiles from DATA_DIR/.env and canonical security settings from state.json
DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
ENV_FILE="${SERVER_ENV_FILE:-${DATA_DIR}/.env}"
[ -f "$ENV_FILE" ] || ENV_FILE="${ROOT_DIR}/.env"

SEC_JSON=$(python3 "${ROOT_DIR}/cli/state.py" --security-json "$DATA_DIR" 2>/dev/null || printf '{"ips_engine":"fail2ban","ssh_auth_mode":"key","ssh_tailscale_only":false,"ssh_port":0,"deploy_engine":"none","firewall_mode":"ufw","docker_user_extra_ports_csv":"","keep_existing_web_ports":true,"panel_expose_active":false,"panel_expose_src_ip":"","open_mail_ports":false}')
state_sec_val() {
  python3 -c 'import json,sys; d=json.loads(sys.argv[1]); v=d.get(sys.argv[2], sys.argv[3]); print("1" if v is True else ("0" if v is False else v))' "$SEC_JSON" "$1" "$2"
}

IPS_ENGINE="${IPS_ENGINE:-$(state_sec_val ips_engine fail2ban)}"
SSH_AUTH_MODE="${SSH_AUTH_MODE:-$(state_sec_val ssh_auth_mode key)}"
SSH_TAILSCALE_ONLY="${SSH_TAILSCALE_ONLY:-$(state_sec_val ssh_tailscale_only 0)}"
DEPLOY_ENGINE="${DEPLOY_ENGINE:-$(state_sec_val deploy_engine none)}"
FIREWALL_MODE="${FIREWALL_MODE:-$(state_sec_val firewall_mode ufw)}"
DOCKER_USER_EXTRA_PORTS="${DOCKER_USER_EXTRA_PORTS:-$(state_sec_val docker_user_extra_ports_csv "")}"
KEEP_EXISTING_WEB_PORTS="${KEEP_EXISTING_WEB_PORTS:-$(state_sec_val keep_existing_web_ports 1)}"
PANEL_EXPOSE_ACTIVE="${PANEL_EXPOSE_ACTIVE:-$(state_sec_val panel_expose_active 0)}"
PANEL_EXPOSE_SRC_IP="${PANEL_EXPOSE_SRC_IP:-$(state_sec_val panel_expose_src_ip "")}"
OPEN_MAIL_PORTS="${OPEN_MAIL_PORTS:-$(state_sec_val open_mail_ports 0)}"
SKILLSHARE_UI_PUBLIC="${SKILLSHARE_UI_PUBLIC:-$(state_sec_val skillshare_ui_public 0)}"

# Safely retire an old SSH port after verified Day-2 port change (only if absent from sshd -T & ssh.socket and >=1 port remains)
RETIRED_PORT_CONFIRMED=""
if [[ "${SERVERUP_RETIRED_SSH_PORT:-}" =~ ^[0-9]+$ ]]; then
  CFG_SSH_PORTS=$(awk '$1 == "port" {print $2}' <<< "$SSH_CONFIG")
  SOCK_SSH_PORTS=""
  if [ -d /run/systemd/system ] && systemctl is-active --quiet ssh.socket 2>/dev/null; then
    SOCK_SSH_PORTS=$(systemctl show ssh.socket -p Listen --value 2>/dev/null | grep -oE ':[0-9]+ \(Stream\)' | grep -oE '[0-9]+' || true)
  fi
  if ! grep -Fxq "$SERVERUP_RETIRED_SSH_PORT" <<< "$CFG_SSH_PORTS" && ! grep -Fxq "$SERVERUP_RETIRED_SSH_PORT" <<< "$SOCK_SSH_PORTS"; then
    CAND_PORTS=$(grep -Fxv "$SERVERUP_RETIRED_SSH_PORT" <<< "$SSH_PORTS" || true)
    if [ -n "$CAND_PORTS" ]; then
      SSH_PORTS="$CAND_PORTS"
      RETIRED_PORT_CONFIRMED="$SERVERUP_RETIRED_SSH_PORT"
    fi
  fi
fi

get_env_val() {
  local val=""
  if [ -f "$ENV_FILE" ]; then
    val=$(sed -n "s/^${1}=//p" "$ENV_FILE" | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  fi
  printf '%s' "${val:-$2}"
}

SERVER_TZ=$(get_env_val TZ "UTC")
ACTIVE_PROFILES=$(get_env_val COMPOSE_PROFILES "")

DOCKER_SWARM_ACTIVE=0
if command -v docker >/dev/null 2>&1 && [ "$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null || echo inactive)" = "active" ]; then
  DOCKER_SWARM_ACTIVE=1
fi
TAILSCALE_IFACE_ACTIVE=0
if ip -4 addr show dev tailscale0 2>/dev/null | grep -Eq 'inet 100\.[0-9]+\.[0-9]+\.[0-9]+/'; then
  TAILSCALE_IFACE_ACTIVE=1
fi

has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

is_strict_ipv4() {
  local ip="$1" o1 o2 o3 o4 oct
  [[ "$ip" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  o1="${BASH_REMATCH[1]}"; o2="${BASH_REMATCH[2]}"; o3="${BASH_REMATCH[3]}"; o4="${BASH_REMATCH[4]}"
  for oct in "$o1" "$o2" "$o3" "$o4"; do
    if [[ "${#oct}" -gt 1 && "$oct" == 0* ]]; then
      return 1
    fi
    (( 10#$oct >= 0 && 10#$oct <= 255 )) || return 1
  done
  return 0
}

echo "[1/5] Timezone (${SERVER_TZ}), limits, core dumps & legal banners..."
timedatectl set-timezone "$SERVER_TZ" >/dev/null 2>&1 || true

cat > /etc/security/limits.d/99-serverup.conf <<'EOF'
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
* soft core 0
* hard core 0
EOF

mkdir -p /etc/systemd/coredump.conf.d
cat > /etc/systemd/coredump.conf.d/99-serverup.conf <<'EOF'
[Coredump]
Storage=none
ProcessSizeMax=0
EOF

cat > /etc/issue <<'EOF'
Authorized access only. Unauthorized access is prohibited; all activity may be monitored and logged.
EOF
cp /etc/issue /etc/issue.net
chmod 644 /etc/issue /etc/issue.net

# Restrict system cron definitions & bootloader config to root only
if [ -f /boot/grub/grub.cfg ]; then
  chmod 600 /boot/grub/grub.cfg 2>/dev/null || true
fi
if [ -f /etc/crontab ]; then
  chmod 600 /etc/crontab 2>/dev/null || true
fi
for cron_dir in /etc/cron.d /etc/cron.daily /etc/cron.hourly /etc/cron.weekly /etc/cron.monthly; do
  if [ -d "$cron_dir" ]; then
    chmod 700 "$cron_dir" 2>/dev/null || true
  fi
done

# Stronger SHA-512 password hashing rounds without imposing password length limits (Lynis AUTH-9230)
if [ -f /etc/login.defs ]; then
  python3 - /etc/login.defs <<'PY'
import os, pathlib, re, sys, tempfile

path = pathlib.Path(sys.argv[1])
if not path.is_file() or path.is_symlink():
    raise SystemExit(0)
text = path.read_text(encoding="utf-8", errors="replace")
targets = {
    "SHA_CRYPT_MIN_ROUNDS": "50000",
    "SHA_CRYPT_MAX_ROUNDS": "100000",
}
for key, val in targets.items():
    active = re.compile(rf"^\s*{key}\b.*$", re.MULTILINE)
    commented = re.compile(rf"^#\s*{key}\b.*$", re.MULTILINE)
    if active.search(text):
        text = active.sub(f"{key} {val}", text, count=1)
    elif commented.search(text):
        text = commented.sub(f"{key} {val}", text, count=1)
    else:
        text = text.rstrip("\n") + f"\n{key} {val}\n"
fd, tmp = tempfile.mkstemp(prefix=".login.defs.", dir=str(path.parent))
try:
    os.fchmod(fd, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
except Exception:
    pathlib.Path(tmp).unlink(missing_ok=True)
    raise
PY
fi

echo "[2/5] Kernel hardening (sysctl + BBR) & Btrfs/LXC-safe swap..."
BBR_LINES=""
modprobe tcp_bbr >/dev/null 2>&1 || true
if sysctl -n net.ipv4.tcp_available_congestion_control 2>/dev/null | grep -qw bbr; then
  BBR_LINES=$'net.core.default_qdisc = fq\nnet.ipv4.tcp_congestion_control = bbr'
fi

cat > /etc/modprobe.d/99-serverup-hardening.conf <<'EOF'
install dccp /bin/true
install sctp /bin/true
install rds /bin/true
install tipc /bin/true
install cramfs /bin/true
install freevxfs /bin/true
install jffs2 /bin/true
install hfs /bin/true
install hfsplus /bin/true
install udf /bin/true
EOF

cat > /etc/sysctl.d/99-serverup-hardening.conf <<EOF
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 2048
net.ipv4.tcp_rfc1337 = 1
net.ipv4.conf.all.rp_filter = 2
net.ipv4.conf.default.rp_filter = 2
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv4.conf.all.secure_redirects = 0
net.ipv4.conf.default.secure_redirects = 0
net.ipv6.conf.all.accept_redirects = 0
net.ipv6.conf.default.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.send_redirects = 0
net.ipv4.conf.all.accept_source_route = 0
net.ipv4.conf.default.accept_source_route = 0
net.ipv6.conf.all.accept_source_route = 0
net.ipv6.conf.default.accept_source_route = 0
net.ipv4.conf.all.bootp_relay = 0
net.ipv4.conf.all.log_martians = 1
net.ipv4.conf.default.log_martians = 1
net.ipv4.icmp_echo_ignore_broadcasts = 1
net.ipv4.icmp_ignore_bogus_error_responses = 1
net.core.bpf_jit_harden = 2
kernel.randomize_va_space = 2
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
kernel.yama.ptrace_scope = 1
kernel.kexec_load_disabled = 1
kernel.sysrq = 0
kernel.core_uses_pid = 1
kernel.unprivileged_bpf_disabled = 1
fs.suid_dumpable = 0
fs.protected_hardlinks = 1
fs.protected_symlinks = 1
fs.protected_fifos = 2
fs.protected_regular = 2
dev.tty.ldisc_autoload = 0
vm.swappiness = 15
vm.vfs_cache_pressure = 50
${BBR_LINES}
EOF
sysctl --system >/dev/null 2>&1 || true

CONTAINER_VIRT=""
if command -v systemd-detect-virt >/dev/null 2>&1; then
  CONTAINER_VIRT=$(systemd-detect-virt -c 2>/dev/null || true)
  [ "$CONTAINER_VIRT" = "none" ] && CONTAINER_VIRT=""
fi

# 2GB disk swap fallback (skips on container virt LXC/OpenVZ, supports Btrfs NOCOW, cleans up on swapon failure)
SWAP_SIZE_KB=$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo)
if [ -z "$CONTAINER_VIRT" ] && [ "${SWAP_SIZE_KB:-0}" -lt 1500000 ]; then
  if [ ! -e /swapfile ]; then
    AVAIL_MB=$(df -Pm / 2>/dev/null | awk 'NR==2 {print $4; exit}')
    if [[ "${AVAIL_MB:-0}" =~ ^[0-9]+$ ]] && (( AVAIL_MB >= 2560 )); then
      echo "Creating 2GB /swapfile..."
      ROOT_FS=$(stat -f -c '%T' / 2>/dev/null || echo ext4)
      if [ "$ROOT_FS" = "btrfs" ]; then
        truncate -s 0 /swapfile
        chattr +C /swapfile 2>/dev/null || true
        dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      elif ! fallocate -l 2G /swapfile 2>/dev/null; then
        dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      fi
      chmod 600 /swapfile
      if mkswap /swapfile >/dev/null 2>&1 && swapon -p 10 /swapfile 2>/dev/null; then
        grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
      else
        rm -f /swapfile
        echo "Skipping /swapfile: kernel rejected swapon (cleaned up /swapfile safely)." >&2
      fi
    else
      echo "Skipping /swapfile creation: insufficient free disk space (${AVAIL_MB:-0} MB free; need >= 2560 MB)." >&2
    fi
  fi
fi

echo "[3/5] Installing security packages, updates, zram & unattended-upgrades..."
export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a
apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
BASE_PKGS=(sudo ufw nano curl wget git ca-certificates gnupg lsb-release python3 unattended-upgrades libpam-tmpdir debsums apt-show-versions)
apt-get -o DPkg::Lock::Timeout=120 install -y "${BASE_PKGS[@]}" >/dev/null
if [ "${SERVERUP_SKIP_UPGRADE:-0}" != "1" ]; then
  apt-get -o DPkg::Lock::Timeout=120 \
    -o Dpkg::Options::="--force-confdef" \
    -o Dpkg::Options::="--force-confold" \
    upgrade -y >/dev/null 2>&1 || true
fi

if [ -z "$CONTAINER_VIRT" ]; then
  if apt-get -o DPkg::Lock::Timeout=120 install -y auditd >/dev/null 2>&1; then
    if [ -f /etc/audit/auditd.conf ]; then
      sed -i -E 's/^[#[:space:]]*max_log_file[[:space:]]*=.*/max_log_file = 8/' /etc/audit/auditd.conf 2>/dev/null || true
      sed -i -E 's/^[#[:space:]]*num_logs[[:space:]]*=.*/num_logs = 4/' /etc/audit/auditd.conf 2>/dev/null || true
    fi
    systemctl enable --now auditd >/dev/null 2>&1 || true
  fi
fi

if [ -z "$CONTAINER_VIRT" ] && [ ! -f /etc/default/zramswap ]; then
  if apt-get -o DPkg::Lock::Timeout=120 install -y zram-tools >/dev/null 2>&1; then
    cat > /etc/default/zramswap <<'EOF'
ALGO=zstd
PERCENT=35
PRIORITY=100
EOF
    systemctl enable zramswap >/dev/null 2>&1 || true
    systemctl restart zramswap >/dev/null 2>&1 || true
  fi
fi

if [ ! -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
fi
systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true

echo "[4/5] Configuring firewall (mode=${FIREWALL_MODE}, engine=${DEPLOY_ENGINE})..."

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

build_docker_user_rules() {
  local fam="${1:-v4}"
  local eng="${DEPLOY_ENGINE:-none}"
  local swarm_on="${DOCKER_SWARM_ACTIVE:-0}"
  local ts_on="${TAILSCALE_IFACE_ACTIVE:-0}"
  local extra_csv="${DOCKER_USER_EXTRA_PORTS:-}"
  local expose_on="${PANEL_EXPOSE_ACTIVE:-0}"
  local expose_src="${PANEL_EXPOSE_SRC_IP:-}"
  local mail_on="${OPEN_MAIL_PORTS:-0}"
  local web_active=0
  if has_profile caddy || [ "$eng" = "openship" ] || [ "$eng" = "caddy" ] || [ "$eng" = "dokploy" ] || [ "$eng" = "coolify" ]; then
    web_active=1
  fi

  local src_clause="" expose_emit=1
  if [ -n "$expose_src" ] && is_strict_ipv4 "$expose_src"; then
    if [ "$fam" = "v4" ]; then
      src_clause=" -s ${expose_src}"
    else
      # IPv4-scoped bootstrap window must not emit IPv4 literals into after6.rules
      expose_emit=0
    fi
  elif [ -n "$expose_src" ]; then
    expose_emit=0
  fi

  cat <<EOF
# BEGIN SERVERUP DOCKER-USER
*filter
:DOCKER-USER - [0:0]
-F DOCKER-USER
-A DOCKER-USER -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A DOCKER-USER -i docker0 -m conntrack ! --ctstate DNAT -j RETURN
-A DOCKER-USER -i br-+ -m conntrack ! --ctstate DNAT -j RETURN
$(if [ "$eng" = "dokploy" ] || [ "$swarm_on" = "1" ]; then printf '%s\n' \
  "-A DOCKER-USER -i docker_gwbridge -m conntrack ! --ctstate DNAT -j RETURN"; fi)
$(if [ "$ts_on" = "1" ]; then printf '%s\n' \
  "-A DOCKER-USER -i tailscale0 -j RETURN"; fi)
$(if [ "$web_active" -eq 1 ]; then printf '%s\n' \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 80 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN" \
  "-A DOCKER-USER -p udp -m conntrack --ctstate DNAT --ctorigdstport 443 -j RETURN"; fi)
$(if [ "$expose_on" = "1" ] && [ "$expose_emit" = "1" ] && [ "$eng" = "dokploy" ]; then printf '%s\n' \
  "-A DOCKER-USER${src_clause} -p tcp -m conntrack --ctstate DNAT --ctorigdstport 3000 -j RETURN"; fi)
$(if [ "$expose_on" = "1" ] && [ "$expose_emit" = "1" ] && [ "$eng" = "coolify" ]; then printf '%s\n' \
  "-A DOCKER-USER${src_clause} -p tcp -m conntrack --ctstate DNAT --ctorigdstport 8000 -j RETURN" \
  "-A DOCKER-USER${src_clause} -p tcp -m conntrack --ctstate DNAT --ctorigdstport 6001 -j RETURN" \
  "-A DOCKER-USER${src_clause} -p tcp -m conntrack --ctstate DNAT --ctorigdstport 6002 -j RETURN"; fi)
$(if [ -n "$extra_csv" ]; then
  IFS=',' read -ra _extra_list <<< "$extra_csv"
  for item in "${_extra_list[@]}"; do
    item="${item// /}"
    [ -n "$item" ] || continue
    bind_ip=""
    rest="$item"
    if [[ "$item" == *:* ]]; then
      bind_ip="${item%%:*}"
      rest="${item#*:}"
      is_strict_ipv4 "$bind_ip" || continue
      [[ "$bind_ip" != 127.* && "$bind_ip" != "0.0.0.0" ]] || continue
      [ "$fam" = "v4" ] || continue
    fi
    [[ "$rest" =~ ^([0-9]{1,5})/(tcp|udp)$ ]] || continue
    ep="${BASH_REMATCH[1]}"
    eproto="${BASH_REMATCH[2]}"
    [[ "$ep" != 0* ]] || continue
    ep=$((10#$ep))
    (( ep >= 1 && ep <= 65535 )) || continue
    case "${ep}:${eproto}" in
      8080:tcp|2377:*|7946:*|4789:*|3773:*|4096:*|6767:*|6768:*|8765:*|18789:*|19420:*) continue ;;
    esac
    if [ -n "$bind_ip" ]; then
      printf '%s\n' "-A DOCKER-USER -p ${eproto} -m conntrack --ctstate DNAT --ctorigdst ${bind_ip} --ctorigdstport ${ep} -j RETURN"
    else
      printf '%s\n' "-A DOCKER-USER -p ${eproto} -m conntrack --ctstate DNAT --ctorigdstport ${ep} -j RETURN"
    fi
  done
fi)
$(if [ "$mail_on" = "1" ]; then printf '%s\n' \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 25 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 465 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 587 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 993 -j RETURN" \
  "-A DOCKER-USER -p tcp -m conntrack --ctstate DNAT --ctorigdstport 4190 -j RETURN"; fi)
-A DOCKER-USER -j DROP
COMMIT
# END SERVERUP DOCKER-USER
EOF
}

DOCKER_USER_RULES=$(build_docker_user_rules v4)
DOCKER_USER_RULES_V6=$(build_docker_user_rules v6)

if [ "$FIREWALL_MODE" = "external" ]; then
  echo "External firewall mode active: skipping UFW takeover and DOCKER-USER flush."
  if [ "${PANEL_EXPOSE_ACTIVE:-0}" != "1" ] && { [ -f /etc/systemd/system/serverup-panel-close.timer ] || [ -f /etc/systemd/system/serverup-panel-close.service ]; }; then
    systemctl disable --now serverup-panel-close.timer >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/serverup-panel-close.timer /etc/systemd/system/serverup-panel-close.service
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
else
  # Stop & disable competing boot-time firewall persistence units cleanly
  seen_units=$'\n'
  for unit in netfilter-persistent.service iptables-persistent.service nftables.service firewalld.service; do
    canon=$(canonical_unit "$unit")
    [[ "$seen_units" == *$'\n'"$canon"$'\n'* ]] && continue
    seen_units+="${canon}"$'\n'
    if systemctl is-enabled --quiet "$canon" 2>/dev/null || systemctl is-active --quiet "$canon" 2>/dev/null; then
      echo "Disabling competing firewall unit: ${canon}"
      systemctl disable --now "$canon" >/dev/null 2>&1 || true
    fi
  done

  OPENSHIP_BRIDGE=""
  if [ "${DEPLOY_ENGINE:-none}" = "openship" ] && command -v docker >/dev/null 2>&1; then
    OPENSHIP_BRIDGE=$(docker network inspect openship_default --format 'br-{{slice .Id 0 12}}' 2>/dev/null || true)
    [[ "$OPENSHIP_BRIDGE" =~ ^br-[0-9a-f]{12}$ ]] || OPENSHIP_BRIDGE=""
  fi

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
      REM_NUMS=$(ufw status numbered 2>/dev/null | awk -v pat="^\\[[[:space:]]*[0-9]+\\][[:space:]]+(${PORT_ALT}|22|OpenSSH)(/tcp)?([[:space:]]|$)" -v osb="$OPENSHIP_BRIDGE" '
        $0 ~ pat && $0 ~ /(ALLOW|LIMIT)/ && $0 !~ /tailscale0/ && $0 !~ /br-coolify/ && (osb == "" || index($0, osb) == 0) {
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
      ufw allow "${SSH_PORT}/tcp" comment 'serverup:SSH' >/dev/null
    done
  fi

  # Coolify / Openship container-to-host SSH over bridge (for Tailscale-only SSH hosts)
  if [ "$TAILSCALE_SSH_VERIFIED" -eq 1 ] && [ "${DEPLOY_ENGINE:-none}" = "coolify" ] && ip link show br-coolify >/dev/null 2>&1; then
    for SSH_PORT in $SSH_PORTS; do
      ufw allow in on br-coolify to any port "${SSH_PORT}" proto tcp comment 'serverup:coolify-ssh' >/dev/null
    done
  fi
  if [ "$TAILSCALE_SSH_VERIFIED" -eq 1 ] && [ "${DEPLOY_ENGINE:-none}" = "openship" ] && [ -n "$OPENSHIP_BRIDGE" ] && ip link show "$OPENSHIP_BRIDGE" >/dev/null 2>&1; then
    for SSH_PORT in $SSH_PORTS; do
      ufw allow in on "$OPENSHIP_BRIDGE" to any port "${SSH_PORT}" proto tcp comment 'serverup:openship-ssh' >/dev/null
    done
  fi

  # Delete retired SSH port rule after verified Day-2 port switch
  if [ -n "${RETIRED_PORT_CONFIRMED:-}" ]; then
    ufw delete allow "${RETIRED_PORT_CONFIRMED}/tcp" >/dev/null 2>&1 || true
    ufw delete allow in on tailscale0 to any port "${RETIRED_PORT_CONFIRMED}" proto tcp >/dev/null 2>&1 || true
  fi

  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null

  WEB_ENGINE_ACTIVE=0
  if has_profile caddy || [ "$DEPLOY_ENGINE" = "openship" ] || [ "$DEPLOY_ENGINE" = "caddy" ] || [ "$DEPLOY_ENGINE" = "dokploy" ] || [ "$DEPLOY_ENGINE" = "coolify" ] || [ "$SKILLSHARE_UI_PUBLIC" = "1" ]; then
    WEB_ENGINE_ACTIVE=1
  fi

  if [ "$WEB_ENGINE_ACTIVE" -eq 1 ]; then
    ufw allow 80/tcp comment 'serverup:HTTP' >/dev/null
    ufw allow 443/tcp comment 'serverup:HTTPS' >/dev/null
    ufw allow 443/udp comment 'serverup:HTTP3' >/dev/null
  elif [ "$KEEP_EXISTING_WEB_PORTS" != "1" ]; then
    ufw delete allow 80/tcp >/dev/null 2>&1 || true
    ufw delete allow 443/tcp >/dev/null 2>&1 || true
    ufw delete allow 443/udp >/dev/null 2>&1 || true
  fi

  # Bounded 20-minute PaaS panel bootstrap port window (sweep only serverup-tagged temp rules)
  TEMP_PANEL_NUMS=$(ufw status numbered 2>/dev/null | awk '
    /serverup:(dokploy|coolify)-temp/ {
      sub(/^\[[[:space:]]*/, ""); sub(/\].*$/, ""); print
    }' | sort -rn || true)
  for num in $TEMP_PANEL_NUMS; do
    [[ "$num" =~ ^[0-9]+$ ]] && ufw --force delete "$num" >/dev/null 2>&1 || true
  done
  if [ "${PANEL_EXPOSE_ACTIVE:-0}" = "1" ]; then
    if [ "${DEPLOY_ENGINE:-none}" = "dokploy" ]; then
      if [ -n "${PANEL_EXPOSE_SRC_IP:-}" ] && is_strict_ipv4 "$PANEL_EXPOSE_SRC_IP"; then
        ufw allow from "$PANEL_EXPOSE_SRC_IP" to any port 3000 proto tcp comment 'serverup:dokploy-temp' >/dev/null
      else
        ufw allow 3000/tcp comment 'serverup:dokploy-temp' >/dev/null
      fi
    elif [ "${DEPLOY_ENGINE:-none}" = "coolify" ]; then
      for cp in 8000 6001 6002; do
        if [ -n "${PANEL_EXPOSE_SRC_IP:-}" ] && is_strict_ipv4 "$PANEL_EXPOSE_SRC_IP"; then
          ufw allow from "$PANEL_EXPOSE_SRC_IP" to any port "$cp" proto tcp comment 'serverup:coolify-temp' >/dev/null
        else
          ufw allow "${cp}/tcp" comment 'serverup:coolify-temp' >/dev/null
        fi
      done
    fi
  elif [ -f /etc/systemd/system/serverup-panel-close.timer ] || [ -f /etc/systemd/system/serverup-panel-close.service ]; then
    systemctl disable --now serverup-panel-close.timer >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/serverup-panel-close.timer /etc/systemd/system/serverup-panel-close.service
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi

  # Optional mail ports for Openship built-in mail (sweep only serverup-tagged rules)
  MAIL_RULE_NUMS=$(ufw status numbered 2>/dev/null | awk '
    /serverup:(mail|SMTP|SMTPS|Submission|IMAPS|ManageSieve)([[:space:]]|$)/ {
      sub(/^\[[[:space:]]*/, ""); sub(/\].*$/, ""); print
    }' | sort -rn || true)
  for num in $MAIL_RULE_NUMS; do
    [[ "$num" =~ ^[0-9]+$ ]] && ufw --force delete "$num" >/dev/null 2>&1 || true
  done
  if [ "${OPEN_MAIL_PORTS:-0}" = "1" ]; then
    for mp in 25 465 587 993 4190; do
      ufw allow "${mp}/tcp" comment 'serverup:mail' >/dev/null
    done
  fi

  if [ -f /etc/ufw/after.rules ]; then
    sed -i '/^# BEGIN SERVER-V2 DOCKER-USER$/,/^# END SERVER-V2 DOCKER-USER$/d' /etc/ufw/after.rules
    sed -i '/^# BEGIN SERVERUP DOCKER-USER$/,/^# END SERVERUP DOCKER-USER$/d' /etc/ufw/after.rules
    printf '\n%s\n' "$DOCKER_USER_RULES" >> /etc/ufw/after.rules
  fi
  if [ -f /etc/ufw/after6.rules ]; then
    sed -i '/^# BEGIN SERVER-V2 DOCKER-USER$/,/^# END SERVER-V2 DOCKER-USER$/d' /etc/ufw/after6.rules
    sed -i '/^# BEGIN SERVERUP DOCKER-USER$/,/^# END SERVERUP DOCKER-USER$/d' /etc/ufw/after6.rules
    printf '\n%s\n' "$DOCKER_USER_RULES_V6" >> /etc/ufw/after6.rules
  fi

  systemctl enable ufw >/dev/null 2>&1 || true
  ufw --force enable >/dev/null
  ufw reload >/dev/null

  # Verify real kernel firewall state (do not trust `ufw status` alone)
  if command -v iptables >/dev/null 2>&1; then
    ALLOWED_SSH_IFACES="tailscale0|br-coolify"
    if [ -n "$OPENSHIP_BRIDGE" ]; then
      ALLOWED_SSH_IFACES="${ALLOWED_SSH_IFACES}|${OPENSHIP_BRIDGE}"
    fi
    for SSH_PORT in $SSH_PORTS; do
      if [ "$TAILSCALE_SSH_VERIFIED" -eq 1 ]; then
        iptables -S ufw-user-input 2>/dev/null | grep -Eq -- "-i tailscale0 .*-p tcp .*--dport ${SSH_PORT} .*-j ACCEPT" || {
          echo "Kernel iptables verification failed: Tailscale SSH port ${SSH_PORT}/tcp missing in ufw-user-input." >&2
          exit 1
        }
        if iptables -S ufw-user-input 2>/dev/null | grep -Ev -- "-i (${ALLOWED_SSH_IFACES}) " | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j (ACCEPT|ufw-user-limit)"; then
          echo "Kernel iptables verification failed: public SSH rule for port ${SSH_PORT}/tcp survived in ufw-user-input." >&2
          exit 1
        fi
        if command -v ip6tables >/dev/null 2>&1 && ip6tables -S ufw6-user-input 2>/dev/null | grep -Ev -- "-i (${ALLOWED_SSH_IFACES}) " | grep -Eq -- "-p tcp .*--dport ${SSH_PORT} .*-j (ACCEPT|ufw6-user-limit)"; then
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
fi

echo "[5/5] Configuring intrusion prevention (${IPS_ENGINE})..."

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
  apt-get -o DPkg::Lock::Timeout=120 install -y fail2ban python3-systemd >/dev/null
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
    apt-get -o DPkg::Lock::Timeout=120 install -y crowdsec crowdsec-firewall-bouncer-iptables >/dev/null || return 1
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

echo "OK OS hardened (BBR, swap, firewall=${FIREWALL_MODE}, IPS active)"
