"""Isolated tests for CLI service operations (DB creation, RustFS bucket, dynamic doctor)."""

import io
import contextlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import actions  # noqa: E402


class ServiceActionsTests(unittest.TestCase):
    def test_create_project_db_rejects_unprivileged_and_bad_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(actions.os, 'geteuid', return_value=1000):
                with self.assertRaises(PermissionError):
                    actions.create_project_database('shop', repo_root=Path(tmp))
            with patch.object(actions.os, 'geteuid', return_value=0):
                with self.assertRaises(ValueError):
                    actions.create_project_database('a;DROP', repo_root=Path(tmp))

    def test_create_project_db_rolls_back_role_on_db_create_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def fake_run(cmd, **kwargs):
                sql = kwargs.get('input') or ' '.join(cmd)
                calls.append(sql)
                if 'pg_roles' in sql:
                    return subprocess.CompletedProcess(cmd, 0, '0\n', '')
                if 'CREATE ROLE' in sql:
                    self.assertTrue((root / 'credentials/shop.env').is_file())
                    return subprocess.CompletedProcess(cmd, 0, '', '')
                if 'CREATE DATABASE' in sql:
                    return subprocess.CompletedProcess(cmd, 1, '', 'boom')
                if 'DROP ROLE' in sql:
                    return subprocess.CompletedProcess(cmd, 0, '', '')
                return subprocess.CompletedProcess(cmd, 0, 'data-postgres\n', '')

            with patch.object(actions.os, 'geteuid', return_value=0), \
                 patch.object(actions, 'run_cmd', return_value=subprocess.CompletedProcess([], 0, 'data-postgres\n', '')), \
                 patch.object(actions.subprocess, 'run', side_effect=fake_run):
                with self.assertRaises(RuntimeError):
                    actions.create_project_database('shop', repo_root=root)

            self.assertFalse((root / 'credentials/shop.env').exists())
            self.assertTrue(any('DROP ROLE "shop_user"' in c for c in calls))

    def test_create_s3_bucket_uses_rustfs_rc(self):
        with patch.object(actions.os, 'geteuid', return_value=0), \
             patch.object(actions, 'run_cmd') as mrun:
            mrun.side_effect = [
                subprocess.CompletedProcess([], 0, 'data-rustfs\n', ''),
                subprocess.CompletedProcess([], 0, '', ''),
            ]
            actions.create_s3_bucket('media-files')
            second_cmd = mrun.call_args_list[1].args[0]
            self.assertIn('data-rustfs', second_cmd)
            self.assertIn('rc alias set', ' '.join(second_cmd))

    def test_doctor_dynamic_checks_and_kernel_docker_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text('COMPOSE_PROFILES=openship,sso,valkey\n', encoding='utf-8')

            def fake_sub(cmd, **kwargs):
                joined = ' '.join(cmd)
                if cmd[0] == 'ufw':
                    return subprocess.CompletedProcess(cmd, 0, 'Status: active\n', '')
                if cmd[0] == 'iptables':
                    return subprocess.CompletedProcess(cmd, 0, '-N DOCKER-USER\n-A DOCKER-USER -j DROP\n', '')
                if cmd[0] == 'curl':
                    return subprocess.CompletedProcess(cmd, 0, '200', '')
                if 'valkey-cli ping' in joined:
                    return subprocess.CompletedProcess(cmd, 0, 'PONG\n', '')
                return subprocess.CompletedProcess(cmd, 0, 'ok\n', '')

            buf = io.StringIO()
            with patch.object(actions.os, 'geteuid', return_value=0), \
                 patch.object(actions.shutil, 'which', return_value='/usr/sbin/iptables'), \
                 patch.object(actions.subprocess, 'run', side_effect=fake_sub), \
                 contextlib.redirect_stdout(buf):
                rc = actions.run_doctor(root)
            self.assertEqual(rc, 0, buf.getvalue())
            out = buf.getvalue()
            self.assertIn('Kernel DOCKER-USER chain active', out)
            self.assertIn('Openship API', out)
            self.assertIn('Valkey 9 PONG', out)
            self.assertNotIn('Stalwart', out)


if __name__ == '__main__':
    unittest.main()
