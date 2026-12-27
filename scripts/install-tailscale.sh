#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Optional Private Access Installer: Tailscale (Zero-Port Private Admin Mesh)
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo: sudo $0" >&2
  exit 1
fi

if ! command -v tailscale >/dev/null 2>&1; then
  echo "🔗 Installing Tailscale from official repository..."
  INSTALLER=$(mktemp)
  trap 'rm -f -- "$INSTALLER"' EXIT
  curl -fsSL --connect-timeout 10 --max-time 60 https://tailscale.com/install.sh -o "$INSTALLER"
  sh "$INSTALLER"
fi

echo "🚀 Bringing Tailscale up (follow the login URL shown below)..."
# Keep hardened OpenSSH (init-user.sh) authoritative by default; pass `--ssh` explicitly if desired
tailscale up "$@"
echo ""
echo "✅ Tailscale is connected! Publish private admin UIs over Tailscale HTTPS (0 public ports):"
echo "   sudo tailscale serve --bg --https=8080 http://127.0.0.1:8080   # WhoDB"
echo "   sudo tailscale serve --bg --https=8090 http://127.0.0.1:8090   # Beszel"
