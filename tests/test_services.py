"""Isolated tests for v5.0 CLI operations: Caddy Compose, engine-aware doctor & access card."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import actions, agents, engines, i18n, state


class ServiceActionsV5Tests(unittest.TestCase):
    def test_compose_up_and_down_target_caddy_without_remove_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(root, {"role": "web", "deploy_engine": "caddy", "web_enabled": True})
            (root / ".env").write_text("DEPLOY_ENGINE=caddy\nCOMPOSE_PROFILES=caddy\n", encoding="utf-8")

            seen = []
            with patch.object(actions, "run_cmd", side_effect=lambda cmd, **_kw: seen.append(cmd)), \
                 patch.object(actions.shutil, "which", return_value="/usr/bin/docker"):
                actions.compose_up(root, root, wait=True)
                actions.compose_down(root, root)

            self.assertEqual(len(seen), 2)
            self.assertIn("caddy", seen[0])
            self.assertNotIn("--remove-orphans", seen[0])
            self.assertNotIn("--build", seen[0])
            self.assertEqual(seen[1][-2:], ["stop", "caddy"])

            # Non-caddy engine -> compose_up is a clean no-op
            state.save_server_state(root, {"role": "web", "deploy_engine": "openship", "web_enabled": True})
            (root / ".env").write_text("DEPLOY_ENGINE=openship\nCOMPOSE_PROFILES=\n", encoding="utf-8")
            with patch.object(actions, "run_cmd") as mrun:
                actions.compose_up(root, root)
                mrun.assert_not_called()

    def test_doctor_openship_uses_root_json_status_and_dynamic_ports_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ohome = root / "openship-home"
            (ohome / "bin").mkdir(parents=True)
            fake_bin = ohome / "bin" / "openship"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_bin.chmod(0o755)
            (ohome / "ports.json").write_text(json.dumps({"api": 4111, "dashboard": 3111}), encoding="utf-8")
            state.save_server_state(root, {"role": "web", "deploy_engine": "openship", "web_enabled": True})

            seen_cmds = []

            def fake_sub(cmd, **kwargs):
                seen_cmds.append((cmd, kwargs.get("env") or {}))
                if cmd[0] == "ufw":
                    return subprocess.CompletedProcess(cmd, 0, "Status: active\n", "")
                if cmd[0] == "iptables":
                    return subprocess.CompletedProcess(cmd, 0, "-N DOCKER-USER\n-A DOCKER-USER -j DROP\n", "")
                if cmd[0] == str(fake_bin):
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"reachable": True}), "")
                return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

            buf = io.StringIO()
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(actions.os, "geteuid", return_value=0), \
                 patch.object(actions.shutil, "which", return_value="/usr/sbin/iptables"), \
                 patch.object(actions.subprocess, "run", side_effect=fake_sub), \
                 contextlib.redirect_stdout(buf):
                rc = actions.run_doctor(root, root)

            self.assertEqual(rc, 0, buf.getvalue())
            # Must call root-level `--json status` (NEVER `status --json`) with canonical HOME=/root
            os_call = next((c, e) for c, e in seen_cmds if c[0] == str(fake_bin))
            self.assertEqual(os_call[0], [str(fake_bin), "--json", "status"])
            self.assertEqual(os_call[1].get("HOME"), "/root")
            self.assertEqual(os_call[1].get("OPENSHIP_HOME"), str(ohome))
            # Openship does NOT check Caddy's edge-proxy network
            self.assertFalse(any("edge-proxy" in c for c, _ in seen_cmds))

            # Unreachable status MUST fail (never silently pass via loopback fallback)
            def fake_unreachable(cmd, **kwargs):
                if cmd[0] == str(fake_bin):
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"reachable": False}), "")
                return fake_sub(cmd, **kwargs)

            buf_bad = io.StringIO()
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(actions.os, "geteuid", return_value=0), \
                 patch.object(actions.shutil, "which", return_value="/usr/sbin/iptables"), \
                 patch.object(actions.subprocess, "run", side_effect=fake_unreachable), \
                 contextlib.redirect_stdout(buf_bad), \
                 contextlib.redirect_stderr(buf_bad):
                rc_bad = actions.run_doctor(root, root)
            self.assertEqual(rc_bad, 1)
            self.assertIn("unreachable", buf_bad.getvalue())

            # When openship binary is absent -> loopback HTTP fallback uses dynamic ports.json (4111 / 3111)
            urls_probed = []

            def fake_absent(cmd, **kwargs):
                if cmd[0] == "curl":
                    urls_probed.append(cmd[-1])
                    return subprocess.CompletedProcess(cmd, 0, "200", "")
                return fake_sub(cmd, **kwargs)

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_find_openship_bin", return_value=None), \
                 patch.object(actions.os, "geteuid", return_value=0), \
                 patch.object(actions.shutil, "which", return_value="/usr/sbin/iptables"), \
                 patch.object(actions.subprocess, "run", side_effect=fake_absent), \
                 contextlib.redirect_stdout(io.StringIO()):
                rc_fb = actions.run_doctor(root, root)
            self.assertEqual(rc_fb, 0)
            self.assertIn("http://127.0.0.1:4111/api/health", urls_probed)
            self.assertIn("http://127.0.0.1:3111/login", urls_probed)

    def test_doctor_security_only_and_caddy_external_firewall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state.save_server_state(root, {"role": "security", "web_enabled": False, "agents_enabled": False})

            def fake_f2b(cmd, **kwargs):
                if cmd[0] == "ufw":
                    return subprocess.CompletedProcess(cmd, 0, "Status: active\n", "")
                if cmd[0] == "iptables":
                    return subprocess.CompletedProcess(cmd, 0, "-N DOCKER-USER\n-A DOCKER-USER -j DROP\n", "")
                if cmd[:2] == ["systemctl", "is-active"] and cmd[-1] in ("crowdsec", "crowdsec-firewall-bouncer", "reaction"):
                    return subprocess.CompletedProcess(cmd, 3, "", "")
                if cmd[0] == "fail2ban-client":
                    return subprocess.CompletedProcess(cmd, 0, "Status for the jail: sshd\n", "")
                return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

            buf = io.StringIO()
            with patch.object(actions.os, "geteuid", return_value=0), \
                 patch.object(actions.shutil, "which", return_value="/usr/bin/fail2ban-client"), \
                 patch.object(actions.subprocess, "run", side_effect=fake_f2b), \
                 contextlib.redirect_stdout(buf):
                rc = actions.run_doctor(root, root)
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertNotIn("Docker daemon", buf.getvalue())
            self.assertIn("Fail2Ban sshd jail active", buf.getvalue())

            # Russian doctor output is fully localized and reports live SSH hardening status
            def fake_ru_doc(cmd, **kwargs):
                if cmd[:2] == ["sshd", "-T"]:
                    return subprocess.CompletedProcess(cmd, 0, "port 2222\npermitrootlogin no\npasswordauthentication no\n", "")
                return fake_f2b(cmd, **kwargs)

            buf_ru = io.StringIO()
            i18n.set_lang("ru")
            try:
                with patch.object(actions.os, "geteuid", return_value=0), \
                     patch.object(actions.shutil, "which", return_value="/usr/sbin/sshd"), \
                     patch.object(actions.subprocess, "run", side_effect=fake_ru_doc), \
                     contextlib.redirect_stdout(buf_ru):
                    rc_ru = actions.run_doctor(root, root)
            finally:
                i18n.set_lang("en")
            self.assertEqual(rc_ru, 0, buf_ru.getvalue())
            self.assertIn("Фаервол (UFW) включён", buf_ru.getvalue())
            self.assertIn("Вход по SSH для root закрыт", buf_ru.getvalue())
            self.assertIn("Вход по SSH только по ключу (порт 2222)", buf_ru.getvalue())
            self.assertIn("Проверка завершена: всё работает без ошибок.", buf_ru.getvalue())

            # Caddy + external firewall checks edge-proxy & server-caddy, skips UFW
            state.save_server_state(root, {"role": "web", "deploy_engine": "caddy", "firewall_mode": "external", "web_enabled": True})
            (root / ".env").write_text("DEPLOY_ENGINE=caddy\nCOMPOSE_PROFILES=caddy\n", encoding="utf-8")

            caddy_cmds = []

            def fake_caddy(cmd, **kwargs):
                caddy_cmds.append(cmd)
                if cmd[:2] == ["docker", "inspect"] and "server-caddy" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "true\n", "")
                return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

            buf2 = io.StringIO()
            with patch.object(actions.os, "geteuid", return_value=0), \
                 patch.object(actions.subprocess, "run", side_effect=fake_caddy), \
                 contextlib.redirect_stdout(buf2):
                rc2 = actions.run_doctor(root, root)
            self.assertEqual(rc2, 0, buf2.getvalue())
            self.assertIn("External firewall mode", buf2.getvalue())
            self.assertIn("Caddy container running", buf2.getvalue())
            self.assertTrue(any("edge-proxy" in c for c in caddy_cmds))

    def test_access_card_renders_openship_url_and_saved_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state.save_server_state(root, {
                "role": "full", "deploy_engine": "openship", "web_enabled": True,
                "agents_enabled": True, "ai_tools": ["paseo", "tinyasr"], "user": "alice",
                "ssh_port": 2222, "ssh_auth_mode": "key",
            })
            (root / ".env").write_text("DEPLOY_ENGINE=openship\nSERVER_DOMAIN=server.demo.example\n", encoding="utf-8")
            state.save_openship_credentials(root, "admin@demo.example", "ABCDE-12345-FGHIJ-67890")

            captured = {}
            with patch.object(actions.ui, "note_box", side_effect=lambda title, lines: captured.update(title=title, lines=lines)), \
                 patch.object(actions, "detect_public_ipv4", return_value="185.216.202.167"), \
                 patch.object(agents, "detect_installed_tools", return_value=[]):
                actions.show_access_card(root, root)
            body = "\n".join(captured["lines"])
            self.assertIn("ssh -p 2222 alice@185.216.202.167", body)
            self.assertIn("https://server.demo.example", body)
            self.assertIn("admin@demo.example", body)
            self.assertIn("ABCDE-12345-FGHIJ-67890", body)
            self.assertIn("paseo daemon pair --relay", body)
            self.assertIn("127.0.0.1:8765/v1", body)


if __name__ == "__main__":
    unittest.main()
