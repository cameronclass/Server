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
    'default': 'openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,beszel-agent,mail',
    'minimal': 'openship,sso,monitoring',
    'arcane-4gb': 'caddy,arcane,sso,postgres,valkey,whodb,databasus,garage,monitoring',
    'komodo-rust': 'caddy,komodo,sso,postgres,valkey,whodb,databasus,garage,monitoring',
    'extras': 'caddy,arcane,sso,filebrowser,backrest,backup-cli,wg-easy,proxy',
    'zerobyte-alt': 'openship,sso,postgres,valkey,zerobyte',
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

        # Verify key module invariants
        garage_cfg = self.compose_json('garage')
        self.assertIn('GARAGE_UI_GARAGE_ADMIN_TOKEN', garage_cfg['services']['garage-ui']['environment'])
        komodo_cfg = self.compose_json('komodo')
        self.assertIn('edge-proxy', komodo_cfg['services']['komodo-periphery']['networks'])
        proxy_cfg = self.compose_json('proxy')
        self.assertIn('proxy-egress', proxy_cfg['services']['proxy']['networks'])
        self.assertNotIn('edge-proxy', proxy_cfg['services']['proxy']['networks'])

    def test_wildcard_profiles_enumerates_all_stack_images_for_trivy_ci(self):
        env = dict(os.environ, COMPOSE_PROFILES='*')
        out = subprocess.check_output(
            ['docker', 'compose', '--env-file', str(ROOT / '.env.example'), '-p', 'server-check', '-f', str(ROOT / 'compose.yml'), 'config', '--images'],
            env=env, text=True,
        )
        images = set(out.splitlines())
        for expected in ('server-check-backup', 'server-check-proxy', 'server-stalwart:1.3.2-patched',
                         'noooste/garage-ui:v0.15.0', 'henrygd/beszel-agent:0.21.2', 'ghcr.io/wg-easy/wg-easy:15'):
            self.assertIn(expected, images)

    def test_sync_routes_fail_closed_sso_and_caddy_and_openship_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / '.env'
            sites_dir = tmp_path / 'sites'
            acme_dir = tmp_path / 'acme'
            le_live = tmp_path / 'live'
            caddy_dir = tmp_path / 'caddy.d'
            sites_dir.mkdir(); acme_dir.mkdir(); le_live.mkdir(); caddy_dir.mkdir()

            for sub in ('server', 'auth', 'login', 'db', 'backup', 's3', 's3-console', 'monitor', 'logs', 'updates', 'mail'):
                cert = le_live / f'{sub}.demo.example'
                cert.mkdir(parents=True)
                (cert / 'fullchain.pem').write_text('CERT')
                (cert / 'privkey.pem').write_text('KEY')

            # Mock root EUID & offline docker for non-root unit test execution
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
                CADDY_RUNTIME_DIR=str(caddy_dir),
                PATH=f'{mock_bin}:{os.environ["PATH"]}',
            )

            # 1) Openship mode BEFORE Passkeys setup (SSO_READY=0): protected routes MUST fail-closed (503)
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail\n'
                'TINYAUTH_POCKETID_CLIENT_ID=\n'
            )
            urls_locked = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--print-urls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('[LOCKED 503', urls_locked.stdout)

            # Run file generation via unshare/fakeroot-free EUID bypass in subshell
            script_text = (ROOT / 'scripts/sync-routes.sh').read_text().replace('[ "$EUID" -ne 0 ]', 'false')
            runner = tmp_path / 'sync-routes-test.sh'
            runner.write_text(script_text)
            subprocess.run(['bash', str(runner), '--skip-tls'], env=base_env, text=True, capture_output=True, check=True)

            self.assertIn('return 503', (sites_dir / 'zz-infra-db.conf').read_text())
            self.assertIn('return 503', (sites_dir / 'zz-infra-logs.conf').read_text())
            self.assertIn('proxy_pass http://127.0.0.1:1411;', (sites_dir / 'zz-infra-auth.conf').read_text())

            # 2) Openship mode AFTER Passkeys setup (SSO_READY=1) + DISABLE_PUBLIC_SUBDOMAINS
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'ACME_EMAIL=ops@demo.example\n'
                'COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail\n'
                'TINYAUTH_POCKETID_CLIENT_ID=client123\n'
                'DISABLE_PUBLIC_SUBDOMAINS=s3,s3-console\n'
            )
            urls = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--print-urls'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('[Passkey SSO]', urls.stdout)
            self.assertNotIn('s3.demo.example', urls.stdout)
            self.assertNotIn('s3-console.demo.example', urls.stdout)

            dry = subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh'), '--dry-run'], env=base_env, text=True, capture_output=True, check=True)
            self.assertIn('zz-infra-db.conf', dry.stdout)
            self.assertIn('auth=1/1', dry.stdout)

            subprocess.run(['bash', str(runner), '--skip-tls'], env=base_env, text=True, capture_output=True, check=True)
            db_conf = (sites_dir / 'zz-infra-db.conf').read_text()
            logs_conf = (sites_dir / 'zz-infra-logs.conf').read_text()
            self.assertIn('auth_request /tinyauth;', db_conf)
            self.assertIn('proxy_set_header X-Forwarded-Host "";', db_conf)
            self.assertIn('Connection $server_v2_connection_upgrade;', db_conf)
            self.assertIn('proxy_buffering off;', logs_conf)
            self.assertFalse((sites_dir / 'zz-infra-s3.conf').exists())
            self.assertFalse((sites_dir / 'zz-infra-s3-console.conf').exists())

            # 3) Caddy mode: fail-closed 503 when SSO_READY=0, honors DISABLE_PUBLIC_SUBDOMAINS, never dirties Caddyfile.base
            tracked_before = (ROOT / 'modules/proxy-caddy/Caddyfile.base').read_text()
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'COMPOSE_PROFILES=caddy,arcane,sso,whodb,garage,monitoring\n'
                'TINYAUTH_POCKETID_CLIENT_ID=\n'
                'DISABLE_PUBLIC_SUBDOMAINS=s3,s3-console,db\n'
            )
            subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh')], env=base_env, text=True, capture_output=True, check=True)
            self.assertEqual(tracked_before, (ROOT / 'modules/proxy-caddy/Caddyfile.base').read_text())
            caddy_locked = (caddy_dir / 'zz-infra.caddy').read_text()
            self.assertIn('503', caddy_locked)
            self.assertNotIn('s3.demo.example', caddy_locked)
            self.assertNotIn('db.demo.example', caddy_locked)
            self.assertIn('logs.demo.example', caddy_locked)
            self.assertIn('import admin_auth', caddy_locked)

            env_file.write_text(env_file.read_text().replace('TINYAUTH_POCKETID_CLIENT_ID=', 'TINYAUTH_POCKETID_CLIENT_ID=ok'))
            subprocess.run(['bash', str(ROOT / 'scripts/sync-routes.sh')], env=base_env, text=True, capture_output=True, check=True)
            caddy_ready = (caddy_dir / 'zz-infra.caddy').read_text()
            self.assertIn('forward_auth tinyauth:3000', caddy_ready)

    def test_wizard_generates_secrets_backfills_partial_env_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'bootstrap').mkdir()
            shutil.copyfile(ROOT / '.env.example', work / '.env.example')
            shutil.copyfile(ROOT / 'bootstrap/wizard.sh', work / 'bootstrap/wizard.sh')

            # Pre-seeded 1-line .env must backfill .env.example, rewrite ACME_EMAIL, and pass compose config
            (work / '.env').write_text('SERVER_DOMAIN=demo.example\n')
            res = subprocess.run(['bash', str(work / 'bootstrap/wizard.sh'), '--non-interactive', '--preset', 'default'],
                                 cwd=work, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (work / '.env').read_text()
            self.assertNotIn('CHANGE_TO_', env_text)
            self.assertIn('ACME_EMAIL=admin@demo.example', env_text)
            self.assertIn('POSTGRES_USER=postgres', env_text)
            self.assertIn('COMPOSE_PROFILES=openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail', env_text)
            cfg = self.compose_json('openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail', env_file=work / '.env')
            self.assertIn('postgres', cfg['services'])

            # Conflict guards: openship+caddy, rustfs+garage, backrest+zerobyte must all be rejected
            for bad_profiles, msg in [
                ('openship,caddy', 'openship and caddy'),
                ('openship,rustfs,garage', 'rustfs or garage'),
                ('openship,backrest,zerobyte', 'backrest or zerobyte'),
            ]:
                (work / '.env').write_text(f'SERVER_DOMAIN=demo.example\nCOMPOSE_PROFILES={bad_profiles}\n')
                bad = subprocess.run(['bash', str(work / 'bootstrap/wizard.sh'), '--non-interactive'],
                                     cwd=work, text=True, capture_output=True)
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn(msg, bad.stderr)

    def test_restore_service_image_without_dotenv_and_rocksdb_hardlinks(self):
        import hashlib
        import io
        import tarfile

        # 1) service_image() fallback to .env.example when .env is absent on fresh DR host
        restore_src = (ROOT / 'scripts/restore.sh').read_text()
        svc_fn = restore_src[restore_src.index('service_image() {'):restore_src.index('restore_volume() {')]
        out = subprocess.check_output(
            ['bash', '-ec', f'ROOT_DIR={str(ROOT)!r}\n{svc_fn}\nservice_image postgres postgres'],
            text=True,
        ).strip()
        self.assertTrue(out.startswith('postgres:18-alpine@sha256:'), out)

        # 2) Valid internal RocksDB hardlink (LNKTYPE) passes validation, escaping hardlink/symlink fails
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
            ok = subprocess.run(['bash', str(ROOT / 'scripts/restore.sh'), str(good_tar)], input='no\n', env=env, text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn('Verified archive:', ok.stdout)

            bad_tar = root / 'mail_stalwart_data_bad.tar.gz'
            with tarfile.open(bad_tar, 'w:gz') as tar:
                hl = tarfile.TarInfo('escape.sst'); hl.type = tarfile.LNKTYPE; hl.linkname = '../../etc/shadow'
                tar.addfile(hl)
            Path(str(bad_tar) + '.sha256').write_text(hashlib.sha256(bad_tar.read_bytes()).hexdigest() + '  ' + bad_tar.name + '\n')
            bad = subprocess.run(['bash', str(ROOT / 'scripts/restore.sh'), str(bad_tar)], input='no\n', env=env, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('Unsafe archive member', bad.stderr)


if __name__ == '__main__':
    unittest.main()
