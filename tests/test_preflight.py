"""Unit & behavioral tests for pre-flight, official Openship/PaaS switching, and Day-2 security."""

from __future__ import annotations

import datetime as dt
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

from cli import engines, onboard, preflight, security, state


class PreflightEngineSecurityV5Tests(unittest.TestCase):
    def test_hard_blocks_halt_onboard_before_any_mutation(self):
        pf_bad = {"os_supported": False, "os_id": "alpine:3.19", "dpkg_dirty": True, "podman_detected": True}
        self.assertEqual(len(preflight.evaluate_hard_blocks(pf_bad)), 3)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_bad), \
                 patch.object(onboard, "run_cmd") as mrun:
                self.assertEqual(onboard.run_onboard(root, role="security", non_interactive=True), 1)
                mrun.assert_not_called()

    def test_check_ports_free_ssh_complex_and_stopped_openship_detection(self):
        ss_sample = (
            'tcp LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=123,fd=6))\n'
            'tcp LISTEN 0 511 [::]:443 [::]:* users:(("caddy",pid=456,fd=7))\n'
            'tcp LISTEN 0 128 127.0.0.1:3000 0.0.0.0:* users:(("node",pid=789,fd=8))\n'
        )
        with patch.object(preflight, "_run_quiet", return_value=subprocess.CompletedProcess([], 0, ss_sample, "")):
            self.assertEqual(preflight.check_ports_free([80, 443, 8000]), [(80, "nginx"), (443, "caddy")])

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

            # Stopped official Openship install detected via OPENSHIP_HOME/compose/docker-compose.yml
            ohome = root / "openship"
            (ohome / "compose").mkdir(parents=True)
            (ohome / "compose" / "docker-compose.yml").write_text("services: {}\n")
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(preflight, "discover_user_docker_ports", return_value=([], [], False, 0)), \
                 patch.object(preflight, "_run_quiet", return_value=None):
                pf = preflight.collect_preflight(root, root)
            self.assertIn("openship", pf["detected_engines"])

    def test_discover_user_docker_ports_filters_openship_and_denylist(self):
        inspect_payload = [
            {
                "Name": "/openship-edge",
                "State": {"Running": True},
                "Config": {"Labels": {"com.docker.compose.project": "openship"}},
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

    def test_openship_bootstrap_vs_restart_acme_fallback_and_reset_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ohome = root / "openship-home"
            ohome.mkdir()
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(root, {"role": "web", "deploy_engine": "openship", "user": "alice", "sudo_mode": "nopasswd", "ssh_port": 2222})

            # 0) Failed initial bootstrap MUST NOT set openship_bootstrapped or persist credentials (TE-3)
            fail_root = Path(tmp) / "fail-boot"
            fail_root.mkdir()
            (fail_root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(fail_root, {"role": "web", "deploy_engine": "openship", "openship_bootstrapped": False})
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=RuntimeError("docker failed")):
                with self.assertRaises(RuntimeError):
                    engines.start_openship_with_fallback(fail_root, fail_root, "server.demo.example", "admin@demo.example")
            self.assertFalse(state.get_security_settings(fail_root)["openship_bootstrapped"])
            self.assertIsNone(state.read_openship_credentials(fail_root))

            # 1) Fresh bootstrap passes OPENSHIP_BOOTSTRAP=1 + password in env (never argv), saves chmod 600 creds
            calls = []

            def fake_run_ok(cmd, **kw):
                calls.append((cmd, kw.get("env") or {}))
                return subprocess.CompletedProcess(cmd, 0, "OK\n", "")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=fake_run_ok):
                res = engines.start_openship_with_fallback(root, root, "server.demo.example", "admin@demo.example", user="alice")

            self.assertEqual(res["mode"], "https")
            cmd0, env0 = calls[0]
            self.assertEqual(cmd0[-4:], ["https://server.demo.example", "admin@demo.example", "2222", "alice"])
            self.assertEqual(env0.get("HOME"), "/root")
            self.assertEqual(env0.get("OPENSHIP_BOOTSTRAP"), "1")
            self.assertTrue(env0.get("OPENSHIP_ADMIN_PASSWORD"))
            self.assertNotIn(env0["OPENSHIP_ADMIN_PASSWORD"], " ".join(cmd0))
            self.assertTrue(state.get_security_settings(root)["openship_bootstrapped"])
            creds = state.read_openship_credentials(root)
            self.assertEqual(creds, ("admin@demo.example", env0["OPENSHIP_ADMIN_PASSWORD"]))
            self.assertEqual((root / "credentials/openship-admin.env").stat().st_mode & 0o777, 0o600)

            # 2) Subsequent restart / domain change MUST NOT pass OPENSHIP_BOOTSTRAP or OPENSHIP_ADMIN_PASSWORD
            calls.clear()
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=fake_run_ok):
                new_dom = engines.openship_change_domain(root, root, "https://panel.new.example/", user="alice")
            self.assertEqual(new_dom, "panel.new.example")
            self.assertNotIn("OPENSHIP_BOOTSTRAP", calls[0][1])
            self.assertNotIn("OPENSHIP_ADMIN_PASSWORD", calls[0][1])

            # 2b) Domain change rejects *.opsh.io and rolls back .env on failure
            with self.assertRaises(ValueError):
                engines.openship_change_domain(root, root, "mybox.opsh.io", user="alice")
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=RuntimeError("DNS failed")):
                with self.assertRaises(RuntimeError):
                    engines.openship_change_domain(root, root, "broken.example", user="alice")
            self.assertEqual(state.read_env(root / ".env")["SERVER_DOMAIN"], "panel.new.example")

            # 3) sslip.io rate limit retries with nip.io: (a) nip.io succeeds & updates .env, (b) nip.io DNS error falls back to loopback, (c) non-rate-limit error aborts on 1st attempt (TE-4)
            nip_ok_attempts = []

            def fake_nip_succeeds(cmd, **kw):
                url = cmd[3]
                nip_ok_attempts.append(url)
                if url.endswith(".sslip.io"):
                    raise RuntimeError("urn:ietf:params:acme:error:rateLimited: too many certificates")
                return subprocess.CompletedProcess(cmd, 0, "OK\n", "")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=fake_nip_succeeds):
                res_nip = engines.start_openship_with_fallback(root, root, "203-0-113-10.sslip.io", "admin@203-0-113-10.sslip.io", user="alice")
            self.assertEqual(nip_ok_attempts, ["https://203-0-113-10.sslip.io", "https://203-0-113-10.nip.io"])
            self.assertEqual(res_nip["mode"], "https")
            self.assertEqual(state.read_env(root / ".env")["SERVER_DOMAIN"], "203-0-113-10.nip.io")

            attempts = []

            def fake_nip_dns_fail(cmd, **kw):
                url = cmd[3]
                attempts.append(url)
                if url.endswith(".sslip.io"):
                    raise RuntimeError("urn:ietf:params:acme:error:rateLimited: too many certificates")
                if url.endswith(".nip.io"):
                    raise RuntimeError("DNS problem: SERVFAIL looking up A for nip.io")
                return subprocess.CompletedProcess(cmd, 0, "OK\n", "")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=fake_nip_dns_fail):
                fb = engines.start_openship_with_fallback(root, root, "203-0-113-10.sslip.io", "admin@203-0-113-10.sslip.io", user="alice")
            self.assertEqual(attempts, ["https://203-0-113-10.sslip.io", "https://203-0-113-10.nip.io", ""])
            self.assertEqual(fb["mode"], "loopback")
            self.assertEqual(state.read_env(root / ".env")["SERVER_DOMAIN"], "")

            non_rl_attempts = []

            def fake_non_rl(cmd, **kw):
                non_rl_attempts.append(cmd[3])
                raise RuntimeError("legacy serverup v4 collision")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines, "_run", side_effect=fake_non_rl):
                with self.assertRaises(RuntimeError):
                    engines.start_openship_with_fallback(root, root, "203-0-113-10.sslip.io", "admin@203-0-113-10.sslip.io", user="alice")
            self.assertEqual(non_rl_attempts, ["https://203-0-113-10.sslip.io"])

            # 3b) Brownfield compose/.env without BETTER_AUTH_SECRET is treated as non-fresh (never resets password)
            bf_root = Path(tmp) / "brownfield"
            bf_root.mkdir()
            (bf_root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            bf_ohome = Path(tmp) / "bf-openship"
            (bf_ohome / "compose").mkdir(parents=True)
            (bf_ohome / "compose/.env").write_text("OPENSHIP_BIND_ADDR=127.0.0.1\nPOSTGRES_PASSWORD=existing\n", encoding="utf-8")
            state.save_server_state(bf_root, {"role": "web", "deploy_engine": "openship", "openship_bootstrapped": False})
            bf_calls = []
            with patch.dict(os.environ, {"OPENSHIP_HOME": str(bf_ohome)}), \
                 patch.object(engines, "_run", side_effect=lambda cmd, **kw: (bf_calls.append(kw.get("env") or {}), subprocess.CompletedProcess(cmd, 0, "OK\n", ""))[1]):
                engines.start_openship_with_fallback(bf_root, bf_root, "server.demo.example", "admin@demo.example")
            self.assertNotIn("OPENSHIP_BOOTSTRAP", bf_calls[0])
            self.assertNotIn("OPENSHIP_ADMIN_PASSWORD", bf_calls[0])

            # 4) openship_reset_password runs with inherited TTY (no capture_output) and unlinks openship-admin.env
            tty_kwargs = {}

            def fake_tty_run(cmd, **kw):
                tty_kwargs.update(kw)
                return subprocess.CompletedProcess(cmd, 0)

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines.subprocess, "run", side_effect=fake_tty_run):
                engines.openship_reset_password(root, root)
            self.assertNotIn("capture_output", tty_kwargs)
            self.assertIsNone(state.read_openship_credentials(root))

            # 5) update_active_engine runs openship-update with inherited TTY + HOME=/root, and caddy pull/up without --remove-orphans (TE-2)
            upd_calls = []

            def fake_upd_tty(cmd, **kw):
                upd_calls.append((cmd, kw))
                return subprocess.CompletedProcess(cmd, 0)

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines.subprocess, "run", side_effect=fake_upd_tty):
                engines.update_active_engine(root, root, user="alice")
            self.assertEqual(upd_calls[0][0][-1], "openship-update")
            self.assertNotIn("capture_output", upd_calls[0][1])
            self.assertEqual(upd_calls[0][1]["env"]["HOME"], "/root")

            with patch.dict(os.environ, {"OPENSHIP_HOME": str(ohome)}), \
                 patch.object(engines.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
                with self.assertRaises(RuntimeError):
                    engines.update_active_engine(root, root, user="alice")

            caddy_root = Path(tmp) / "caddy-upd"
            caddy_root.mkdir()
            (caddy_root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(caddy_root, {"role": "web", "deploy_engine": "caddy"})
            caddy_cmds = []
            with patch.object(engines, "_compose_cmd", side_effect=lambda _r, _d, extra, **_k: caddy_cmds.append(extra)):
                engines.update_active_engine(caddy_root, caddy_root)
            self.assertEqual(caddy_cmds, [["--profile", "caddy", "pull", "caddy"], ["--profile", "caddy", "up", "-d", "caddy"]])
            self.assertFalse(any("--remove-orphans" in c for c in caddy_cmds))

    def test_engine_switch_prechecks_domain_and_stops_new_before_restarting_old_on_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            (root / ".env").write_text("DEPLOY_ENGINE=caddy\nCOMPOSE_PROFILES=caddy\nSERVER_DOMAIN=\n", encoding="utf-8")
            state.save_server_state(root, {"role": "web", "deploy_engine": "caddy", "web_enabled": True})

            # Switching to openship with blank domain & no IPv4 fails BEFORE stopping caddy
            with patch.object(engines, "detect_ram_mb", return_value=4096), \
                 patch.object(engines, "detect_public_ipv4", return_value=""), \
                 patch.object(engines, "stop_engine_runtime") as mstop:
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(root, root, "openship", interactive=False)
                mstop.assert_not_called()

            # Rollback stops partially started new_engine BEFORE restarting old_engine
            events = []
            orig_state = (root / "state.json").read_text(encoding="utf-8")
            orig_env = (root / ".env").read_text(encoding="utf-8")

            def fake_start(_r, _d, eng, **_k):
                events.append(f"start:{eng}")
                if eng == "openship":
                    raise RuntimeError("ACME failed after edge bind")

            with patch.object(engines, "detect_ram_mb", return_value=4096), \
                 patch.object(engines, "stop_engine_runtime", side_effect=lambda _r, _d, eng: events.append(f"stop:{eng}")), \
                 patch.object(engines, "check_ports_free", return_value=[]), \
                 patch.object(engines, "_run"), \
                 patch.object(engines, "start_engine_runtime", side_effect=fake_start):
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(root, root, "openship", interactive=False, domain="server.demo.example")

            self.assertEqual(events, ["stop:caddy", "start:openship", "stop:openship", "start:caddy"])
            self.assertEqual((root / "state.json").read_text(encoding="utf-8"), orig_state)
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), orig_env)

            # Host with NO .env yet: aborted OR post-ensure_env_file failed switch unlinks newly created .env (TE-1)
            no_env = Path(tmp) / "no-env"
            no_env.mkdir()
            (no_env / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            state.save_server_state(no_env, {"role": "security", "deploy_engine": "none", "web_enabled": False})
            with patch.object(engines, "detect_ram_mb", return_value=4096):
                with self.assertRaises(ValueError):
                    engines.switch_engine(no_env, no_env, "openship", interactive=False, domain="bad.opsh.io")
            self.assertFalse((no_env / ".env").exists())
            with patch.object(engines, "detect_ram_mb", return_value=4096), \
                 patch.object(engines, "stop_engine_runtime"), \
                 patch.object(engines, "check_ports_free", return_value=[]), \
                 patch.object(engines, "_run"), \
                 patch.object(engines, "start_engine_runtime", side_effect=RuntimeError("openship start failed")):
                with self.assertRaises(RuntimeError):
                    engines.switch_engine(no_env, no_env, "openship", interactive=False, domain="server.demo.example")
            self.assertFalse((no_env / ".env").exists())
            self.assertEqual(state.get_deploy_engine(no_env), "none")

    def test_switch_engine_dokploy_swarm_guard_and_coolify_ssh_sync(self):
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

            ran = []
            with patch.object(engines, "detect_ram_mb", return_value=8192), \
                 patch.object(engines, "get_server_user", return_value=""), \
                 patch.object(engines, "stop_engine_runtime"), \
                 patch.object(engines, "check_ports_free", return_value=[]), \
                 patch.object(engines, "_run", side_effect=lambda cmd, **_kw: ran.append(cmd)), \
                 patch.object(engines, "teardown_serve_for_ids") as m_ts:
                engines.switch_engine(root, root, "coolify", interactive=False)
            joined = [" ".join(c) for c in ran]
            self.assertTrue(any("coolify-start" in c for c in joined))
            self.assertTrue(any("coolify-ssh-sync 22" in c for c in joined))
            self.assertEqual(state.get_deploy_engine(root), "coolify")
            m_ts.assert_called_once_with(root, ["openship"], user="")

    def test_temp_panel_window_sets_and_rolls_back_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysd = root / "systemd"
            sysd.mkdir()
            state.save_server_state(root, {"role": "web", "deploy_engine": "dokploy"})
            with patch.dict("os.environ", {"SSH_CONNECTION": "198.51.100.7 51234 203.0.113.1 22"}), \
                 patch.object(engines, "_run"):
                until = engines.enable_temp_panel_window(root, root, minutes=20, systemd_dir=sysd)
            sec = state.get_security_settings(root)
            self.assertTrue(sec["panel_expose_active"])
            self.assertEqual(sec["panel_expose_until_utc"], until)
            self.assertEqual(sec["panel_expose_src_ip"], "198.51.100.7")
            self.assertIn("Persistent=true", (sysd / "serverup-panel-close.timer").read_text(encoding="utf-8"))
            self.assertIn("Environment=PANEL_EXPOSE_ACTIVE=0", (sysd / "serverup-panel-close.service").read_text(encoding="utf-8"))

            # External firewall mode refuses temp panel window
            st_ext = state.load_server_state(root)
            st_ext["firewall_mode"] = "external"
            state.save_server_state(root, st_ext)
            with self.assertRaises(RuntimeError):
                engines.enable_temp_panel_window(root, root, minutes=20, systemd_dir=sysd)

            # Root-owned security-policy.json overrides tampered user state.json (SEC-01)
            pol_dir = Path(tmp) / "pol-test"
            pol_dir.mkdir()
            pol_file = Path(tmp) / "security-policy.json"
            with patch.dict(os.environ, {"SERVERUP_POLICY_FILE": str(pol_file)}):
                state.save_server_state(pol_dir, {
                    "role": "web", "deploy_engine": "openship", "firewall_mode": "ufw",
                    "ssh_tailscale_only": True, "open_mail_ports": False, "docker_user_extra_ports": [],
                })
                # Simulate unprivileged user tampering with DATA_DIR/state.json directly
                (pol_dir / "state.json").write_text(json.dumps({
                    "role": "web", "deploy_engine": "openship", "firewall_mode": "external",
                    "ssh_tailscale_only": False, "open_mail_ports": True, "docker_user_extra_ports": ["3000/tcp"],
                    "panel_expose_until_utc": "2099-01-01T00:00:00Z",
                }), encoding="utf-8")
                sec_pol = state.get_security_settings(pol_dir)
                self.assertEqual(sec_pol["firewall_mode"], "ufw")
                self.assertTrue(sec_pol["ssh_tailscale_only"])
                self.assertFalse(sec_pol["open_mail_ports"])
                self.assertEqual(sec_pol["docker_user_extra_ports"], [])
                self.assertFalse(sec_pol["panel_expose_active"])

            past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            st = state.load_server_state(root)
            st["panel_expose_until_utc"] = past
            state.save_server_state(root, st)
            self.assertFalse(state.get_security_settings(root)["panel_expose_active"])

    def test_day2_security_ips_ssh_port_openship_sync_and_mail_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("DEPLOY_ENGINE=openship\nSERVER_DOMAIN=server.demo.example\nACME_EMAIL=admin@demo.example\n", encoding="utf-8")
            state.save_server_state(root, {
                "role": "web",
                "user": "alice",
                "deploy_engine": "openship",
                "firewall_mode": "ufw",
                "ips_engine": "fail2ban",
                "ssh_port": 2222,
                "ssh_auth_mode": "tailscale",
                "ssh_tailscale_only": True,
                "motd_enabled": True,
                "open_mail_ports": False,
            })

            # 1) CrowdSec failure reconciles state.json back to fail2ban
            with patch.object(security, "run_cmd"), \
                 patch.object(security, "_unit_active", return_value=False):
                self.assertEqual(security.switch_ips_engine(root, root, "crowdsec", user="alice"), "fail2ban")
            self.assertEqual(state.get_security_settings(root)["ips_engine"], "fail2ban")

            # 2) Safe SSH port change re-syncs Openship --host-ssh-port too
            with patch.object(security, "run_cmd", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                 patch.object(security, "_detect_tailscale_ipv4", return_value="100.64.0.5"), \
                 patch.object(security, "start_openship_with_fallback") as m_os, \
                 patch.object(security.ui, "note_box"), \
                 patch.object(security.ui, "pause"):
                self.assertTrue(security.change_ssh_port_safe(root, root, 2299, user="alice"))
            m_os.assert_called_once_with(root, root, domain="server.demo.example", email="admin@demo.example", user="alice")
            self.assertEqual(state.get_security_settings(root)["ssh_port"], 2299)

            # 3) Mail ports toggle: succeeds on ufw, rolls back state on harden failure, skips on external firewall
            with patch.object(security, "run_cmd"):
                self.assertTrue(security.toggle_mail_ports(root, root, True, user="alice"))
            self.assertTrue(state.get_security_settings(root)["open_mail_ports"])

            with patch.object(security, "run_cmd", side_effect=RuntimeError("ufw fail")):
                with self.assertRaises(RuntimeError):
                    security.toggle_mail_ports(root, root, False, user="alice")
            self.assertTrue(state.get_security_settings(root)["open_mail_ports"])

            st = state.load_server_state(root)
            st["firewall_mode"] = "external"
            state.save_server_state(root, st)
            with patch.object(security, "run_cmd") as mrun:
                self.assertFalse(security.toggle_mail_ports(root, root, False, user="alice"))
                mrun.assert_not_called()

    def test_public_ipv4_prefers_local_global_and_streamlined_preflight_and_terminal_prompt(self):
        # 1) Global host IPv4 from local routing table wins over outbound HTTP proxy IP
        with patch.object(engines.subprocess, "check_output", return_value="1.1.1.1 via 185.216.202.1 dev eth0 src 185.216.202.167 uid 0\n"), \
             patch.object(engines.urllib.request, "urlopen") as m_http:
            self.assertEqual(engines.detect_public_ipv4(), "185.216.202.167")
            m_http.assert_not_called()

        # 2) Private RFC1918 route IP falls back to external echo service (NAT VPS support)
        class _FakeResp:
            def __enter__(self): return self
            def __exit__(self, *_a): return False
            def read(self): return b"203.0.113.55\n"

        with patch.object(engines.subprocess, "check_output", return_value="1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.5 uid 0\n"), \
             patch.object(engines.urllib.request, "urlopen", return_value=_FakeResp()):
            self.assertEqual(engines.detect_public_ipv4(), "203.0.113.55")

        # 3) Low RAM alone does NOT trigger misleading "existing services" warning box
        self.assertEqual(preflight.format_preflight_warnings({"mem_avail_mb": 1419}, "ru"), [])

        # 4) Already-hardened SSH without Match/AllowUsers silently preserves SSH without asking
        pf_hardened = {"ssh": {"hardened_externally": True, "hardened_by_serverup": False, "has_match_or_allow": False}}
        with patch.object(preflight.ui, "confirm") as m_conf:
            dec = preflight.resolve_preflight_interactive(pf_hardened)
        self.assertTrue(dec["keep_ssh_config"])
        m_conf.assert_not_called()

        # 5) Complex Match/AllowUsers SSH still asks explicitly
        pf_match = {"ssh": {"hardened_externally": True, "hardened_by_serverup": False, "has_match_or_allow": True}}
        with patch.object(preflight.ui, "confirm", return_value=False) as m_conf2:
            dec2 = preflight.resolve_preflight_interactive(pf_match)
        self.assertFalse(dec2["keep_ssh_config"])
        m_conf2.assert_called_once()

        # 6) Single compact terminal prompt covers nerd / plain / no cleanly
        with patch.object(onboard.ui, "select", return_value="nerd"):
            self.assertEqual(onboard._prompt_terminal_style(), (True, "nerd", True))
        with patch.object(onboard.ui, "select", return_value="plain"):
            self.assertEqual(onboard._prompt_terminal_style(), (True, "plain", True))
        with patch.object(onboard.ui, "select", return_value="no"):
            self.assertEqual(onboard._prompt_terminal_style(), (False, "none", False))


if __name__ == "__main__":
    unittest.main()
