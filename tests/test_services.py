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

    def test_doctor_passes_on_security_only_server_without_docker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'state.json').write_text('{"role":"security","web_enabled":false,"agents_enabled":false}\n', encoding='utf-8')

            def fake_sub(cmd, **kwargs):
                if cmd[0] == 'ufw':
                    return subprocess.CompletedProcess(cmd, 0, 'Status: active\n', '')
                if cmd[0] == 'iptables':
                    return subprocess.CompletedProcess(cmd, 0, '-N DOCKER-USER\n-A DOCKER-USER -j DROP\n', '')
                return subprocess.CompletedProcess(cmd, 0, 'ok\n', '')

            buf = io.StringIO()
            with patch.object(actions.os, 'geteuid', return_value=0), \
                 patch.object(actions.shutil, 'which', return_value='/usr/sbin/iptables'), \
                 patch.object(actions.subprocess, 'run', side_effect=fake_sub), \
                 contextlib.redirect_stdout(buf):
                rc = actions.run_doctor(root, root)
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertNotIn('Docker daemon', buf.getvalue())

            # Doctor passes when only Fail2Ban is active (CrowdSec & legacy Reaction inactive)
            def fake_f2b(cmd, **kwargs):
                if cmd[0] == 'ufw':
                    return subprocess.CompletedProcess(cmd, 0, 'Status: active\n', '')
                if cmd[0] == 'iptables':
                    return subprocess.CompletedProcess(cmd, 0, '-N DOCKER-USER\n-A DOCKER-USER -j DROP\n', '')
                if cmd[:2] == ['systemctl', 'is-active'] and cmd[-1] in ('crowdsec', 'crowdsec-firewall-bouncer', 'reaction'):
                    return subprocess.CompletedProcess(cmd, 3, '', '')
                if cmd[0] == 'fail2ban-client':
                    return subprocess.CompletedProcess(cmd, 0, 'Status for the jail: sshd\n', '')
                return subprocess.CompletedProcess(cmd, 0, 'ok\n', '')

            buf2 = io.StringIO()
            with patch.object(actions.os, 'geteuid', return_value=0), \
                 patch.object(actions.shutil, 'which', return_value='/usr/bin/fail2ban-client'), \
                 patch.object(actions.subprocess, 'run', side_effect=fake_f2b), \
                 contextlib.redirect_stdout(buf2):
                rc2 = actions.run_doctor(root, root)
            self.assertEqual(rc2, 0, buf2.getvalue())
            self.assertIn('Fail2Ban sshd jail active', buf2.getvalue())

    def test_toggle_modules_prompts_domain_strips_mail_on_temp_and_updates_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env.example').write_text((ROOT / '.env.example').read_text(), encoding='utf-8')
            (root / 'state.json').write_text('{"role":"agents","web_enabled":false,"agents_enabled":true}\n', encoding='utf-8')

            with patch.object(actions, 'require_root', return_value=True), \
                 patch.object(actions.ui, 'multiselect', return_value=['openship', 'mail']), \
                 patch.object(actions, 'prompt_domain_choice', return_value='1-2-3-4.sslip.io') as m_dom, \
                 patch.object(actions, 'run_cmd'), \
                 patch.object(actions, 'compose_up'), \
                 patch.object(actions, 'show_access_card'):
                actions.action_toggle_modules(root, root)
                m_dom.assert_called_once()
            env_text = (root / '.env').read_text(encoding='utf-8')
            self.assertIn('SERVER_DOMAIN=1-2-3-4.sslip.io', env_text)
            self.assertNotIn('mail', env_text.split('COMPOSE_PROFILES=')[1].splitlines()[0])
            st = __import__('json').loads((root / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(st['role'], 'full')

            # Disabling all modules calls compose_down (no -v volume wipe) and returns role -> agents
            with patch.object(actions, 'require_root', return_value=True), \
                 patch.object(actions.ui, 'multiselect', return_value=[]), \
                 patch.object(actions, 'run_cmd'), \
                 patch.object(actions, 'compose_down') as m_down, \
                 patch.object(actions, 'show_access_card'):
                actions.action_toggle_modules(root, root)
                m_down.assert_called_once()
            st2 = __import__('json').loads((root / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(st2['role'], 'agents')

    def test_doctor_supports_caddy_dokploy_external_firewall_and_granular_monitoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'state.json').write_text(
                '{"role":"web","deploy_engine":"caddy","firewall_mode":"external","web_enabled":true}\n',
                encoding='utf-8',
            )
            (root / '.env').write_text('DEPLOY_ENGINE=caddy\nCOMPOSE_PROFILES=caddy,beszel\n', encoding='utf-8')

            def fake_sub(cmd, **kwargs):
                if cmd[:2] == ['docker', 'inspect'] and 'server-caddy' in cmd:
                    return subprocess.CompletedProcess(cmd, 0, 'true\n', '')
                if cmd[0] == 'curl':
                    return subprocess.CompletedProcess(cmd, 0, '200', '')
                return subprocess.CompletedProcess(cmd, 0, 'ok\n', '')

            buf = io.StringIO()
            with patch.object(actions.os, 'geteuid', return_value=0), \
                 patch.object(actions.subprocess, 'run', side_effect=fake_sub), \
                 contextlib.redirect_stdout(buf):
                rc = actions.run_doctor(root, root)
            self.assertEqual(rc, 0, buf.getvalue())
            out = buf.getvalue()
            self.assertIn('External firewall mode', out)
            self.assertIn('Caddy container running', out)
            self.assertIn('Beszel', out)
            self.assertNotIn('Dozzle', out)


if __name__ == '__main__':
    unittest.main()
