#!/usr/bin/env python3
"""Report host-level backup failures even when the backup container is unavailable."""
from __future__ import annotations

import json
import os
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


def _resolve_data_dir(root: Path) -> Path:
    env_dir = os.environ.get('SERVERUP_DATA_DIR', '').strip()
    if env_dir:
        return Path(env_dir)
    if (root / '.env').is_file() or (root / 'state.json').is_file():
        return root
    conf = Path('/etc/serverup/server.conf')
    if conf.is_file() and not conf.is_symlink():
        cfg = parse_env_fallback(conf)
        if cfg.get('SERVERUP_DATA_DIR'):
            return Path(cfg['SERVERUP_DATA_DIR'])
    return root


def main(root: Path | None = None):
    root = root or Path(__file__).resolve().parents[2]
    data_dir = _resolve_data_dir(root)
    env_file = data_dir / '.env'
    try:
        try:
            cmd = ['docker', 'compose']
            if env_file.is_file():
                cmd += ['--env-file', str(env_file)]
            cmd += ['-f', str(root / 'compose.yml'), '--profile', 'backup-cli', 'config', '--format', 'json']
            run_env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir))
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=True, env=run_env)
            env = json.loads(result.stdout).get('services', {}).get('backup', {}).get('environment', {})
        except Exception:
            env = parse_env_fallback(env_file)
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
