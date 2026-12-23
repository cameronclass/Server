"""Modular Compose presets, port-collision guards, wizard, and route sync tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

PRESETS = {
    'default': 'openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail',
    'minimal': 'openship,sso,monitoring',
    'arcane-4gb': 'caddy,arcane,sso,postgres,valkey,whodb,databasus,garage,monitoring',
    'komodo-rust': 'caddy,komodo,sso,postgres,valkey,whodb,databasus,garage,monitoring',
    'extras': 'caddy,arcane,sso,filebrowser,backrest,backup-cli,wg-easy,proxy',
    'zerobyte-alt': 'openship,sso,postgres,valkey,zerobyte',
}

PUBLIC_ALLOWED_PORTS = {25, 80, 443, 465, 587, 993, 4190, 51820}


class ComposeConstructorTests(unittest.TestCase):
    def compose_json(self, profiles):
        env = dict(os.environ, COMPOSE_PROFILES=profiles)
        out = subprocess.check_output(
            ['docker', 'compose', '--env-file', str(ROOT / '.env.example'), '-f', str(ROOT / 'compose.yml'), 'config', '--format', 'json'],
            env=env, text=True, stderr=subprocess.PIPE,
        )
        return json.loads(out)

    def test_all_presets_render_without_port_collisions_or_exposed_admin_ports(self):
        for name, profiles in PRESETS.items():
            with self.subTest(preset=name):
                cfg = self.compose_json(profiles)
                services = cfg.get('services', {})
                self.assertGreater(len(services), 0)
                seen_ports = {}
                for svc_name, svc in services.items():
                    for port in svc.get('ports', []):
                        published = int(port['published'])
                        proto = port.get('protocol', 'tcp')
                        host_ip = port.get('host_ip', '')
                        key = (host_ip, published, proto)
                        self.assertNotIn(key, seen_ports, f'Port collision on {key} between {seen_ports.get(key)} and {svc_name}')
                        seen_ports[key] = svc_name
                        if published not in PUBLIC_ALLOWED_PORTS:
                            self.assertEqual(host_ip, '127.0.0.1', f'{svc_name} publishes non-public port {published} outside 127.0.0.1')

    def test_sync_routes_dry_run_and_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / '.env'
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail\n'
                'TINYAUTH_POCKETID_CLIENT_ID=client123\n'
            )
            env = dict(os.environ, SERVER_ENV_FILE=str(env_file))
            urls = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--print-urls'], env=env, text=True, capture_output=True, check=True)
            for sub in ['server.demo.example', 'auth.demo.example', 'login.demo.example', 'db.demo.example',
                        'backup.demo.example', 's3.demo.example', 's3-console.demo.example',
                        'monitor.demo.example', 'logs.demo.example', 'updates.demo.example', 'mail.demo.example']:
                self.assertIn(sub, urls.stdout)
            self.assertIn('[Passkey SSO]', urls.stdout)

            dry = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--dry-run'], env=env, text=True, capture_output=True, check=True)
            self.assertIn('zz-infra-db.conf', dry.stdout)
            self.assertIn('auth=1/1', dry.stdout)

            # Verify DISABLE_PUBLIC_SUBDOMAINS keeps selected services internal-only
            env_file.write_text(env_file.read_text() + 'DISABLE_PUBLIC_SUBDOMAINS=s3,s3-console,db\n')
            filtered = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--print-urls'], env=env, text=True, capture_output=True, check=True)
            self.assertNotIn('s3.demo.example', filtered.stdout)
            self.assertNotIn('s3-console.demo.example', filtered.stdout)
            self.assertNotIn('db.demo.example', filtered.stdout)
            self.assertIn('server.demo.example', filtered.stdout)

    def test_wizard_generates_secrets_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'bootstrap').mkdir()
            shutil.copyfile(ROOT / '.env.example', work / '.env.example')
            shutil.copyfile(ROOT / 'bootstrap/wizard.sh', work / 'bootstrap/wizard.sh')
            res = subprocess.run(['bash', str(work / 'bootstrap/wizard.sh'), '--non-interactive', '--preset', 'default'],
                                 cwd=work, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (work / '.env').read_text()
            self.assertNotIn('CHANGE_TO_', env_text)
            self.assertIn('COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail', env_text)

            # Conflict guard: openship + caddy must be rejected
            (work / '.env').write_text('SERVER_DOMAIN=demo.example\nCOMPOSE_PROFILES=openship,caddy\n')
            bad = subprocess.run(['bash', str(work / 'bootstrap/wizard.sh'), '--non-interactive'],
                                 cwd=work, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('openship and caddy', bad.stderr)


if __name__ == '__main__':
    unittest.main()
