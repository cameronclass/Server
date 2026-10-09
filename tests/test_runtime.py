"""Isolated image smoke tests. No published ports, mail delivery or real credentials."""
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    result = subprocess.run(args, text=True, capture_output=True, timeout=180)
    if result.returncode:
        raise RuntimeError(f'Runtime command failed: {result.stdout}\n{result.stderr}')
    return result.stdout


class RuntimeTests(unittest.TestCase):
    def test_proxy_authentication_and_forwarding(self):
        image = os.environ.get('TEST_PROXY_IMAGE', 'server-check-proxy:latest')
        script = r'''
set -eu
printf 'HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\nproxy-proof' | nc -l -p 18080 -w 10 > /tmp/request &
/bin/gost -L 'auto://fixture:fixture-pass@:1080' -L 'http://fixture:fixture-pass@:1081' > /tmp/gost.log 2>&1 &
for attempt in 1 2 3 4 5; do nc -z 127.0.0.1 1081 && break; sleep 1; done
socks_denied=$(printf '\005\001\000' | nc -w 1 127.0.0.1 1080 | od -An -tx1 | tr -d ' \n')
[ "$socks_denied" = 05ff ]
socks_allowed=$(printf '\005\001\002\001\007fixture\014fixture-pass' | nc -w 1 127.0.0.1 1080 | od -An -tx1 | tr -d ' \n')
[ "$socks_allowed" = 05020100 ]
anonymous=$(printf 'GET http://127.0.0.1:18080/ HTTP/1.1\r\nHost: 127.0.0.1:18080\r\nConnection: close\r\n\r\n' | nc -w 3 127.0.0.1 1081)
printf '%s' "$anonymous" | grep -q '407'
auth=$(printf 'fixture:fixture-pass' | base64)
authorized=$(printf 'GET http://127.0.0.1:18080/ HTTP/1.1\r\nHost: 127.0.0.1:18080\r\nProxy-Authorization: Basic %s\r\nConnection: close\r\n\r\n' "$auth" | nc -w 3 127.0.0.1 1081)
printf '%s' "$authorized" | grep -q 'proxy-proof'
echo PROXY_OK
'''
        self.assertIn('PROXY_OK', run('docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'sh', image, '-ec', script))

    def test_mail_images_health_without_external_network(self):
        config = json.loads(run('docker', 'compose', '--env-file', str(ROOT/'.env.example'), '-f', str(ROOT/'docker-compose.yml'), 'config', '--format', 'json'))
        for service, endpoint, command in [('stalwart', 'http://127.0.0.1:8080/healthz/live', 'curl'),
                                            ('bulwark', 'http://127.0.0.1:3000/api/health', 'wget')]:
            name = 'audit-runtime-' + service + '-' + uuid.uuid4().hex[:8]
            try:
                run('docker', 'run', '-d', '--name', name, '--network', 'none',
                    '-e', 'SESSION_SECRET='+'f'*64, '-e', 'BULWARK_TELEMETRY=off', '-e', 'BULWARK_UPDATE_CHECK=off',
                    '-e', 'STALWART_PUBLIC_URL=https://mail.example.test', config['services'][service]['image'])
                probe = ['curl', '-fsS', '--max-time', '3', endpoint] if command == 'curl' else ['wget', '-q', '-T', '3', '-O', '-', endpoint]
                for _ in range(60):
                    result = subprocess.run(['docker', 'exec', name, *probe], capture_output=True, text=True, timeout=5)
                    if result.returncode == 0:
                        break
                    time.sleep(1)
                else:
                    self.fail(f'{service} health endpoint did not become ready in isolation')
                self.assertTrue(result.stdout.strip())
            finally:
                subprocess.run(['docker', 'rm', '-f', '-v', name], capture_output=True)


if __name__ == '__main__':
    unittest.main()
