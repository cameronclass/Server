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
  curl -fsSL https://tailscale.com/install.sh | sh
fi

echo "🚀 Bringing Tailscale up (follow the login URL shown below)..."
tailscale up --ssh
echo ""
echo "✅ Tailscale is connected! Example private HTTPS bookmark (no open ports needed):"
echo "   sudo tailscale serve --bg --https=8080 http://127.0.0.1:8080   # WhoDB"
echo "   sudo tailscale serve --bg --https=8090 http://127.0.0.1:8090   # Beszel"
