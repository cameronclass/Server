#!/usr/bin/env python3
"""Isolated Docker backup regressions and real PostgreSQL 18 / Valkey 9 recovery drill.
Run: python3 tests/test_backup.py (Docker required; no production volumes used).
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get('TEST_BACKUP_IMAGE', 'server-backup:latest')


def run(*args, **kwargs):
    result = subprocess.run(args, text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {args[:3]}\n{result.stdout}\n{result.stderr}")
    return result


def mock():
    tool = Path(sys.argv[0]).name
    args = sys.argv[1:]
    remote = Path('/mock-remote')
    if tool == 'pg_isready':
        return
    if tool == 'psql':
        print('1000')
    elif tool == 'pg_dumpall':
        print('-- PostgreSQL database cluster dump complete')
    elif tool == 'redis-cli':
        if 'BGSAVE' in args:
            print('Background saving started')
        else:
            print('rdb_bgsave_in_progress:0\nrdb_last_bgsave_status:ok\nrdb_last_save_time:' + str(int(time.time())))
    elif tool == 'curl':
        with (remote / 'notifications').open('a') as output:
            output.write(' '.join(args) + '\n')
    elif tool == 'scp':
        (remote / 'ssh').mkdir(exist_ok=True)
        for name in args[-3:-1]:
            shutil.copy(name, remote / 'ssh')
    elif tool == 'ssh':
        command = args[-1].replace('/srv/backups/server', '/mock-remote/ssh')
        subprocess.run(['sh', '-c', command], check=True)
    elif tool == 'aws':
        endpoint = args[args.index('--endpoint-url') + 1]
        operation = args[args.index('--endpoint-url') + 2:]
        if endpoint == 'http://rustfs:9000':
            if operation[:2] == ['s3', 'ls']:
                print('Total Size: 1000' if '--summarize' in operation else '2026-10-06 00:00:00 backups\n2026-10-06 00:00:00 application')
            elif operation[:2] == ['s3', 'sync']:
                destination = Path(operation[3]); destination.mkdir(parents=True, exist_ok=True)
                (destination / 'object').write_text('application object')
        else:
            if os.environ.get('FAIL_S3') == '1':
                sys.exit(9)
            destination = remote / 's3'; destination.mkdir(exist_ok=True)
            if operation[:2] == ['s3api', 'head-object']:
                print((destination / operation[operation.index('--key') + 1]).stat().st_size)
            elif operation[:2] == ['s3', 'cp']:
                source, target = operation[2:4]
                if target == '-':
                    sys.stdout.buffer.write((destination / source.rsplit('/', 1)[1]).read_bytes())
                else:
                    shutil.copy(source, destination / target.rsplit('/', 1)[1])
            else:
                raise AssertionError(operation)
    else:
        raise AssertionError(tool)


class BackupTests(unittest.TestCase):
    def test_backup_destinations_and_failures(self):
        script = r'''
set -eu
mkdir -p /mock-bin /mock-remote /backup-config /backups /root/.ssh
for name in pg_isready psql pg_dumpall redis-cli curl aws ssh scp; do ln -s /audit/audit-test.py /mock-bin/$name; done
export PATH=/mock-bin:$PATH
for volume in stalwart_etc stalwart_data valkey_data; do
 mkdir -p /backup-sources/$volume; echo data > /backup-sources/$volume/item
done
echo REDIS0011 > /backup-sources/valkey_data/dump.rdb
echo test=secret > /backup-config/.env
touch /root/.ssh/id_ed25519
age-keygen -o /backups/identity >/dev/null 2>&1
export BACKUP_AGE_RECIPIENT=$(age-keygen -y /backups/identity)
export BACKUP_RUN_ID=2026-12-23_00-00-01
/backup-under-test.sh preflight
STALWART_OFFLINE=1 /backup-under-test.sh snapshot-mail
/backup-under-test.sh
[ -f /backups/s3_bucket_backups_${BACKUP_RUN_ID}.tar.gz.age ]
[ -f /backups/valkey_${BACKUP_RUN_ID}.rdb.age ]
[ -f /backups/config_${BACKUP_RUN_ID}.tar.gz.age ]
[ -f /backups/backup_${BACKUP_RUN_ID}.offsite-ok ]
[ $(find /mock-remote/s3 -type f | wc -l) -eq 14 ]
[ $(find /mock-remote/ssh -type f | wc -l) -eq 14 ]
export BACKUP_RUN_ID=2026-12-23_00-00-02 FAIL_S3=1
STALWART_OFFLINE=1 /backup-under-test.sh snapshot-mail
set +e
/backup-under-test.sh
status=$?
set -e
[ "$status" -eq 2 ]
[ -f /backups/backup_${BACKUP_RUN_ID}.offsite-ok ]
[ -f /mock-remote/ssh/config_${BACKUP_RUN_ID}.tar.gz.age ]
export BACKUP_RUN_ID=2026-12-23_00-00-03 BACKUP_AGE_RECIPIENT=''
if /backup-under-test.sh preflight; then exit 1; fi
grep -q 'Backup FAILED' /mock-remote/notifications
export BACKUP_AGE_RECIPIENT=$(age-keygen -y /backups/identity)
if /backup-under-test.sh snapshot-mail; then exit 1; fi
[ ! -d /backups/.staging-${BACKUP_RUN_ID} ]
echo BACKUP_TESTS_OK
'''
        args = ['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'sh',
                '-v', f'{ROOT / "stack/backup/backup.sh"}:/backup-under-test.sh:ro',
                '-v', f'{Path(__file__).resolve()}:/audit/audit-test.py:ro']
        for key, value in dict(POSTGRES_PASSWORD='dummy', POSTGRES_HOST='postgres', POSTGRES_USER='postgres', POSTGRES_DB='postgres',
                               VALKEY_PASSWORD='dummy', S3_ACCESS_KEY='dummy', S3_SECRET_KEY='dummy',
                               BACKUP_EXTERNAL_S3_BUCKET='external', BACKUP_EXTERNAL_S3_ENDPOINT='https://external.example',
                               BACKUP_EXTERNAL_S3_ACCESS_KEY='dummy', BACKUP_EXTERNAL_S3_SECRET_KEY='dummy',
                               BACKUP_REMOTE_HOST='remote.example', TELEGRAM_BOT_TOKEN='dummy', TELEGRAM_CHAT_ID='dummy').items():
            args += ['-e', f'{key}={value}']
        result = run(*args, IMAGE, '-ec', script)
        self.assertIn('BACKUP_TESTS_OK', result.stdout)

    def test_unsafe_archive_rejected_before_confirmation(self):
        with tempfile.TemporaryDirectory(prefix='server-archive-test-') as folder:
            root = Path(folder)
            mock_bin = root / 'bin'; mock_bin.mkdir()
            lock = mock_bin / 'flock'; lock.write_text('#!/bin/sh\nexit 0\n'); lock.chmod(0o755)
            env = dict(os.environ, PATH=str(mock_bin) + ':' + os.environ['PATH'], SERVER_BACKUP_LOCK_FILE=str(root / 'lock'))
            for path, kind in [('../outside', tarfile.REGTYPE), ('/absolute', tarfile.REGTYPE), ('link', tarfile.SYMTYPE)]:
                archive = root / 'config_test.tar.gz'
                with tarfile.open(archive, 'w:gz') as tar:
                    member = tarfile.TarInfo(path); member.type = kind
                    if kind == tarfile.SYMTYPE: member.linkname = '/etc'
                    tar.addfile(member, io.BytesIO())
                Path(str(archive) + '.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')
                result = subprocess.run(['bash', str(ROOT / 'stack/backup/restore.sh'), str(archive)], input='', env=env, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Unsafe archive member', result.stderr)

    def test_postgres_and_valkey_restore(self):
        env_cfg = dict(os.environ, COMPOSE_PROFILES='postgres,valkey')
        config = json.loads(subprocess.check_output(
            ['docker', 'compose', '--env-file', str(ROOT / '.env.example'), '-f', str(ROOT / 'compose.yml'), 'config', '--format', 'json'],
            env=env_cfg,
        ))
        postgres_image = config['services']['postgres']['image']
        valkey_image = config['services']['valkey']['image']
        prefix = 'audit-recovery-' + uuid.uuid4().hex[:8]
        containers = [prefix + '-pg-source', prefix + '-valkey-source', prefix + '-pg', prefix + '-valkey']
        with tempfile.TemporaryDirectory(prefix='server-recovery-') as tmp:
            tmp = Path(tmp).resolve(); (tmp / 'bin').mkdir()
            flock = tmp / 'bin/flock'
            flock.write_text('#!/usr/bin/env python3\nimport fcntl,sys\nfcntl.flock(int(sys.argv[-1]), fcntl.LOCK_EX|fcntl.LOCK_NB)\n')
            flock.chmod(0o755)
            age = tmp / 'bin/age'
            age.write_text('#!/usr/bin/env python3\nimport subprocess,sys\n' +
                           'sys.exit(subprocess.call(' + repr(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'age', '-v', f'{tmp}:{tmp}', IMAGE]) + ' + sys.argv[1:]))\n')
            age.chmod(0o755)
            run('docker', 'run', '--rm', '--user', f'{os.getuid()}:{os.getgid()}', '--network', 'none', '--entrypoint', 'age-keygen', '-v', f'{tmp}:/fixture', IMAGE, '-o', '/fixture/identity')
            recipient = run('docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'age-keygen', '-v', f'{tmp}:/fixture', IMAGE, '-y', '/fixture/identity').stdout.strip()
            env = dict(os.environ, BACKUP_AGE_IDENTITY=str(tmp / 'identity'), PATH=str(tmp / 'bin') + ':' + os.environ['PATH'], SERVER_BACKUP_LOCK_FILE=str(tmp / 'lock'),
                       RESTORE_POSTGRES_IMAGE=postgres_image, RESTORE_VALKEY_IMAGE=valkey_image, TMPDIR=str(tmp))
            try:
                run('docker', 'run', '-d', '--name', containers[0], '--network', 'none', '-e', 'POSTGRES_PASSWORD=fixture', postgres_image)
                run('docker', 'run', '-d', '--name', containers[1], '--network', 'none', valkey_image)
                for _ in range(60):
                    if subprocess.run(['docker', 'exec', containers[0], 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres'], capture_output=True).returncode == 0:
                        break
                    time.sleep(1)
                run('docker', 'exec', containers[0], 'psql', '-U', 'postgres', '-c', 'CREATE ROLE fixture LOGIN')
                run('docker', 'exec', containers[0], 'createdb', '-U', 'postgres', '-O', 'fixture', 'fixture')
                run('docker', 'exec', containers[0], 'psql', '-U', 'postgres', '-d', 'fixture', '-c', "CREATE TABLE proof (value text); INSERT INTO proof VALUES ('recovered');")
                dump = run('docker', 'exec', containers[0], 'pg_dumpall', '-U', 'postgres').stdout
                pg = tmp / 'pg_all_databases_2026-12-23_00-00-00.sql.gz'; pg.write_bytes(gzip.compress(dump.encode()))
                run('docker', 'exec', containers[1], 'valkey-cli', 'SET', 'proof', 'recovered')
                run('docker', 'exec', containers[1], 'valkey-cli', 'SAVE')
                valkey_rdb = tmp / 'valkey_2026-12-23_00-00-00.rdb'
                run('docker', 'cp', containers[1] + ':/data/dump.rdb', str(valkey_rdb))
                for plain, target in [(pg, containers[2]), (valkey_rdb, containers[3])]:
                    archive = Path(str(plain) + '.age')
                    run('docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'age', '-v', f'{tmp}:/fixture', IMAGE,
                        '-r', recipient, '-o', '/fixture/' + archive.name, '/fixture/' + plain.name)
                    Path(str(archive) + '.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')
                    result = run('bash', str(ROOT / 'stack/backup/restore.sh'), str(archive), target, input='yes\n', env=env)
                    self.assertIn('Restore complete:', result.stdout)
                    inspect = run('docker', 'inspect', '-f', '{{.HostConfig.NetworkMode}} {{json .HostConfig.PortBindings}}', target).stdout
                    self.assertEqual(inspect.strip(), 'none {}')
                value = run('docker', 'exec', containers[2], 'psql', '-U', 'postgres', '-d', 'fixture', '-Atc', 'SELECT value FROM proof').stdout.strip()
                self.assertEqual(value, 'recovered')
                self.assertEqual(run('docker', 'exec', containers[3], 'valkey-cli', 'GET', 'proof').stdout.strip(), 'recovered')
                self.assertIn('yes', run('docker', 'exec', containers[3], 'valkey-cli', 'CONFIG', 'GET', 'appendonly').stdout)
                rejected = subprocess.run(['bash', str(ROOT / 'stack/backup/restore.sh'), str(pg) + '.age', containers[2]], input='yes\n', text=True, capture_output=True, env=env)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn('Target already exists', rejected.stderr)
            finally:
                for container in containers:
                    subprocess.run(['docker', 'rm', '-f', '-v', container], capture_output=True)
                for volume in containers[2:]:
                    subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True)


if __name__ == '__main__':
    if Path(sys.argv[0]).name in ('aws', 'curl', 'pg_dumpall', 'pg_isready', 'psql', 'redis-cli', 'ssh', 'scp'):
        mock()
    else:
        unittest.main()
