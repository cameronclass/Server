"""Unit tests for serverup v5.0 bilingual CLI, single-engine onboarding, state, menus & fleet."""

from pathlib import Path
import json
import os
import re
import string
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import VERSION, actions, agents, catalog, github, i18n, main, menus, onboard, remote, state, sysinfo, ui

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u2704\u2708-\u270D\u2728\u274C\u2753-\u2755\u2757]")


class CliUnitV5Tests(unittest.TestCase):
    def test_version_and_i18n_en_ru_parity_placeholders_and_zero_emojis(self):
        self.assertRegex(VERSION, r"^\d+\.\d+\.\d+$")
        en_keys = set(i18n.STRINGS["en"])
        ru_keys = set(i18n.STRINGS["ru"])
        self.assertEqual(en_keys, ru_keys, f"Key mismatch: en-ru={en_keys - ru_keys}, ru-en={ru_keys - en_keys}")

        fmt = string.Formatter()
        for k in en_keys:
            pe = {f for _, f, _, _ in fmt.parse(i18n.STRINGS["en"][k]) if f is not None}
            pr = {f for _, f, _, _ in fmt.parse(i18n.STRINGS["ru"][k]) if f is not None}
            self.assertEqual(pe, pr, f"Placeholder mismatch in {k}: {pe} vs {pr}")

        i18n.set_lang("ru")
        self.assertEqual(i18n.t("yes"), "Да")
        i18n.set_lang("en")
        self.assertEqual(i18n.t("yes"), "Yes")

        for lang in ("en", "ru"):
            for key, val in i18n.STRINGS[lang].items():
                self.assertIsNone(_EMOJI_RE.search(val), f"Emoji found in i18n[{lang}][{key}]: {val}")
        for rel in ("cli/ui.py", "cli/sysinfo.py"):
            self.assertIsNone(_EMOJI_RE.search((ROOT / rel).read_text(encoding="utf-8")), f"Emoji found in {rel}")

        key_re = re.compile(r'\bt\(\s*["\']([a-z0-9_]+)["\']')
        for py_file in sorted((ROOT / "cli").glob("*.py")):
            if py_file.name == "i18n.py":
                continue
            for k in key_re.findall(py_file.read_text(encoding="utf-8")):
                self.assertIn(k, en_keys, f"Missing EN i18n key {k!r} used in {py_file.name}")

    def test_state_script_direct_invocation_guardrails_data_dir_and_security_json(self):
        res = subprocess.run(
            [sys.executable, str(ROOT / "cli/state.py"), "--guardrails-json", "1968", "2048", "2"],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["reserve_mb"], 512)
        self.assertEqual(data["cpu_quota_pct"], 180)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {"role": "web", "deploy_engine": "openship", "open_mail_ports": True})
            res2 = subprocess.run(
                [sys.executable, str(ROOT / "cli/state.py"), "--security-json", str(d)],
                capture_output=True, text=True, check=True,
            )
            sec = json.loads(res2.stdout)
            self.assertEqual(sec["deploy_engine"], "openship")
            self.assertTrue(sec["open_mail_ports"])
            self.assertFalse(sec["openship_bootstrapped"])

    def test_validators_domain_normalization_and_opsh_cloud_rejection(self):
        self.assertEqual(catalog.normalize_domain("  HTTPS://Server.Demo.Example/ "), "server.demo.example")
        self.assertTrue(catalog.is_valid_domain("server.demo.example"))
        self.assertFalse(catalog.is_valid_domain("example.com"))
        self.assertTrue(catalog.is_opsh_cloud_domain("mybox.opsh.io"))
        self.assertTrue(catalog.is_opsh_cloud_domain("https://mybox.opsh.io/"))
        self.assertFalse(catalog.is_opsh_cloud_domain("203-0-113-10.sslip.io"))
        self.assertEqual(state.ip_to_sslip("203.0.113.10"), "203-0-113-10.sslip.io")
        self.assertTrue(state.is_temp_domain("203-0-113-10.sslip.io"))
        self.assertTrue(state.is_temp_domain("203-0-113-10.nip.io"))

        self.assertTrue(catalog.is_valid_extra_port_rule("8443/tcp"))
        self.assertTrue(catalog.is_valid_extra_port_rule("198.51.100.5:9000/udp"))
        for bad in ("8080/tcp", "08080/tcp", "2377/tcp", "3773/tcp", "6767/tcp", "6768/tcp", "8765/tcp", "18789/tcp", "127.0.0.1:9000/tcp", "00.0.0.0:8443/tcp"):
            self.assertFalse(catalog.is_valid_extra_port_rule(bad), bad)

        self.assertTrue(catalog.is_valid_git_ref("v5.0.0"))
        for bad_ref in ("", "-v", "--upload-pack=x", "a..b", "a//b"):
            self.assertFalse(catalog.is_valid_git_ref(bad_ref), bad_ref)

        self.assertTrue(catalog.is_valid_repo_spec("octocat/workspace"))
        self.assertFalse(catalog.is_valid_repo_spec("--upload-pack=evil/repo"))

    def test_catalog_engines_and_4_layer_ai_tools(self):
        self.assertEqual(catalog.DEPLOY_ENGINES, ("openship", "dokploy", "coolify", "caddy", "none"))
        self.assertEqual(catalog.get_engine("openship").compose_profile, "")
        self.assertEqual(catalog.get_engine("caddy").compose_profile, "caddy")
        self.assertFalse(hasattr(catalog, "WEB_PRESETS"))
        self.assertFalse(hasattr(catalog, "ALL_MODULES"))

        cli_ids = {t.id for t in catalog.tools_by_layer("cli", include_conditional=True)}
        self.assertEqual(cli_ids, {"claude", "codex", "agy", "opencode", "omp", "command-code"})
        ui_ids = {t.id for t in catalog.tools_by_layer("ui")}
        self.assertEqual(ui_ids, {"t3code", "paseo", "orca"})
        self.assertEqual(
            {t.id for t in catalog.background_tools()},
            {"t3code", "paseo", "orca", "opencode", "voice-asr", "speaches", "tinyasr"},
        )
        for tid in ("t3code", "paseo", "orca", "speaches", "tinyasr", "skillshare"):
            spec = catalog.get_tool(tid)
            self.assertIsNotNone(spec)
            self.assertTrue(spec.connect_en and spec.connect_ru, f"Missing connect guide for {tid}")
        for removed in ("rtk", "hermes", "openclaw"):
            self.assertIsNone(catalog.get_tool(removed))
        self.assertEqual(catalog.get_tool("skillshare").title_en, "SkillShare")
        self.assertEqual(catalog.get_tool("skillshare").title_ru, "SkillShare")

        # 4-step AI selection separates agents, shells, voice & SkillShare and warns if shell chosen without CLI agent
        with patch.object(agents.ui, "multiselect", side_effect=[[], ["paseo"]]), \
             patch.object(agents.ui, "select", return_value="voice-asr"), \
             patch.object(agents.ui, "confirm", return_value=True), \
             patch.object(agents.ui, "warn") as m_warn:
            picked, ws, needs_ts = agents.prompt_ai_selection(quick=True)
        self.assertEqual(picked, ["paseo", "voice-asr", "skillshare"])
        self.assertEqual(ws, "")
        self.assertFalse(needs_ts)
        m_warn.assert_called_once()

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {"role": "agents", "ai_tools": ["t3code", "paseo", "orca", "speaches", "tinyasr", "skillshare"]})
            with patch.object(agents, "detect_installed_tools", return_value=[]):
                i18n.set_lang("ru")
                guide_ru = "\n".join(agents.agent_connect_lines(d))
                i18n.set_lang("en")
                guide_en = "\n".join(agents.agent_connect_lines(d))
            for needle in (
                "paseo daemon pair --relay", "orca-ide pair", "t3 up",
                "127.0.0.1:8766/v1", "127.0.0.1:8765/v1", "https://github.com/runkids/skillshare",
            ):
                self.assertIn(needle, guide_ru)
                self.assertIn(needle, guide_en)

            # Behavioral test: configure_installed_shells pairs T3 Code, Paseo & Orca cleanly in one pass
            svc_calls, tty_calls = [], []
            with patch.object(agents.ui, "confirm", return_value=True), \
                 patch.object(agents.ui, "select", side_effect=["connect", "relay", "server"]), \
                 patch.object(agents, "get_service_state", return_value="off"), \
                 patch.object(agents, "_detect_tailscale_ipv4", return_value="100.64.1.20"), \
                 patch.object(agents, "_wait_for_port", return_value=True), \
                 patch.object(agents, "_run_agents_sh", side_effect=lambda _r, a, **kw: svc_calls.append((a, kw.get("env")))), \
                 patch.object(agents, "_run_as_user_interactive", side_effect=lambda u, c: (tty_calls.append((u, c)), 0)[1]), \
                 patch.object(agents.ui, "note_box"):
                agents.configure_installed_shells(ROOT, d, "alice", ["orca", "t3code", "paseo"], has_tinyasr=True)
            self.assertEqual(tty_calls, [
                ("alice", ["t3", "up"]),
                ("alice", ["paseo", "daemon", "pair", "--relay"]),
                ("alice", ["orca-ide", "pair", "--address", "100.64.1.20"]),
            ])
            self.assertEqual([c[0] for c in svc_calls], [
                ["service", "alice", "paseo", "enable"],
                ["service", "alice", "orca", "enable"],
            ])
            self.assertEqual(svc_calls[1][1]["ORCA_BIND_IP"], "100.64.1.20")

            # Plan Card tune button preview only advertises items actually available for the chosen role
            i18n.set_lang("ru")
            sec_opts, sec_tags = onboard._build_tune_options(
                chosen_role="security", chosen_engine="none", ips_engine="fail2ban", projects_dir="Github",
                acme_email="", ai_tools=[], workspace_repo="", want_tailscale=False,
                ssh_tailscale_only=False, want_shell=False, want_motd=False,
            )
            self.assertEqual([k for k, _ in sec_opts], ["ips", "back"])
            self.assertEqual(sec_tags, ["CrowdSec"])

            full_opts, full_tags = onboard._build_tune_options(
                chosen_role="full", chosen_engine="openship", ips_engine="fail2ban", projects_dir="Github",
                acme_email="a@b.org", ai_tools=["skillshare"], workspace_repo="", want_tailscale=False,
                ssh_tailscale_only=False, want_shell=True, want_motd=True,
            )
            self.assertEqual([k for k, _ in full_opts], ["ips", "proj", "email", "skillshare", "ts", "motd", "back"])
            self.assertEqual(full_tags, ["CrowdSec", "папка", "email", "SkillShare", "Tailscale", "MOTD"])

            # Speaches Openship bundle generates password-protected Caddy proxy + free voice.<IP>.sslip.io suggestion
            (d / ".env").write_text("DEPLOY_ENGINE=openship\nSERVER_DOMAIN=93-184-216-34.sslip.io\n", encoding="utf-8")
            free_d, custom_d = agents._suggest_speaches_domains(d, pub_ip="93.184.216.34")
            self.assertEqual((free_d, custom_d), ("voice.93-184-216-34.sslip.io", ""))
            (d / ".env").write_text("DEPLOY_ENGINE=openship\nSERVER_DOMAIN=server.example.org\n", encoding="utf-8")
            free_d2, custom_d2 = agents._suggest_speaches_domains(d, pub_ip="93.184.216.34")
            self.assertEqual((free_d2, custom_d2), ("voice.93-184-216-34.sslip.io", "voice.example.org"))

            bundle = agents.create_speaches_openship_bundle(
                d, "voice.93-184-216-34.sslip.io", password_hash_fn=lambda _p: "$2a$14$fakehashvalue",
            )
            self.assertTrue(bundle["api_key"].startswith("sk-speaches-"))
            caddy = (d / "speaches/Caddyfile").read_text(encoding="utf-8")
            self.assertIn("basic_auth", caddy)
            self.assertIn("$2a$14$fakehashvalue", caddy)
            self.assertIn("Bearer {$SPEACHES_API_KEY}", caddy)
            compose = (d / "speaches/docker-compose.yml").read_text(encoding="utf-8")
            self.assertIn("ghcr.io/speaches-ai/speaches:latest-cpu", compose)
            self.assertIn("PRELOAD_MODELS", compose)
            self.assertEqual((d / "speaches/.env").stat().st_mode & 0o777, 0o600)
            self.assertEqual((d / "speaches/credentials.txt").stat().st_mode & 0o777, 0o600)

            state.save_server_state(d, {"role": "full", "deploy_engine": "openship", "speaches_mode": "openship", "speaches_domain": "voice.93-184-216-34.sslip.io"})
            with patch.object(agents, "detect_installed_tools", return_value=[]):
                conn = "\n".join(agents.agent_connect_lines(d))
            self.assertIn("https://voice.93-184-216-34.sslip.io", conn)
            self.assertNotIn(bundle["ui_password"], conn)

    def test_ram_guardrails_math_and_data_dir_fail_closed(self):
        g2 = state.compute_ram_guardrails(1968, 2048, cpu_count=2)
        self.assertEqual(g2["reserve_mb"], 512)
        self.assertEqual(g2["mem_max_mb"], 1456)
        self.assertEqual(g2["cpu_quota_pct"], 180)
        for bad in ("bad;cmd", "a|b", "$(id)", "\nnode"):
            gb = state.compute_ram_guardrails(4096, 2048, cpu_count=2, avoid_extra=bad)
            self.assertNotIn(bad, gb["earlyoom_args"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / "server.conf"
            data_dir = root / "home-alice-server"
            data_dir.mkdir()
            conf.write_text(f"SERVERUP_DATA_DIR={data_dir}\nSERVERUP_USER=alice\n")
            conf.chmod(0o644)
            sym = root / "sym.conf"
            sym.symlink_to(conf)
            with self.assertRaises(RuntimeError):
                state.read_server_conf(sym, check_root_owner=False)

    def test_cli_parser_removes_preset_and_adds_domain(self):
        parser = main.build_parser()
        with self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["--onboard", "--preset", "standard"])
        self.assertEqual(ctx.exception.code, 2)

        a1 = parser.parse_args(["--onboard", "--engine", "openship", "--domain", "server.demo.example", "--non-interactive"])
        self.assertEqual((a1.engine, a1.domain, a1.non_interactive), ("openship", "server.demo.example", True))
        a2 = parser.parse_args(["update", "--to", "v5.0.0", "--code-only"])
        self.assertEqual((a2.command, a2.target_ref, a2.code_only), ("update", "v5.0.0", True))
        a3 = parser.parse_args(["github"])
        self.assertEqual(a3.command, "github")

    def test_engine_aware_role_inference_main_menu_and_per_engine_web_menu(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # .env with DEPLOY_ENGINE=openship and empty COMPOSE_PROFILES MUST infer web and show Hosting menu
            (d / ".env").write_text("DEPLOY_ENGINE=openship\nCOMPOSE_PROFILES=\n", encoding="utf-8")
            self.assertEqual(state.infer_server_role(d), "web")
            main_keys = [o[0] for o in main.build_main_menu_options(d)]
            self.assertIn("web", main_keys)
            self.assertIn("card", main_keys)

            # Per-engine web menu filtering
            self.assertEqual([o[0] for o in menus.build_web_menu_options(d)], ["update", "domain", "reset_pw", "switch", "back"])

            state.save_server_state(d, {"role": "web", "deploy_engine": "dokploy", "web_enabled": True})
            self.assertEqual([o[0] for o in menus.build_web_menu_options(d)], ["panel_open", "update", "switch", "back"])

            state.save_server_state(d, {"role": "web", "deploy_engine": "caddy", "web_enabled": True})
            self.assertEqual([o[0] for o in menus.build_web_menu_options(d)], ["update", "switch", "back"])

            state.save_server_state(d, {"role": "web", "deploy_engine": "none", "web_enabled": True})
            self.assertEqual([o[0] for o in menus.build_web_menu_options(d)], ["switch", "back"])

            # apply_ai_setup preserves role="full" when deploy_engine=openship even with empty COMPOSE_PROFILES
            state.save_server_state(d, {"role": "web", "deploy_engine": "openship", "web_enabled": False})
            (d / ".env").write_text("DEPLOY_ENGINE=openship\nCOMPOSE_PROFILES=\n", encoding="utf-8")
            with patch.object(agents, "_run_agents_sh"):
                agents.apply_ai_setup(ROOT, d, "alice", [], interactive=False)
            self.assertEqual(state.load_server_state(d)["role"], "full")

    def test_onboard_domain_validation_openship_default_and_brownfield_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            pf_clean = {"os_supported": True, "dpkg_dirty": False, "podman_detected": False}

            # Invalid or *.opsh.io --domain rejected BEFORE collect_preflight / any mutation
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight") as mpf:
                self.assertEqual(onboard.run_onboard(root, domain="mybox.opsh.io", non_interactive=True), 1)
                self.assertEqual(onboard.run_onboard(root, domain="not a domain", non_interactive=True), 1)
                mpf.assert_not_called()

            # --domain implies role=web & engine=openship and strips https://
            os_calls = []
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_clean), \
                 patch.object(onboard, "_resolve_target_user", return_value=""), \
                 patch.object(onboard, "run_cmd"), \
                 patch.object(onboard, "start_openship_with_fallback", side_effect=lambda *a, **kw: os_calls.append((a, kw))), \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc = onboard.run_onboard(root, domain="https://server.demo.example/", non_interactive=True)
            self.assertEqual(rc, 0)
            self.assertEqual(state.get_deploy_engine(root), "openship")
            self.assertEqual(state.read_env(root / ".env")["SERVER_DOMAIN"], "server.demo.example")
            self.assertEqual(os_calls[0][0][2], "server.demo.example")

            # Non-interactive brownfield host with busy :80 falls back safely to none + external firewall
            dirty = Path(tmp) / "dirty"
            dirty.mkdir()
            (dirty / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            dirty_pf = {
                "os_supported": True, "dpkg_dirty": False, "podman_detected": False,
                "busy_web_ports": [(80, "nginx")], "competing_firewalls": ["firewalld"], "user_docker_ports": [],
            }
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=dirty_pf), \
                 patch.object(onboard, "_resolve_target_user", return_value=""), \
                 patch.object(onboard, "run_cmd"), \
                 patch.object(onboard, "start_openship_with_fallback") as m_os, \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc2 = onboard.run_onboard(dirty, role="web", non_interactive=True)
            self.assertEqual(rc2, 0)
            m_os.assert_not_called()
            sec = state.get_security_settings(dirty)
            self.assertEqual(sec["deploy_engine"], "none")
            self.assertEqual(sec["firewall_mode"], "external")

    def test_redacted_report_remote_tarball_hygiene_and_sysinfo_passport(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / ".env").write_text("DEPLOY_ENGINE=openship\nSERVER_DOMAIN=secret-company.example\nACME_EMAIL=owner@secret.example\n", encoding="utf-8")
            state.save_server_state(work, {"role": "full", "user": "secretuser", "deploy_engine": "openship", "open_mail_ports": True, "ai_tools": ["claude"]})
            report = actions.generate_redacted_report(work)
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)
            body = report.read_text(encoding="utf-8")
            for forbidden in ("secret-company.example", "owner@secret.example", "secretuser"):
                self.assertNotIn(forbidden, body)
            self.assertIn("deploy_engine: openship", body)
            self.assertIn("open_mail_ports: True", body)

            # Remote tarball excludes runtime secrets, git & openspec
            fake_repo = work / "repo"
            fake_repo.mkdir()
            (fake_repo / "compose.yml").write_text("name: serverup\n")
            (fake_repo / ".env").write_text("SECRET=1\n")
            (fake_repo / "openspec").mkdir()
            (fake_repo / "openspec/config.yaml").write_text("x: 1\n")
            archive = work / "out.tar.gz"
            remote._build_repo_tarball(fake_repo, archive)
            with tarfile.open(archive, "r:gz") as tar:
                names = set(tar.getnames())
            self.assertIn("compose.yml", names)
            self.assertNotIn(".env", names)
            self.assertFalse(any(n.startswith("openspec") for n in names))

            # Hygiene prunes ONLY serverup containers
            hygiene_cmds = []
            with patch.dict(os.environ, {"SERVER_HYGIENE_LOCK": str(work / "h.lock")}), \
                 patch.object(actions.subprocess, "run", side_effect=lambda cmd, **_kw: (hygiene_cmds.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1]):
                actions.run_docker_hygiene(work)
            prune_cmd = next(c for c in hygiene_cmds if c[:3] == ["docker", "container", "prune"])
            self.assertIn("label=com.docker.compose.project=serverup", prune_cmd)

            # Passport low-RAM hint recommends Caddy / Clean Docker (not obsolete Lite bundle)
            rows_en = "\n".join(sysinfo.format_passport_lines({"ram_total_mb": 2048, "ram_avail_mb": 1200}, "en"))
            rows_ru = "\n".join(sysinfo.format_passport_lines({"ram_total_mb": 2048, "ram_avail_mb": 1200}, "ru"))
            self.assertIn("Caddy", rows_en)
            self.assertIn("Caddy", rows_ru)
            self.assertNotIn("Lite", rows_en)

    def test_self_update_and_ui_helpers(self):
        self.assertEqual(ui._unpack_option(("a", "Title")), ("a", "Title", ""))
        self.assertEqual(ui._visible_len("\033[36mhello\033[0m"), 5)

        # Pressing q exits serverup immediately; Esc returns None (allow_cancel=True) or raises GoBack one step
        with patch.object(ui, "_interactive_tty", return_value=True), \
             patch.object(ui, "_read_key", return_value="QUIT"):
            with self.assertRaises(ui.UserExit):
                ui.select("Pick", [("a", "A")], allow_cancel=False)
            with self.assertRaises(ui.UserExit):
                ui.select("Pick", [("a", "A")], allow_cancel=True)
            with self.assertRaises(ui.UserExit):
                ui.multiselect("Pick", [("a", "A")])
            with self.assertRaises(ui.UserExit):
                ui.confirm("Sure?")
        with patch.object(ui, "_interactive_tty", return_value=True), \
             patch.object(ui, "_read_key", return_value="ESC"):
            self.assertIsNone(ui.select("Pick", [("a", "A")], allow_cancel=True))
            with self.assertRaises(ui.GoBack):
                ui.select("Pick", [("a", "A")], allow_cancel=False)
            with self.assertRaises(ui.GoBack):
                ui.multiselect("Pick", [("a", "A")])
            with self.assertRaises(ui.GoBack):
                ui.confirm("Sure?")
        with patch("builtins.input", side_effect=KeyboardInterrupt()):
            with self.assertRaises(ui.GoBack):
                ui.prompt_text("Text")
        with patch("builtins.input", return_value="quit"):
            self.assertEqual(ui.prompt_text("Text"), "quit")
        with patch.object(main, "_main_inner", side_effect=ui.UserExit()):
            self.assertEqual(main.main([]), 0)
            self.assertEqual(main.main(["--run-action", "ai"]), main.EXIT_QUIT)

        # Esc on step 2 steps cleanly back to step 1 preserving selection across the 4-step wizard
        with patch.object(agents.ui, "multiselect", side_effect=[["codex"], ui.GoBack(), ["codex", "agy"], ["paseo"]]), \
             patch.object(agents.ui, "select", return_value="none"), \
             patch.object(agents.ui, "confirm", return_value=False):
            picked_back, _, _ = agents.prompt_ai_selection(quick=False)
        self.assertEqual(picked_back, ["codex", "agy", "paseo"])

        # auto_start=True in _local_ssh_setup skips redundant ob_ssh_check confirmation for security role
        with patch.object(onboard, "_ssh_is_hardened", return_value=False), \
             patch.object(onboard, "_detect_ssh_port", return_value="22"), \
             patch.object(onboard.ui, "confirm") as m_conf, \
             patch.object(onboard.ui, "prompt_text", side_effect=ui.UserExit()):
            with self.assertRaises(ui.UserExit):
                onboard._local_ssh_setup(ROOT, auto_start=True)
            m_conf.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "cli").mkdir()
            (repo / "cli/__init__.py").write_text('VERSION = "4.2.0"\n')
            (repo / "cli/main.py").write_text("#!/usr/bin/env python3\n")
            (repo / "system").mkdir()
            (repo / "install.sh").write_text("#!/usr/bin/env bash\n")
            (repo / ".env").write_text("KEEP=1\n")

            def fake_clone(cmd, **_kw):
                dst = Path(cmd[-1])
                (dst / "cli").mkdir(parents=True)
                (dst / "cli/__init__.py").write_text('VERSION = "5.0.0"\n')
                (dst / "cli/main.py").write_text("#!/usr/bin/env python3\n# v5\n")
                (dst / "system").mkdir()
                (dst / "install.sh").write_text("#!/usr/bin/env bash\n")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.object(menus, "run_cmd", side_effect=fake_clone):
                self.assertEqual(menus.action_self_update(repo), 0)
            self.assertEqual((repo / ".env").read_text(), "KEEP=1\n")
            self.assertIn("# v5", (repo / "cli/main.py").read_text())

            # Post-update hardening runs harden.sh + preserves password/port from managed sshd_config, and skips unmanaged SSH
            (repo / "system/harden.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (repo / "system/ssh.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            state.save_server_state(repo, {"role": "security", "user": "alice", "ssh_auth_mode": "key", "ssh_port": 0})
            managed_sshd = Path(tmp) / "sshd_managed"
            managed_sshd.write_text(
                "# BEGIN serverup hardening\nPort 2222\nPasswordAuthentication yes\n# END serverup hardening\n",
                encoding="utf-8",
            )
            ran_cmds = []
            with patch.object(menus, "run_cmd", side_effect=lambda cmd, **kw: ran_cmds.append(cmd)):
                self.assertTrue(menus._apply_post_update_hardening(repo, repo, sshd_config_path=managed_sshd))
            self.assertEqual(ran_cmds[0], ["bash", str(repo / "system/harden.sh")])
            self.assertEqual(
                ran_cmds[1],
                ["bash", str(repo / "system/ssh.sh"), "harden", "alice", "--auth-mode", "password", "--verified", "--port", "2222"],
            )

            unmanaged_sshd = Path(tmp) / "sshd_unmanaged"
            unmanaged_sshd.write_text("PermitRootLogin no\n", encoding="utf-8")
            ran_cmds.clear()
            with patch.object(menus, "run_cmd", side_effect=lambda cmd, **kw: ran_cmds.append(cmd)):
                self.assertTrue(menus._apply_post_update_hardening(repo, repo, sshd_config_path=unmanaged_sshd))
            self.assertEqual(ran_cmds, [["bash", str(repo / "system/harden.sh")]])

            # action_self_update with apply_system=False skips host hardening even as root
            with patch.object(menus, "run_cmd", side_effect=fake_clone), \
                 patch.object(menus.os, "geteuid", return_value=0), \
                 patch.object(menus, "_apply_post_update_hardening") as m_apply:
                self.assertEqual(menus.action_self_update(repo, apply_system=False), 0)
                m_apply.assert_not_called()

        # Lynis parser prioritizes warnings, filters VPS-inapplicable corporate noise, and suppresses DEB-0880 only when CrowdSec is active
        sample_lynis = "\n".join([
            "  Hardening index : 76 [###############     ]",
            "  * This release is more than 4 months old. [LYNIS]",
            "  * Install apt-listbugs to display critical bugs. [DEB-0810]",
            "  * Install apt-listchanges to display changes. [DEB-0811]",
            "  * Set a password on GRUB boot loader. [BOOT-5122]",
            "  * Install pam_cracklib. [AUTH-9262]",
            "  * Set expire dates for password accounts. [AUTH-9282]",
            "  * Configure max password age. [AUTH-9286]",
            "  * Install fail2ban to automatically ban hosts. [DEB-0880]",
            "  * Reboot of system is most likely needed [KRNL-5830]",
            "  * Configure password hashing rounds. [AUTH-9230]",
            "  ! Found one or more vulnerable packages. [PKGS-7392]",
        ])
        score_cs, items_cs = menus.parse_lynis_summary(sample_lynis, crowdsec_active=True)
        self.assertEqual(score_cs, "76")
        self.assertEqual(items_cs, [
            "Found one or more vulnerable packages. [PKGS-7392]",
            "Reboot of system is most likely needed [KRNL-5830]",
            "Configure password hashing rounds. [AUTH-9230]",
        ])
        _, items_f2b = menus.parse_lynis_summary(sample_lynis, crowdsec_active=False)
        self.assertEqual(items_f2b[0], "Found one or more vulnerable packages. [PKGS-7392]")
        self.assertTrue(any("[DEB-0880]" in x for x in items_f2b))

        # Password prompts allow any non-empty password (<8 chars ok) while rejecting empty strings
        for prompt_fn in (lambda: onboard._prompt_unix_password("ob_pw_prompt"), remote._prompt_unix_password):
            seen_validators = []

            def fake_prompt(_title, secret=False, validator=None, **_kw):
                if validator is not None:
                    seen_validators.append(validator)
                    self.assertIsNotNone(validator(""))
                    self.assertIsNone(validator("1234"))
                return "1234"

            with patch.object(ui, "prompt_text", side_effect=fake_prompt):
                self.assertEqual(prompt_fn(), "1234")
            self.assertTrue(seen_validators)

        # GitHub full setup uses gh 2.45-compatible flags (no --skip-ssh-key), uploads key once, sets ssh + git identity
        with tempfile.TemporaryDirectory() as tmp:
            gh_home = Path(tmp) / "alice"
            gh_home.mkdir()
            (gh_home / ".ssh").mkdir(mode=0o700)
            pub_sample = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestServerKeyBlob1234567890 serverup-test"
            (gh_home / ".ssh/id_ed25519.pub").write_text(pub_sample + "\n", encoding="utf-8")

            gh_calls = []

            def fake_user_run(_user, _home, cmd, **_kw):
                gh_calls.append(cmd)
                if cmd[:3] == ["gh", "auth", "status"]:
                    return subprocess.CompletedProcess(cmd, 1, "", "")
                if cmd[:3] == ["gh", "auth", "login"]:
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd[:3] == ["gh", "ssh-key", "list"]:
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd[:3] == ["gh", "ssh-key", "add"]:
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd[:2] == ["gh", "api"]:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": 42, "login": "octocat", "name": "Octo Cat"}), "")
                if cmd[:3] == ["git", "config", "--global"] and "--get" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, "", "")
                if cmd[0] == "ssh":
                    return subprocess.CompletedProcess(cmd, 1, "", "Hi octocat! You've successfully authenticated, but GitHub does not provide shell access.\n")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.object(github, "_resolve_actor", return_value=("alice", gh_home)), \
                 patch.object(github, "ensure_gh_installed", return_value=True), \
                 patch.object(github, "ensure_server_ssh_key", return_value=pub_sample), \
                 patch.object(github, "_run_as_user", side_effect=fake_user_run), \
                 patch.object(github.ui, "note_box"):
                self.assertTrue(github.setup_github_full(gh_home))

            login_cmd = next(c for c in gh_calls if c[:3] == ["gh", "auth", "login"])
            self.assertNotIn("--skip-ssh-key", login_cmd)
            self.assertIn("admin:public_key,workflow", login_cmd)
            self.assertIn(["gh", "config", "set", "git_protocol", "ssh", "-h", "github.com"], gh_calls)
            self.assertIn(["gh", "auth", "setup-git"], gh_calls)
            self.assertIn(["git", "config", "--global", "user.name", "Octo Cat"], gh_calls)
            self.assertIn(["git", "config", "--global", "user.email", "42+octocat@users.noreply.github.com"], gh_calls)
            self.assertTrue(any(c[:3] == ["gh", "ssh-key", "add"] for c in gh_calls))

            # Refuses symlinked ~/.ssh in ensure_server_ssh_key
            sym_home = Path(tmp) / "symuser"
            sym_home.mkdir()
            (sym_home / ".ssh").symlink_to(gh_home / ".ssh")
            with patch.object(github.os, "geteuid", return_value=1000):
                with self.assertRaises(RuntimeError):
                    github.ensure_server_ssh_key("symuser", sym_home)


if __name__ == "__main__":
    unittest.main()
