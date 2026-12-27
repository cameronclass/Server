#!/usr/bin/env python3
"""Report host-level backup failures even when the backup container is unavailable."""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import urllib.parse
import urllib.request


def parse_env_fallback(env_path: Path) -> dict:
    values = {}
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(errors='replace').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, val = line.split('=', 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        values[key.strip()] = val
    return values


def main(root: Path | None = None):
    root = root or Path(__file__).resolve().parents[1]
    try:
        try:
            result = subprocess.run(
                ['docker', 'compose', '-f', str(root / 'compose.yml'), '--profile', 'backup-cli', 'config', '--format', 'json'],
                capture_output=True, text=True, timeout=15, check=True,
            )
            env = json.loads(result.stdout).get('services', {}).get('backup', {}).get('environment', {})
        except Exception:
            env = parse_env_fallback(root / '.env')
        token = env.get('TELEGRAM_BOT_TOKEN', '')
        chat = env.get('TELEGRAM_CHAT_ID', '')
        if not token or not chat:
            print('Backup failed; Telegram is not configured. Inspect data-backup.service journal.')
            return 0
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
            raise ValueError('Invalid notification configuration')
        body = urllib.parse.urlencode({
            'chat_id': chat,
            'text': f'Backup FAILED on {socket.gethostname()}. Inspect journalctl -u data-backup.service.',
        }).encode()
        request = urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage', data=body)
        with urllib.request.urlopen(request, timeout=10) as response:
            if not json.load(response).get('ok'):
                raise ValueError('Notification rejected')
        return 0
    except Exception:
        # Transport exceptions can include the secret-bearing URL: never print them.
        print('Could not report backup failure. Inspect the service journal and notification configuration.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
