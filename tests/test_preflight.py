"""Unit & behavioral tests for brownfield pre-flight, multi-engine switching, and Day-2 security."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import engines, onboard, preflight, security, state


class PreflightEngineSecurityTests(unittest.TestCase):
    def test_hard_blocks_halt_onboard_before_any_mutation(self):
        pf_bad = {
            "os_supported": False,
            "os_id": "alpine:3.19",
            "dpkg_dirty": True,
            "podman_detected": True,
        }
        blocks = preflight.evaluate_hard_blocks(pf_bad)
        self.assertEqual(len(blocks), 3)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_bad), \
                 patch.object(onboard, "run_cmd") as mrun:
                rc = onboard.run_onboard(root, role="security", non_interactive=True)
                self.assertEqual(rc, 1)
                mrun.assert_not_called()

    def test_check_ports_free_and_ssh_complex_config_detection(self):
        ss_sample = (
            'tcp LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=123,fd=6))\n'
            'tcp LISTEN 0 511 [::]:443 [::]:* users:(("caddy",pid=456,fd=7))\n'
            'tcp LISTEN 0 128 127.0.0.1:3000 0.0.0.0:* users:(("node",pid=789,fd=8))\n'
        )
        with patch.object(preflight, "_run_quiet", return_value=subprocess.CompletedProcess([], 0, ss_sample, "")):
            busy = preflight.check_ports_free([80, 443, 8000])
        self.assertEqual(busy, [(80, "nginx"), (443, "caddy")])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "custom.conf"
            sub.write_text("AllowUsers alice bob\n", encoding="utf-8")
            cfg = root / "sshd_config"
            cfg.write_text(f"Include {sub}\nPort 2222\n", encoding="utf-8")
            with patch.object(preflight, "_run_quiet", return_value=subprocess.CompletedProcess([], 0, "port 2222\npermitrootlogin no\npasswordauthentication no\n", "")):
                info = preflight.inspect_ssh_config(cfg)
            self.assertTrue(info["has_match_or_allow"])
            self.assertTrue(info["hardened_externally"])
            self.assertEqual(info["ports"], [2222])

    def test_discover_user_docker_ports_filters_loopback_serverup_and_denylist(self):
        inspect_payload = [
            {
                "Name": "/openship-edge",
                "State": {"Running": True},
                "Config": {"Labels": {"com.docker.compose.project": "serverup"}},
                "HostConfig": {"PortBindings": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]}},
            },
            {
                "Name": "/user-app",
                "State": {"Running": True},
                "Config": {"Labels": {}},
                "HostConfig": {
                    "PortBindings": {
                        "8443/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8443"}],
                        "9000/udp": [{"HostIp": "198.51.100.5", "HostPort": "9000"}],
                        "3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3000"}],
                        "8080/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}],
                        "18789/tcp": [{"HostIp": "0.0.0.0", "HostPort": "18789"}],
                    }
                },
            },
        ]

        def fake_quiet(cmd, timeout=4):
            if cmd[:2] == ["docker", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, "Docker version 27.3.1\n", "")
            if cmd[:2] == ["docker", "info"]:
                return subprocess.CompletedProcess(cmd, 0, "inactive\n", "")
            if cmd[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(cmd, 0, "abc\ndef\n", "")
            if cmd[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, json.dumps(inspect_payload), "")
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with patch.object(preflight.shutil, "which", return_value="/usr/bin/docker"), \
             patch.object(preflight, "_run_quiet", side_effect=fake_quiet):
            ports, engs, swarm, running = preflight.discover_user_docker_ports()

        self.assertEqual(ports, ["198.51.100.5:9000/udp", "8443/tcp"])
        self.assertEqual(engs, ["openship"])
        self.assertFalse(swarm)
        self.assertEqual(running, 2)

    def test_resolve_preflight_interactive_respects_external_firewall_and_extra_ports(self):
        pf = {
            "host_proxies": ["nginx"],
            "detected_engines": [],
            "user_docker_ports": ["8443/tcp"],
            "competing_firewalls": ["firewalld"],
            "ssh": {"has_match_or_allow": True, "hardened_externally": False, "complex_directives": ["match (sshd_config)"]},
            "container_virt": "",
            "disk_free_mb": 20000,
            "running_app_procs": ["node"],
        }
        with patch.object(preflight.ui, "note_box"), \
             patch.object(preflight.ui, "select", side_effect=["external", "stop"]), \
             patch.object(preflight.ui, "confirm", side_effect=[True, True]):
            dec = preflight.resolve_preflight_interactive(pf)
        self.assertEqual(dec["firewall_mode"], "external")
        self.assertEqual(dec["stop_host_proxies"], ["nginx"])
        self.assertTrue(dec["keep_ssh_config"])
        self.assertEqual(dec["earlyoom_avoid_extra"], "node")
        self.assertFalse(dec["abort"])

    def test_shift_coolify_ports_and_engine_switch_rollback_on_busy_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            (root / ".env").write_text(
                "DEPLOY_ENGINE=openship\nCOMPOSE_PROFILES=openship,sso,whodb,cup\nCUP_PORT=8000\nWHODB_PORT=8080\n",
                encoding="utf-8",
            )
            state.save_server_state(root, {"role": "web", "deploy_engine": "openship", "web_enabled": True})

            with patch.object(engines, "_compose_cmd") as mcomp:
                changes = engines.shift_coolify_colliding_ports(root, root)
            self.assertEqual(len(changes), 2)
            env_after = state.read_env(root / ".env")
            self.assertEqual(env_after["CUP_PORT"], "8004")
            self.assertEqual(env_after["WHODB_PORT"], "8084")
            mcomp.assert_called_once()

            # Busy port 80 triggers rollback: state.json & .env restored, old engine restarted
            orig_state = (root / "state.json").read_text(encoding="utf-8")
            orig_env = (root / ".env").read_text(encoding="utf-8")
            restarted = []
            with patch.object(engines, "detect_ram_mb", return_value=4096), \
                 patch.object(engines, "stop_engine_runtime") as mstop, \
                 patch.object(engines, "check_ports_free", return_value=[(80, "nginx")]), \
                 patch.object(engines, "_run"), \
                 patch.object(engines, "start_engine_runtime", side_effect=lambda _r, _d, eng, **_k: restarted.append(eng)):
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(root, root, "caddy", interactive=False)
            mstop.assert_called_once_with(root, root, "openship")
            self.assertEqual(restarted, ["openship"])
            self.assertEqual((root / "state.json").read_text(encoding="utf-8"), orig_state)
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), orig_env)

    def test_switch_engine_dokploy_aborts_on_unrelated_swarm_and_coolify_syncs_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(root, {"role": "web", "deploy_engine": "openship", "web_enabled": True})

            with patch.object(engines, "detect_ram_mb", return_value=4096), \
                 patch.object(engines, "discover_user_docker_ports", return_value=([], [], True, 1)), \
                 patch.object(engines, "stop_engine_runtime") as mstop:
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(root, root, "dokploy", interactive=False)
                mstop.assert_not_called()

            # Happy switch to Coolify invokes coolify-start, coolify-ssh-sync, and post-start harden.sh
            ran = []
            with patch.object(engines, "detect_ram_mb", return_value=8192), \
                 patch.object(engines, "get_server_user", return_value=""), \
                 patch.object(engines, "shift_coolify_colliding_ports", return_value=[]), \
                 patch.object(engines, "stop_engine_runtime"), \
                 patch.object(engines, "check_ports_free", return_value=[]), \
                 patch.object(engines, "_compose_cmd"), \
                 patch.object(engines, "_run", side_effect=lambda cmd, **_kw: ran.append(cmd)), \
                 patch.object(engines, "teardown_serve_for_ids") as m_ts:
                engines.switch_engine(root, root, "coolify", interactive=False)
            joined = [" ".join(c) for c in ran]
            self.assertTrue(any("coolify-start" in c for c in joined))
            self.assertTrue(any("coolify-ssh-sync 22" in c for c in joined))
            self.assertGreaterEqual(sum("system/harden.sh" in c for c in joined), 2)
            self.assertEqual(state.get_deploy_engine(root), "coolify")
            m_ts.assert_called_once_with(root, ["openship"], user="")

            # Legacy .env-only host rollback removes newly created state.json on switch failure
            legacy = Path(tmp) / "legacy"
            legacy.mkdir()
            (legacy / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            (legacy / ".env").write_text("COMPOSE_PROFILES=openship,whodb\nCUP_PORT=8000\nWHODB_PORT=8080\n", encoding="utf-8")
            with patch.object(engines, "detect_ram_mb", return_value=8192), \
                 patch.object(engines, "stop_engine_runtime"), \
                 patch.object(engines, "check_ports_free", return_value=[(80, "busy")]), \
                 patch.object(engines, "_compose_cmd"), \
                 patch.object(engines, "_run"), \
                 patch.object(engines, "start_engine_runtime"):
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(legacy, legacy, "coolify", interactive=False)
            self.assertFalse((legacy / "state.json").exists())
            self.assertEqual(state.read_env(legacy / ".env")["CUP_PORT"], "8000")

    def test_temp_panel_window_sets_and_expires_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysd = root / "systemd"
            sysd.mkdir()
            state.save_server_state(root, {"role": "web", "deploy_engine": "dokploy"})
            calls = []
            with patch.dict("os.environ", {"SSH_CONNECTION": "198.51.100.7 51234 203.0.113.1 22"}), \
                 patch.object(engines, "_run", side_effect=lambda cmd, **_kw: calls.append(cmd)):
                until = engines.enable_temp_panel_window(root, root, minutes=20, systemd_dir=sysd)
            sec = state.get_security_settings(root)
            self.assertTrue(sec["panel_expose_active"])
            self.assertEqual(sec["panel_expose_until_utc"], until)
            self.assertEqual(sec["panel_expose_src_ip"], "198.51.100.7")
            self.assertTrue((sysd / "serverup-panel-close.service").is_file())
            self.assertTrue((sysd / "serverup-panel-close.timer").is_file())
            self.assertIn("Persistent=true", (sysd / "serverup-panel-close.timer").read_text(encoding="utf-8"))
            self.assertTrue(any(c[:3] == ["systemctl", "enable", "--now"] for c in calls))

            # Timer scheduling failure rolls back state & removes unit files
            def fail_timer(cmd, **kw):
                if cmd[:2] == ["systemctl", "enable"]:
                    raise RuntimeError("systemd unavailable")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.dict("os.environ", {"SSH_CONNECTION": "198.51.100.7 51234 203.0.113.1 22"}), \
                 patch.object(engines, "_run", side_effect=fail_timer):
                with self.assertRaises(RuntimeError):
                    engines.enable_temp_panel_window(root, root, minutes=20, systemd_dir=sysd)
            self.assertFalse(state.get_security_settings(root)["panel_expose_active"])
            self.assertFalse((sysd / "serverup-panel-close.timer").exists())

            # Expired timestamp evaluates to inactive
            past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            st = state.load_server_state(root)
            st["panel_expose_until_utc"] = past
            state.save_server_state(root, st)
            self.assertFalse(state.get_security_settings(root)["panel_expose_active"])

    def test_day2_security_ips_reconciliation_ssh_port_and_motd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state.save_server_state(root, {
                "role": "security",
                "user": "alice",
                "ips_engine": "fail2ban",
                "ssh_port": 2222,
                "ssh_auth_mode": "tailscale",
                "ssh_tailscale_only": True,
                "motd_enabled": True,
            })

            # 1) CrowdSec fails to activate -> reconciled back to fail2ban in state.json
            with patch.object(security, "run_cmd"), \
                 patch.object(security, "_unit_active", return_value=False):
                actual = security.switch_ips_engine(root, root, "crowdsec", user="alice")
            self.assertEqual(actual, "fail2ban")
            self.assertEqual(state.get_security_settings(root)["ips_engine"], "fail2ban")

            # 2) Safe SSH port change passes --tailscale-only and retires old port via SERVERUP_RETIRED_SSH_PORT
            seen = []
            def fake_run(cmd, **kw):
                seen.append((cmd, kw.get("env") or {}))
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.object(security, "run_cmd", side_effect=fake_run), \
                 patch.object(security, "_detect_tailscale_ipv4", return_value="100.64.0.5"), \
                 patch.object(security.ui, "note_box"), \
                 patch.object(security.ui, "pause"):
                ok = security.change_ssh_port_safe(root, root, 2299, user="alice")
            self.assertTrue(ok)
            self.assertTrue(any("stage-port" in c and "--tailscale-only" in c for c, _ in seen))
            self.assertTrue(any("verify-recent" in c and "--port" in c and "2299" in c for c, _ in seen))
            self.assertTrue(any("harden" in c and "--port" in c and "2299" in c and "--tailscale-only" in c for c, _ in seen))
            self.assertTrue(any("system/harden.sh" in " ".join(c) and e.get("SERVERUP_RETIRED_SSH_PORT") == "2222" for c, e in seen))
            self.assertEqual(state.get_security_settings(root)["ssh_port"], 2299)

            # 2b) Cancelled SSH port switch calls ssh.sh unstage & retires staged port without touching state.json
            cancel_seen = []
            def fake_cancel(cmd, **kw):
                cancel_seen.append((cmd, kw.get("env") or {}))
                if "verify-recent" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, "", "not seen")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.object(security, "run_cmd", side_effect=fake_cancel), \
                 patch.object(security, "_detect_tailscale_ipv4", return_value="100.64.0.5"), \
                 patch.object(security.ui, "note_box"), \
                 patch.object(security.ui, "pause"), \
                 patch.object(security.ui, "select", return_value="cancel"):
                ok_c = security.change_ssh_port_safe(root, root, 2345, user="alice")
            self.assertFalse(ok_c)
            self.assertTrue(any("unstage" in c for c, _ in cancel_seen))
            self.assertTrue(any("system/harden.sh" in " ".join(c) and e.get("SERVERUP_RETIRED_SSH_PORT") == "2345" for c, e in cancel_seen))
            self.assertEqual(state.get_security_settings(root)["ssh_port"], 2299)

            # 3) Toggle MOTD off calls --no-motd --motd-only
            motd_calls = []
            with patch.object(security, "run_cmd", side_effect=lambda c, **_k: motd_calls.append(c)):
                security.toggle_motd_banner(root, root, False, user="alice")
            self.assertIn("--no-motd", motd_calls[0])
            self.assertIn("--motd-only", motd_calls[0])
            self.assertFalse(state.get_security_settings(root)["motd_enabled"])


if __name__ == "__main__":
    unittest.main()
