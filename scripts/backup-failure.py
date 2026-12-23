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


def main():
    root = Path(__file__).resolve().parents[1]
    try:
        result = subprocess.run(
            ['docker', 'compose', '-f', str(root / 'compose.yml'), '--profile', 'backup-cli', 'config', '--format', 'json'],
            capture_output=True, text=True, timeout=15, check=True,
        )
        env = json.loads(result.stdout).get('services', {}).get('backup', {}).get('environment', {})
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
