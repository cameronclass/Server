"""Unit tests for strictly opt-in Tailscale Serve manager (cli/tailscale.py)."""

from __future__ import annotations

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

from cli import state, tailscale


class TailscaleServeTests(unittest.TestCase):
    def test_default_disabled_makes_zero_subprocess_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {"role": "web", "deploy_engine": "openship"})
            with patch.object(tailscale.subprocess, "run") as mrun:
                self.assertEqual(tailscale.format_active_serve_urls(d), [])
                self.assertEqual(tailscale.check_tailscale_serve_doctor(d), 0)
                tailscale.teardown_serve_for_ids(d, ["t3code"])
                mrun.assert_not_called()

    def test_list_serve_targets_uses_dynamic_openship_ports_and_excludes_legacy_stacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ohome = d / "openship"
            ohome.mkdir()
            (ohome / "ports.json").write_text(json.dumps({"api": 4200, "dashboard": 3201}), encoding="utf-8")
            state.save_server_state(d, {"role": "full", "deploy_engine": "openship", "ai_tools": ["orca", "paseo", "cloudcli", "t3code", "happy", "tinyasr"]})
            (d / ".env").write_text("DEPLOY_ENGINE=openship\nCOMPOSE_PROFILES=whodb,beszel,wg-easy\n", encoding="utf-8")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(tailscale, "detect_installed_tools", return_value=[]):
                targets = tailscale.list_serve_targets(d)
            by_id = {str(t["id"]): int(t["port"]) for t in targets}
            self.assertEqual(by_id, {"openship": 3201, "orca": 6768, "paseo": 6767, "cloudcli": 3080, "t3code": 3773})
            self.assertNotIn("tinyasr", by_id)
            for legacy in ("whodb", "beszel", "dozzle", "cup", "wg-easy"):
                self.assertNotIn(legacy, by_id)

    def test_enable_validates_port_443_backend_and_cert_domains(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with self.assertRaises(ValueError):
                tailscale.enable_serve_target(d, "openship", 443)

            with patch.object(tailscale, "get_tailscale_status", return_value={
                "installed": True, "running": False, "dns_name": "", "cert_domains": [], "ipv4": "", "error": "",
            }):
                with self.assertRaises(RuntimeError):
                    tailscale.enable_serve_target(d, "t3code", 3773)

            with patch.object(tailscale, "get_tailscale_status", return_value={
                "installed": True, "running": True, "dns_name": "vps.tail123.ts.net", "cert_domains": [], "ipv4": "100.64.0.1", "error": "",
            }):
                with self.assertRaises(RuntimeError) as ctx:
                    tailscale.enable_serve_target(d, "t3code", 3773)
                self.assertIn("login.tailscale.com/admin/dns", str(ctx.exception))

    def test_enable_and_disable_use_port_scoped_commands_never_funnel_or_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            status_ok = {
                "installed": True,
                "running": True,
                "dns_name": "vps.tail123.ts.net",
                "cert_domains": ["vps.tail123.ts.net"],
                "ipv4": "100.64.0.1",
                "error": "",
            }
            calls = []
            with patch.object(tailscale, "get_tailscale_status", return_value=status_ok), \
                 patch.object(tailscale, "_run_ts", side_effect=lambda a, **_k: (calls.append(a), subprocess.CompletedProcess(a, 0, "", ""))[1]):
                url = tailscale.enable_serve_target(d, "t3code", 3773)

            self.assertEqual(url, "https://vps.tail123.ts.net:3773")
            self.assertEqual(calls[0], ["serve", "--bg", "--https=3773", "http://127.0.0.1:3773"])
            self.assertNotIn("funnel", " ".join(calls[0]))
            self.assertEqual(state.get_security_settings(d)["tailscale_serve"], [{"id": "t3code", "port": 3773}])

            off_calls = []
            with patch.object(tailscale.shutil, "which", return_value="/usr/bin/tailscale"), \
                 patch.object(tailscale, "_run_ts", side_effect=lambda a, **_k: (off_calls.append(a), subprocess.CompletedProcess(a, 0, "", ""))[1]):
                ok = tailscale.disable_serve_target(d, target_id="t3code", port=3773)
            self.assertTrue(ok)
            self.assertEqual(off_calls, [["serve", "--https=3773", "off"]])
            self.assertEqual(state.get_security_settings(d)["tailscale_serve"], [])

    def test_teardown_warns_and_prunes_state_when_tailscale_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {"role": "agents", "tailscale_serve": [{"id": "t3code", "port": 3773}]})
            with patch.object(tailscale.shutil, "which", return_value=None):
                tailscale.teardown_serve_for_ids(d, ["t3code"])
            self.assertEqual(state.get_security_settings(d)["tailscale_serve"], [])

    def test_doctor_detects_missing_route_and_rejects_funnel(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {"role": "agents", "tailscale_serve": [{"id": "t3code", "port": 3773}]})

            ok_json = json.dumps({"TCP": {"3773": {"HTTPS": True}}, "AllowFunnel": {"vps.tail123.ts.net:3773": False}})
            with patch.object(tailscale.shutil, "which", return_value="/usr/bin/tailscale"), \
                 patch.object(tailscale, "_run_ts", return_value=subprocess.CompletedProcess([], 0, ok_json, "")):
                self.assertEqual(tailscale.check_tailscale_serve_doctor(d), 0)

            funnel_json = json.dumps({"TCP": {"3773": {"HTTPS": True}}, "AllowFunnel": {"vps.tail123.ts.net:3773": True}})
            with patch.object(tailscale.shutil, "which", return_value="/usr/bin/tailscale"), \
                 patch.object(tailscale, "_run_ts", return_value=subprocess.CompletedProcess([], 0, funnel_json, "")):
                self.assertEqual(tailscale.check_tailscale_serve_doctor(d), 1)

            missing_json = json.dumps({"TCP": {}, "Web": {}})
            with patch.object(tailscale.shutil, "which", return_value="/usr/bin/tailscale"), \
                 patch.object(tailscale, "_run_ts", return_value=subprocess.CompletedProcess([], 0, missing_json, "")):
                self.assertEqual(tailscale.check_tailscale_serve_doctor(d), 1)


if __name__ == "__main__":
    unittest.main()
