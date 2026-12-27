#!/usr/bin/env bash
set -euo pipefail

# Provision access first. Harden only from the verified administrator's session.
if [ "$EUID" -ne 0 ]; then
  echo 'Run with sudo/root.' >&2
  exit 1
fi
for pkg_bin in sudo:sudo visudo:sudo python3:python3 sshd:openssh-server ssh-keygen:openssh-client; do
  bin_name="${pkg_bin%%:*}"
  pkg_name="${pkg_bin##*:}"
  if ! command -v "$bin_name" >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null
    DEBIAN_FRONTEND=noninteractive apt-get install -y "$pkg_name" >/dev/null
  fi
done
for dependency in sshd ssh-keygen sudo visudo python3; do
  command -v "$dependency" >/dev/null || { echo "Missing prerequisite: $dependency" >&2; exit 1; }
done

MODE=provision
if [ "${1:-}" = --harden ]; then MODE=harden; shift; fi
USERNAME=${1:-}
if [ -z "$USERNAME" ]; then
  read -r -p 'Administrator username [admin]: ' USERNAME
  USERNAME=${USERNAME:-admin}
fi
[[ "$USERNAME" != root && "$USERNAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || { echo 'Invalid administrator username.' >&2; exit 1; }

workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT
if [ "$MODE" = provision ]; then
  SSH_PUB_KEY=${2:-}
  if [ -z "$SSH_PUB_KEY" ]; then read -r -p 'Public SSH key: ' SSH_PUB_KEY; fi
  [[ "$SSH_PUB_KEY" != *$'\n'* && "$SSH_PUB_KEY" != *$'\r'* ]] || { echo 'Provide exactly one SSH key.' >&2; exit 1; }
  [[ "$SSH_PUB_KEY" =~ ^(ssh-|ecdsa-|sk-)[^[:space:]]+[[:space:]] ]] || { echo 'Provide a plain public key without authorized_keys options.' >&2; exit 1; }
  printf '%s\n' "$SSH_PUB_KEY" > "$workdir/key.pub"
  ssh-keygen -l -f "$workdir/key.pub" >/dev/null || { echo 'Invalid SSH public key; nothing changed.' >&2; exit 1; }
  printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$USERNAME" > "$workdir/sudoers"
  visudo -cf "$workdir/sudoers" >/dev/null
  if ! id "$USERNAME" >/dev/null 2>&1; then adduser --disabled-password --gecos '' "$USERNAME"; fi
  USER_HOME=$(getent passwd "$USERNAME" | cut -d: -f6)
  USER_GROUP=$(id -gn "$USERNAME")
  [[ "$USER_HOME" = /* && "$USER_HOME" != / && ! -L "$USER_HOME/.ssh" && ! -L "$USER_HOME/.ssh/authorized_keys" ]] || { echo 'Unsafe administrator home or SSH path.' >&2; exit 1; }
  usermod -aG sudo "$USERNAME"
  install -m 440 "$workdir/sudoers" "/etc/sudoers.d/90-${USERNAME}"
  install -d -m 700 -o "$USERNAME" -g "$USER_GROUP" "$USER_HOME/.ssh"
  touch "$USER_HOME/.ssh/authorized_keys"
  grep -Fqx -- "$SSH_PUB_KEY" "$USER_HOME/.ssh/authorized_keys" || printf '%s\n' "$SSH_PUB_KEY" >> "$USER_HOME/.ssh/authorized_keys"
  chmod 600 "$USER_HOME/.ssh/authorized_keys"
  chown "$USERNAME:$USER_GROUP" "$USER_HOME/.ssh/authorized_keys"
  printf 'Keep this session open. Log in as %s with the new key in a second terminal.\n' "$USERNAME"
  printf 'From that verified session run: sudo %q --harden %q\n' "$0" "$USERNAME"
  exit 0
fi

# SUDO_USER ties the destructive stage to the administrator who tested access.
[[ "${SUDO_USER:-}" = "$USERNAME" ]] || { echo "Run --harden via sudo from the verified $USERNAME login, keeping the original session open." >&2; exit 1; }
SSHD_CONFIG=/etc/ssh/sshd_config
install -d -m 0755 /run/sshd
sshd -t
# Do not flatten connection-specific policy. Includes are resolved like sshd,
# including nested files and paths outside sshd_config.d.
python3 - "$SSHD_CONFIG" <<'PY'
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

cat > "$workdir/sshd_config" <<'CONFIG'
# BEGIN server-template hardening
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
PubkeyAuthentication yes
X11Forwarding no
MaxAuthTries 4
# END server-template hardening
CONFIG
sed '/^# BEGIN server-template hardening$/,/^# END server-template hardening$/d' "$SSHD_CONFIG" >> "$workdir/sshd_config"
sshd -t -f "$workdir/sshd_config"
effective=$(sshd -T -f "$workdir/sshd_config")
for expected in 'permitrootlogin no' 'passwordauthentication no' 'kbdinteractiveauthentication no' 'authenticationmethods publickey' 'pubkeyauthentication yes' 'x11forwarding no' 'maxauthtries 4'; do
  grep -Fxq "$expected" <<< "$effective" || { echo "Effective SSH setting failed: $expected" >&2; exit 1; }
done
SSH_SOCKET_ONLY=0
if systemctl is-active --quiet ssh; then SSH_SERVICE=ssh
elif systemctl is-active --quiet sshd; then SSH_SERVICE=sshd
elif systemctl is-active --quiet ssh.socket; then SSH_SERVICE=ssh; SSH_SOCKET_ONLY=1
else echo 'No active SSH service; nothing changed.' >&2; exit 1
fi
cp -p "$SSHD_CONFIG" "$workdir/original"
cp -p "$SSHD_CONFIG" "${SSHD_CONFIG}.backup_$(date +%Y%m%d%H%M%S)"
install -m 600 "$workdir/sshd_config" "$SSHD_CONFIG"
reload_ssh() {
  if systemctl is-active --quiet ssh.socket; then
    systemctl daemon-reload
    if [ "$SSH_SOCKET_ONLY" -eq 1 ]; then
      systemctl restart ssh.socket
    else
      systemctl reload "$SSH_SERVICE"
    fi
  else
    systemctl reload "$SSH_SERVICE"
  fi
}
if ! reload_ssh; then
  cp -p "$workdir/original" "$SSHD_CONFIG"
  reload_ssh || true
  echo 'SSH reload failed; original configuration restored.' >&2
  exit 1
fi
echo 'SSH requires public keys; root login is disabled. Keep the original session open until a new login succeeds.'
