"""Isolated service-helper regressions; no Docker daemon, network, or real secrets."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MOCK = r'''
import json, os, pathlib, subprocess, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
root = pathlib.Path(os.environ['MOCK_ROOT'])
with (root / 'calls').open('a') as f:
    f.write(json.dumps([name, *args]) + '\n')
if name == 'id':
    print(os.environ.get('MOCK_UID', '0'))
elif name == 'openssl':
    print('a' * 48)
elif name == 'flock':
    sys.exit(int(os.environ.get('MOCK_LOCK_ERROR', '0')))
elif name == 'timeout':
    sys.exit(subprocess.call(args[3:]))
elif name == 'stat':
    print(int(pathlib.Path(args[-1]).stat().st_mtime))
elif name == 'ufw':
    print('Status: active')
elif name == 'systemctl':
    if 'show' in args:
        print(os.environ.get('MOCK_BACKUP_RESULT', 'success'))
    elif 'is-active' in args and 'reaction' in args:
        sys.exit(int(os.environ.get('MOCK_REACTION_EXIT', '0')))
elif name == 'fail2ban-client':
    sys.exit(int(os.environ.get('MOCK_FAIL2BAN_EXIT', '0')))
elif name == 'curl':
    print(os.environ.get('MOCK_HTTP', '200'), end='')
    sys.exit(int(os.environ.get('MOCK_CURL_EXIT', '0')))
elif name == 'docker':
    if args[0] == 'ps':
        print(os.environ.get('MOCK_CONTAINERS', 'data-postgres\ndata-backup'))
    elif args[0] == 'inspect':
        print(os.environ.get('MOCK_INSPECT_RUNNING', 'true'))
    elif args[0] == 'exec':
        args = args[1:]
        if args[0] == '-i': args = args[1:]
        container, *cmd = args
        if container == 'data-postgres':
            env = dict(os.environ, POSTGRES_USER='custom_admin', POSTGRES_DB='admin_db')
            sys.exit(subprocess.call(cmd, env=env))
        elif container == 'data-valkey':
            print(os.environ.get('MOCK_VALKEY', 'PONG'))
        elif cmd[0] == 'curl':
            sys.exit(subprocess.call(cmd))
        elif container in ('data-backup', 'data-rustfs', 'data-garage'):
            sys.exit(int(os.environ.get('MOCK_S3_EXIT', '0')))
        else:
            sys.exit(0)
    elif args[0] == 'info':
        sys.exit(int(os.environ.get('MOCK_DOCKER_EXIT', '0')))
elif name == 'psql':
    assert args[args.index('-U') + 1] == 'custom_admin', args
    assert args[args.index('-d') + 1] == 'admin_db', args
    state_file = root / 'db-state'
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    sql = args[args.index('-c') + 1] if '-c' in args else sys.stdin.read()
    mode = os.environ.get('MOCK_SQL_FAILURE', '')
    code = 0
    if 'pg_roles' in sql:
        print(int(bool(state.get('role') or state.get('db'))))
    elif 'CREATE ROLE' in sql:
        assert (root / 'credentials/shop.env').exists(), 'SQL ran before credentials persisted'
        state['role'] = True
        if mode == 'role_ambiguous': code = 1
    elif 'CREATE DATABASE' in sql:
        assert 'ALLOW_CONNECTIONS false' in sql
        if mode != 'database': state.update(db=True, connected=False)
        if mode in ('database', 'database_ambiguous'): code = 1
    elif 'DROP ROLE' in sql:
        if state.get('db'): code = 1
        else: state['role'] = False
    elif 'REVOKE CONNECT' in sql:
        if mode == 'revoke': code = 1
        else:
            assert 'ALTER DATABASE "shop" ALLOW_CONNECTIONS true' in sql
            state.update(revoked=True, connected=True)
    state_file.write_text(json.dumps(state))
    sys.exit(code)
'''


class ServiceHelpers(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='server-services-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'scripts').mkdir()
        for name in ('create-project-db.sh', 'doctor.sh', 's3-make-bucket.sh'):
            shutil.copyfile(ROOT / 'scripts' / name, self.root / 'scripts' / name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('id', 'openssl', 'flock', 'timeout', 'stat', 'ufw', 'systemctl',
                     'curl', 'docker', 'psql', 'fail2ban-client', 'free'):
            path = self.bin / name
            path.write_text(f'#!{sys.executable}\n' + MOCK)
            path.chmod(0o755)
        self.env = dict(os.environ, MOCK_ROOT=str(self.root), PATH=f'{self.bin}:{os.environ["PATH"]}')

    def run_script(self, name, *args, **env):
        return subprocess.run(['bash', str(self.root / 'scripts' / name), *args],
                              env=dict(self.env, **env), capture_output=True, text=True, timeout=15)

    def state(self):
        return json.loads((self.root / 'db-state').read_text())

    def calls(self):
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_database_success_custom_admin_and_private_credentials(self):
        result = self.run_script('create-project-db.sh', 'shop')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state(), dict(role=True, db=True, connected=True, revoked=True))
        secret = self.root / 'credentials/shop.env'
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        self.assertEqual(secret.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn('a' * 48, result.stdout + result.stderr)

    def test_database_failure_removes_only_new_unused_role_and_allows_retry(self):
        result = self.run_script('create-project-db.sh', 'shop', MOCK_SQL_FAILURE='database')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.state()['role'])
        self.assertFalse((self.root / 'credentials/shop.env').exists())
        self.assertEqual(self.run_script('create-project-db.sh', 'shop').returncode, 0)

    def test_uncertain_or_late_failure_preserves_credentials_and_state(self):
        for mode in ('role_ambiguous', 'database_ambiguous', 'revoke'):
            with self.subTest(mode=mode):
                (self.root / 'db-state').unlink(missing_ok=True)
                secret = self.root / 'credentials/shop.env'
                secret.unlink(missing_ok=True)
                result = self.run_script('create-project-db.sh', 'shop', MOCK_SQL_FAILURE=mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(secret.exists())
                self.assertTrue(self.state()['role'])
                self.assertNotEqual(self.run_script('create-project-db.sh', 'shop').returncode, 0)
                if mode == 'revoke': self.assertFalse(self.state()['connected'])

    def test_existing_role_is_never_deleted(self):
        (self.root / 'db-state').write_text('{"role":true}')
        result = self.run_script('create-project-db.sh', 'shop')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.state()['role'])
        self.assertFalse((self.root / 'credentials/shop.env').exists())
        self.assertFalse(any('DROP ROLE' in ' '.join(c) for c in self.calls()))

    def test_lock_failure_prevents_database_calls(self):
        result = self.run_script('create-project-db.sh', 'shop', MOCK_LOCK_ERROR='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == 'docker' for c in self.calls()))

    def test_helpers_reject_unprivileged_invocation(self):
        for script, args in [('create-project-db.sh', ['shop']), ('doctor.sh', []),
                             ('s3-make-bucket.sh', ['shop-bucket'])]:
            with self.subTest(script=script):
                result = self.run_script(script, *args, MOCK_UID='1000')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('sudo', result.stderr)
        self.assertFalse(any(c[0] == 'docker' for c in self.calls()))

    def test_invalid_names_never_reach_docker(self):
        for script, value in [('create-project-db.sh', 'a;DROP'),
                              ('s3-make-bucket.sh', 'a..b'), ('s3-make-bucket.sh', '127.0.0.1')]:
            self.assertNotEqual(self.run_script(script, value).returncode, 0)
        self.assertFalse(any(c[0] == 'docker' for c in self.calls()))

    def test_bucket_creation_across_rustfs_garage_and_failure(self):
        # Default Server v2 path: data-rustfs uses built-in `rc` without `docker run amazon/aws-cli:latest`
        res_rustfs = self.run_script('s3-make-bucket.sh', 'shop-bucket', MOCK_CONTAINERS='data-rustfs')
        self.assertEqual(res_rustfs.returncode, 0, res_rustfs.stderr)
        self.assertIn('is ready', res_rustfs.stdout)
        self.assertFalse(any(c[:2] == ['docker', 'run'] for c in self.calls()))
        self.assertTrue(any('data-rustfs' in c and 'rc alias set' in ' '.join(c) for c in self.calls()))

        # Garage path: idempotent info || create
        (self.root / 'calls').unlink(missing_ok=True)
        res_garage = self.run_script('s3-make-bucket.sh', 'shop-bucket', MOCK_CONTAINERS='data-garage')
        self.assertEqual(res_garage.returncode, 0, res_garage.stderr)
        self.assertIn('Garage', res_garage.stdout)
        self.assertTrue(any('data-garage' in c and '/garage bucket info' in ' '.join(c) for c in self.calls()))

        # Failure path
        result = self.run_script('s3-make-bucket.sh', 'shop-bucket', MOCK_CONTAINERS='data-rustfs', MOCK_S3_EXIT='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('is ready', result.stdout)

    def prepare_healthy_doctor(self, profiles='openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail'):
        (self.root / '.env').write_text(f'COMPOSE_PROFILES={profiles}\n')

    def test_doctor_dynamic_default_profile_success(self):
        self.prepare_healthy_doctor()
        result = self.run_script('doctor.sh')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('0 failed check(s)', result.stdout)
        self.assertIn('PASS Openship API health', result.stdout)
        self.assertIn('PASS Pocket ID health', result.stdout)
        self.assertIn('PASS Valkey 9 authenticated PONG', result.stdout)
        self.assertIn('PASS Beszel health', result.stdout)
        self.assertNotIn('CLI Backup timer', result.stdout)

    def test_doctor_detects_stopped_caddy_and_dead_ips(self):
        self.prepare_healthy_doctor('caddy,arcane,garage,beszel-agent')
        stopped = self.run_script('doctor.sh', MOCK_INSPECT_RUNNING='false', MOCK_REACTION_EXIT='1', MOCK_FAIL2BAN_EXIT='1')
        self.assertNotEqual(stopped.returncode, 0)
        self.assertIn('FAIL Caddy reverse proxy running', stopped.stdout)
        self.assertIn('FAIL Beszel host agent running', stopped.stdout)
        self.assertIn('FAIL Intrusion prevention', stopped.stdout)
        self.assertIn('PASS Garage UI health', stopped.stdout)

    def test_doctor_skips_disabled_modules(self):
        self.prepare_healthy_doctor('openship,monitoring')
        result = self.run_script('doctor.sh')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS Openship API health', result.stdout)
        self.assertNotIn('Stalwart', result.stdout)
        self.assertNotIn('Valkey', result.stdout)

    def test_doctor_aggregates_http_auth_and_service_errors(self):
        self.prepare_healthy_doctor()
        result = self.run_script('doctor.sh', MOCK_HTTP='503', MOCK_VALKEY='NOAUTH', MOCK_DOCKER_EXIT='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL WhoDB HTTP health (HTTP 503;', result.stdout)
        self.assertIn('FAIL Openship API health (HTTP 503;', result.stdout)
        self.assertIn('FAIL Valkey 9 authentication', result.stdout)
        self.assertIn('Diagnostics finished:', result.stdout)

    def test_doctor_transport_timeout_is_failure_even_with_200_text(self):
        self.prepare_healthy_doctor()
        result = self.run_script('doctor.sh', MOCK_CURL_EXIT='28')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL WhoDB', result.stdout)


if __name__ == '__main__':
    unittest.main()
