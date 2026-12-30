"""Modular Compose presets, port isolation, SSO wiring, SAN routes, and restore validation tests."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

PRESETS = {
    'lean': 'openship',
    'caddy-lean': 'caddy',
    'caddy-full': 'caddy,sso,postgres,valkey,whodb,beszel,dozzle,cup',
    'lite': 'openship,sso,postgres,valkey,whodb,monitoring',
    'app': 'openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring',
    'full': 'openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail,backup-cli',
    'extras': 'openship,sso,passkeys,beszel-agent,wg-easy,proxy',
}

PUBLIC_ALLOWED_PORTS = {25, 80, 443, 465, 587, 993, 4190, 51820}


class ComposeConstructorTests(unittest.TestCase):
    def compose_json(self, profiles, env_file=None):
        env = dict(os.environ, COMPOSE_PROFILES=profiles)
        out = subprocess.check_output(
            ['docker', 'compose', '--env-file', str(env_file or (ROOT / '.env.example')), '-f', str(ROOT / 'compose.yml'), 'config', '--format', 'json'],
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

        # Tinyauth runs in `sso` profile without depending on `pocket-id`, and maps TINYAUTH_POCKETID_CLIENT_SECRET cleanly
        with tempfile.TemporaryDirectory() as tmp:
            env_f = Path(tmp) / '.env'
            env_f.write_text((ROOT / '.env.example').read_text().replace('TINYAUTH_POCKETID_CLIENT_SECRET=', 'TINYAUTH_POCKETID_CLIENT_SECRET=my_secret_123'))
            sso_cfg = self.compose_json('sso', env_file=env_f)
            self.assertIn('tinyauth', sso_cfg['services'])
            self.assertNotIn('pocket-id', sso_cfg['services'])
            self.assertEqual(sso_cfg['services']['tinyauth']['environment']['TINYAUTH_OAUTH_PROVIDERS_POCKETID_CLIENTSECRET'], 'my_secret_123')

        proxy_cfg = self.compose_json('proxy')
        self.assertIn('proxy-egress', proxy_cfg['services']['proxy']['networks'])
        self.assertNotIn('edge-proxy', proxy_cfg['services']['proxy']['networks'])

        # Caddy admin port 2019 must NEVER be published, and domainless Compose renders cleanly
        with tempfile.TemporaryDirectory() as tmp:
            env_blank = Path(tmp) / '.env'
            env_blank.write_text((ROOT / '.env.example').read_text().replace('SERVER_DOMAIN=example.com', 'SERVER_DOMAIN='))
            caddy_cfg = self.compose_json('caddy,postgres,beszel', env_file=env_blank)
            self.assertIn('caddy', caddy_cfg['services'])
            self.assertIn('beszel', caddy_cfg['services'])
            self.assertNotIn('dozzle', caddy_cfg['services'])
            caddy_ports = {int(p['published']) for p in caddy_cfg['services']['caddy'].get('ports', [])}
            self.assertEqual(caddy_ports, {80, 443})
            self.assertNotIn(2019, caddy_ports)

    def test_wildcard_profiles_enumerates_all_stack_images_for_trivy_ci(self):
        env = dict(os.environ, COMPOSE_PROFILES='*')
        out = subprocess.check_output(
            ['docker', 'compose', '--env-file', str(ROOT / '.env.example'), '-p', 'server-check', '-f', str(ROOT / 'compose.yml'), 'config', '--images'],
            env=env, text=True,
        )
        images = set(out.splitlines())
        for expected in ('server-check-backup', 'server-check-proxy', 'server-stalwart:1.3.2-patched',
                         'henrygd/beszel-agent:0.21.2', 'ghcr.io/wg-easy/wg-easy:15'):
            self.assertIn(expected, images)

    def test_routes_fail_closed_password_passkeys_and_domainless_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / '.env'
            sites_dir = tmp_path / 'sites'
            acme_dir = tmp_path / 'acme'
            le_live = tmp_path / 'live'
            sites_dir.mkdir(); acme_dir.mkdir(); le_live.mkdir()

            san_cert = le_live / 'serverup-demo.example'
            san_cert.mkdir(parents=True)
            (san_cert / 'fullchain.pem').write_text('CERT')
            (san_cert / 'privkey.pem').write_text('KEY')

            mock_bin = tmp_path / 'bin'; mock_bin.mkdir()
            (mock_bin / 'docker').write_text('#!/bin/sh\nexit 0\n')
            (mock_bin / 'docker').chmod(0o755)
            base_env = dict(
                os.environ,
                SERVER_ENV_FILE=str(env_file),
                OPENSHIP_SITES_DIR=str(sites_dir),
                OPENSHIP_ACME_DIR=str(acme_dir),
                OPENSHIP_LE_LIVE=str(le_live),
                OPENSHIP_RENEW_HOOK=str(tmp_path / 'renew-hook.sh'),
                PATH=f'{mock_bin}:{os.environ["PATH"]}',
            )

            script_text = (
                (ROOT / 'system/routes.sh').read_text()
                .replace('[ "$EUID" -ne 0 ]', 'false')
                .replace('[ "$EUID" -eq 0 ]', 'true')
            )
            runner = tmp_path / 'routes-test.sh'
            runner.write_text(script_text)

            # 0) Domainless base mode -> clean no-op
            env_file.write_text('SERVER_DOMAIN=\nCOMPOSE_PROFILES=\n')
            base_res = subprocess.run(['bash', str(runner), '--skip-tls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('base / domainless mode', base_res.stdout)

            # 1) SSO active with NEITHER password NOR Passkeys -> fail-closed 503
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring\n'
                'TINYAUTH_USERS=\nTINYAUTH_POCKETID_CLIENT_ID=\n'
            )
            urls_locked = subprocess.run(['bash', str(ROOT / 'system/routes.sh'), '--print-urls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('[LOCKED 503]', urls_locked.stdout)
            self.assertNotIn('auth.demo.example', urls_locked.stdout)

            subprocess.run(['bash', str(runner), '--skip-tls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('return 503', (sites_dir / 'zz-infra-db.conf').read_text())
            self.assertIn('return 503', (sites_dir / 'zz-infra-logs.conf').read_text())

            # 2) Auto-generated Tinyauth password active -> admin routes open behind auth_request
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring\n'
                "TINYAUTH_USERS='admin:$2y$10$hash'\n"
                'DISABLE_PUBLIC_SUBDOMAINS=s3,s3-console\n'
            )
            urls_pw = subprocess.run(['bash', str(ROOT / 'system/routes.sh'), '--print-urls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('[Admin Login]', urls_pw.stdout)
            self.assertNotIn('s3.demo.example', urls_pw.stdout)

            subprocess.run(['bash', str(runner), '--skip-tls'], env=base_env, text=True, capture_output=True, check=True)
            db_conf = (sites_dir / 'zz-infra-db.conf').read_text()
            self.assertIn('auth_request /tinyauth;', db_conf)
            self.assertIn('serverup-demo.example/fullchain.pem', db_conf)
            self.assertIn('Connection $serverup_connection_upgrade;', db_conf)
            self.assertFalse((sites_dir / 'zz-infra-s3.conf').exists())

            # 3) Passkeys enabled -> publishes auth.demo.example + [Passkey SSO]
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'COMPOSE_PROFILES=openship,sso,passkeys,whodb\n'
                'TINYAUTH_POCKETID_CLIENT_ID=client123\n'
            )
            urls_pk = subprocess.run(['bash', str(ROOT / 'system/routes.sh'), '--print-urls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('https://auth.demo.example', urls_pk.stdout)
            self.assertIn('[Passkey SSO]', urls_pk.stdout)

            # 4) Caddy engine: fail-closed 503 without Tinyauth auth, forward_auth /api/auth/caddy with password, empty when domainless
            caddy_dir = tmp_path / 'caddy'
            caddy_env = dict(base_env, SERVERUP_DATA_DIR=str(tmp_path), CADDY_CONFIG_DIR=str(caddy_dir))
            env_file.write_text(
                'DEPLOY_ENGINE=caddy\n'
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=caddy,sso,whodb,beszel\n'
                'TINYAUTH_USERS=\nTINYAUTH_POCKETID_CLIENT_ID=\n'
            )
            subprocess.run(['bash', str(runner), '--skip-tls'], env=caddy_env, text=True, capture_output=True, check=True)
            caddy_locked = (caddy_dir / 'sites/zz-infra.caddy').read_text()
            self.assertIn('respond "Admin login not configured. Run: sudo serverup" 503', caddy_locked)
            self.assertIn('db.demo.example', caddy_locked)
            self.assertIn('monitor.demo.example', caddy_locked)

            env_file.write_text(
                'DEPLOY_ENGINE=caddy\n'
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=caddy,sso,whodb,beszel\n'
                "TINYAUTH_USERS='admin:$2y$10$hash'\n"
            )
            subprocess.run(['bash', str(runner), '--skip-tls'], env=caddy_env, text=True, capture_output=True, check=True)
            caddy_open = (caddy_dir / 'sites/zz-infra.caddy').read_text()
            self.assertIn('forward_auth tinyauth:3000', caddy_open)
            self.assertIn('/api/auth/caddy', caddy_open)
            self.assertIn('reverse_proxy whodb:8080', caddy_open)
            self.assertIn('reverse_proxy beszel:8090', caddy_open)

            # Domainless Caddy writes empty zz-infra.caddy without failing
            env_file.write_text('DEPLOY_ENGINE=caddy\nSERVER_DOMAIN=\nCOMPOSE_PROFILES=caddy\n')
            subprocess.run(['bash', str(runner), '--skip-tls'], env=caddy_env, text=True, capture_output=True, check=True)
            self.assertEqual((caddy_dir / 'sites/zz-infra.caddy').read_text().strip(), '')

            # Dokploy / Coolify engines cleanly no-op routes.sh
            env_file.write_text('DEPLOY_ENGINE=dokploy\nSERVER_DOMAIN=demo.example\nCOMPOSE_PROFILES=\n')
            dk_res = subprocess.run(['bash', str(runner), '--skip-tls'], env=caddy_env, text=True, capture_output=True, check=True)
            self.assertIn('base / domainless mode', dk_res.stdout)

    def test_restore_service_image_without_dotenv_and_rocksdb_hardlinks(self):
        restore_src = (ROOT / 'stack/backup/restore.sh').read_text()
        svc_fn = restore_src[restore_src.index('service_image() {'):restore_src.index('restore_volume() {')]
        out = subprocess.check_output(
            ['bash', '-ec', f'ROOT_DIR={str(ROOT)!r}\n{svc_fn}\nservice_image postgres postgres'],
            text=True,
        ).strip()
        self.assertTrue(out.startswith('postgres:18-alpine@sha256:'), out)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mock_bin = root / 'bin'; mock_bin.mkdir()
            (mock_bin / 'flock').write_text('#!/bin/sh\nexit 0\n'); (mock_bin / 'flock').chmod(0o755)
            env = dict(os.environ, PATH=f'{mock_bin}:{os.environ["PATH"]}', SERVER_BACKUP_LOCK_FILE=str(root / 'lock'), TMPDIR=str(root))

            good_tar = root / 'mail_stalwart_data_2026-12-27_00-00-00.tar.gz'
            with tarfile.open(good_tar, 'w:gz') as tar:
                f1 = tarfile.TarInfo('blobs/0001.sst'); f1.size = 4
                tar.addfile(f1, io.BytesIO(b'data'))
                hl = tarfile.TarInfo('checkpoint/0001.sst'); hl.type = tarfile.LNKTYPE; hl.linkname = 'blobs/0001.sst'
                tar.addfile(hl)
            Path(str(good_tar) + '.sha256').write_text(hashlib.sha256(good_tar.read_bytes()).hexdigest() + '  ' + good_tar.name + '\n')
            ok = subprocess.run(['bash', str(ROOT / 'stack/backup/restore.sh'), str(good_tar)], input='no\n', env=env, text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn('Verified archive:', ok.stdout)

            bad_tar = root / 'mail_stalwart_data_bad.tar.gz'
            with tarfile.open(bad_tar, 'w:gz') as tar:
                hl = tarfile.TarInfo('escape.sst'); hl.type = tarfile.LNKTYPE; hl.linkname = '../../etc/shadow'
                tar.addfile(hl)
            Path(str(bad_tar) + '.sha256').write_text(hashlib.sha256(bad_tar.read_bytes()).hexdigest() + '  ' + bad_tar.name + '\n')
            bad = subprocess.run(['bash', str(ROOT / 'stack/backup/restore.sh'), str(bad_tar)], input='no\n', env=env, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('Unsafe archive member', bad.stderr)


if __name__ == '__main__':
    unittest.main()
