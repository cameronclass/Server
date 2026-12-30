"""Unit tests for the serverup v4 bilingual CLI, catalog, state, RAM guardrails, redaction & tarball filtering."""

from pathlib import Path
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import actions, agents, catalog, i18n, main, menus, onboard, remote, state, sysinfo, ui

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u2704\u2708-\u270D\u2728\u274C\u2753-\u2755\u2757]")


class CliUnitTests(unittest.TestCase):
    def test_i18n_en_and_ru_key_parity_and_zero_emojis(self):
        en_keys = set(i18n.STRINGS["en"])
        ru_keys = set(i18n.STRINGS["ru"])
        self.assertEqual(en_keys, ru_keys, f"Key mismatch: en-ru={en_keys - ru_keys}, ru-en={ru_keys - en_keys}")
        i18n.set_lang("ru")
        self.assertEqual(i18n.t("yes"), "Да")
        i18n.set_lang("en")
        self.assertEqual(i18n.t("yes"), "Yes")

        for lang in ("en", "ru"):
            for key, val in i18n.STRINGS[lang].items():
                self.assertIsNone(_EMOJI_RE.search(val), f"Emoji found in i18n[{lang}][{key}]: {val}")
        ui_src = (ROOT / "cli/ui.py").read_text(encoding="utf-8")
        self.assertIsNone(_EMOJI_RE.search(ui_src), "Emoji found in cli/ui.py")
        sysinfo_src = (ROOT / "cli/sysinfo.py").read_text(encoding="utf-8")
        self.assertIsNone(_EMOJI_RE.search(sysinfo_src), "Emoji found in cli/sysinfo.py")

        # Every static t("...") key referenced in cli/*.py must exist in both languages
        key_re = re.compile(r'\bt\(\s*["\']([a-z0-9_]+)["\']')
        for py_file in sorted((ROOT / "cli").glob("*.py")):
            if py_file.name == "i18n.py":
                continue
            src = py_file.read_text(encoding="utf-8")
            for k in key_re.findall(src):
                self.assertIn(k, en_keys, f"Missing EN i18n key {k!r} used in {py_file.name}")
                self.assertIn(k, ru_keys, f"Missing RU i18n key {k!r} used in {py_file.name}")

    def test_state_script_direct_invocation_guardrails_and_data_dir(self):
        # Directly invoking cli/state.py (as system/*.sh does) must resolve `cli.catalog` cleanly
        res = subprocess.run(
            [sys.executable, str(ROOT / "cli/state.py"), "--guardrails-json", "1968", "2048", "2"],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["reserve_mb"], 512)
        self.assertEqual(data["cpu_quota_pct"], 180)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("SERVER_DOMAIN=demo.example\n")
            res2 = subprocess.run(
                [sys.executable, str(ROOT / "cli/state.py"), "--resolve-data-dir", tmp],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(res2.stdout.strip(), tmp)

    def test_validators_and_sslip_helpers(self):
        self.assertTrue(state.is_valid_domain("myserver.example.com"))
        self.assertFalse(state.is_valid_domain("example.com"))
        self.assertFalse(state.is_valid_domain("not a domain"))
        self.assertEqual(state.ip_to_sslip("203.0.113.10"), "203-0-113-10.sslip.io")
        self.assertTrue(state.is_temp_domain("203-0-113-10.sslip.io"))
        self.assertTrue(state.is_temp_domain("203-0-113-10.nip.io"))
        self.assertFalse(state.is_temp_domain("shop.example.com"))
        self.assertTrue(state.is_valid_github_user("octocat"))
        self.assertFalse(state.is_valid_github_user("-bad"))
        self.assertTrue(state.is_valid_linux_user("admin"))
        self.assertFalse(state.is_valid_linux_user("root"))
        self.assertTrue(state.is_valid_pg_ident("my_shop_1"))
        self.assertFalse(state.is_valid_pg_ident("a;DROP"))
        self.assertTrue(state.is_valid_bucket("my-bucket.1"))
        self.assertFalse(state.is_valid_bucket("127.0.0.1"))
        self.assertFalse(state.is_valid_bucket("a..b"))

        # SSH pubkey validator
        self.assertTrue(state.is_valid_ssh_pubkey("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKey user@host"))
        self.assertFalse(state.is_valid_ssh_pubkey("ssh-ed25519 AAAA\nssh-ed25519 BBBB"))
        self.assertFalse(state.is_valid_ssh_pubkey("not-a-key"))

        # Repo spec validator blocks option injection & traversal
        self.assertTrue(state.is_valid_repo_spec("octocat/workspace"))
        self.assertTrue(state.is_valid_repo_spec("https://github.com/octocat/workspace.git"))
        self.assertTrue(state.is_valid_repo_spec("git@github.com:octocat/workspace.git"))
        self.assertFalse(state.is_valid_repo_spec("--upload-pack=evil/repo"))
        self.assertFalse(state.is_valid_repo_spec("../etc/passwd"))
        self.assertFalse(state.is_valid_repo_spec("owner/repo;rm -rf /"))

    def test_catalog_4_layers_and_backward_compatible_presets(self):
        self.assertEqual(state.PRESETS["app"], state.PRESETS["standard"])
        self.assertEqual(state.PRESETS["base"], state.PRESETS["docker-only"])
        self.assertEqual(state.PRESETS["full"], state.PRESETS["maximum"])
        self.assertIn("openship", state.PRESETS["lite"])
        self.assertNotIn("rustfs", state.PRESETS["lite"])
        self.assertEqual(state.PRESETS["docker-only"], [])

        cli_ids = {t.id for t in catalog.tools_by_layer("cli", include_conditional=True)}
        self.assertTrue({"claude", "codex", "opencode", "agy", "agy-swap"}.issubset(cli_ids))
        self.assertFalse(catalog.get_tool("happy").needs_private_net)
        for net_id in ("t3code", "hermes", "openclaw"):
            self.assertTrue(catalog.get_tool(net_id).needs_private_net)
        skills_ids = {t.id for t in catalog.tools_by_layer("skills")}
        self.assertEqual(skills_ids, {"skillshare", "rtk"})

    def test_ram_guardrails_math_scales_cleanly_across_vps_sizes(self):
        # Real 2 GB VPS (MemTotal ~1968 MiB) still reserves 512 MiB for OS/SSH
        g2 = state.compute_ram_guardrails(1968, 2048, cpu_count=2)
        self.assertEqual(g2["reserve_mb"], 512)
        self.assertEqual(g2["mem_max_mb"], 1456)
        self.assertEqual(g2["cpu_quota_pct"], 180)
        self.assertGreater(g2["swap_max_mb"], 0)
        self.assertIn("dockerd|containerd", g2["earlyoom_args"])
        self.assertNotIn("herdr", g2["earlyoom_args"])

        # Zero swap + extra avoid daemon
        g4 = state.compute_ram_guardrails(4096, 0, cpu_count=4, avoid_extra="my-daemon")
        self.assertEqual(g4["swap_max_mb"], 0)
        self.assertEqual(g4["cpu_quota_pct"], 360)
        self.assertIn("my-daemon", g4["earlyoom_args"])

        # Tiny 1 GB VPS clamps safely
        g1 = state.compute_ram_guardrails(1024, 1024, cpu_count=1)
        self.assertEqual(g1["reserve_mb"], 256)
        self.assertEqual(g1["mem_max_mb"], 768)

        # Malformed EARLYOOM_AVOID_EXTRA values must be rejected (no shell injection)
        for bad in ("bad;cmd", "a|b", "$(id)", 'foo"bar', "a b"):
            gb = state.compute_ram_guardrails(4096, 2048, cpu_count=2, avoid_extra=bad)
            self.assertNotIn(bad, gb["earlyoom_args"])
            self.assertIn("dockerd|containerd", gb["earlyoom_args"])

    def test_data_dir_resolution_local_first_and_fail_closed_conf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_dir = root / "opt-serverup"
            repo_dir.mkdir()
            data_dir = root / "home-alice-server"
            data_dir.mkdir()
            conf = root / "server.conf"
            conf.write_text(f"SERVERUP_DATA_DIR={data_dir}\nSERVERUP_USER=alice\n")
            conf.chmod(0o644)

            with patch.object(state, "REPO_ROOT", repo_dir), patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SERVERUP_DATA_DIR", None)
                # Empty repo_dir resolves SERVERUP_DATA_DIR from server.conf
                self.assertEqual(state.resolve_data_dir(repo_dir, conf_path=conf), data_dir)

                # Once local .env exists, local-first precedence wins over server.conf
                (repo_dir / ".env").write_text("SERVER_DOMAIN=demo.example\n")
                self.assertEqual(state.resolve_data_dir(repo_dir, conf_path=conf), repo_dir)
                (repo_dir / ".env").unlink()

                # Valid SERVERUP_DATA_DIR env override works; relative/symlink overrides fail closed
                with patch.dict(os.environ, {"SERVERUP_DATA_DIR": str(data_dir)}):
                    self.assertEqual(state.resolve_data_dir(repo_dir, conf_path=conf), data_dir)
                with patch.dict(os.environ, {"SERVERUP_DATA_DIR": "relative/path"}):
                    with self.assertRaises(RuntimeError):
                        state.resolve_data_dir(repo_dir, conf_path=conf)

            # Symlinked server.conf, world-writable conf, symlinked DATA_DIR, root user all fail closed
            sym_conf = root / "sym.conf"
            sym_conf.symlink_to(conf)
            with self.assertRaises(RuntimeError):
                state.read_server_conf(sym_conf, check_root_owner=False)

            bad_conf = root / "bad.conf"
            bad_conf.write_text(f"SERVERUP_DATA_DIR={data_dir}\n")
            bad_conf.chmod(0o666)
            with self.assertRaises(RuntimeError):
                state.read_server_conf(bad_conf, check_root_owner=False)

            sym_data = root / "sym-data"
            sym_data.symlink_to(data_dir)
            sym_data_conf = root / "symdata.conf"
            sym_data_conf.write_text(f"SERVERUP_DATA_DIR={sym_data}\nSERVERUP_USER=alice\n")
            sym_data_conf.chmod(0o644)
            with self.assertRaises(RuntimeError):
                state.read_server_conf(sym_data_conf, check_root_owner=False)

            root_user_conf = root / "rootuser.conf"
            root_user_conf.write_text(f"SERVERUP_DATA_DIR={data_dir}\nSERVERUP_USER=root\n")
            root_user_conf.chmod(0o644)
            with self.assertRaises(RuntimeError):
                state.read_server_conf(root_user_conf, check_root_owner=False)

            # get_server_user prioritizes root-owned server.conf over user-writable state.json
            state.save_server_state(data_dir, {"role": "agents", "user": "attacker"})
            self.assertEqual(state.get_server_user(data_dir, conf_path=conf), "alice")

    def test_hash_bcrypt_passes_password_via_stdin_not_argv(self):
        with patch.object(state.shutil, "which", side_effect=lambda b: "/usr/bin/htpasswd" if b == "htpasswd" else None), \
             patch.object(state.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "admin:$2y$10$hash\n", "")) as mrun:
            out = state.hash_bcrypt_user("admin", "SuperSecret123!")
            self.assertEqual(out, "admin:$2y$10$hash")
            argv = mrun.call_args.args[0]
            self.assertIn("-niB", argv)
            self.assertNotIn("SuperSecret123!", argv)
            self.assertEqual(mrun.call_args.kwargs.get("input"), "SuperSecret123!")

    def test_workspace_two_phase_and_apply_ai_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home" / "alice"
            ws = home / "Workspace"
            ws.mkdir(parents=True)
            (ws / "install.sh").write_text("#!/bin/sh\necho hi\n")
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / ".env").write_text("COMPOSE_PROFILES=openship,sso\n")

            # Declining confirmation must NOT execute workspace-run-installer
            with patch.object(agents, "ensure_gh_auth", return_value=True) as m_gh, \
                 patch.object(agents, "get_user_home", return_value=home), \
                 patch.object(agents, "_run_agents_sh") as m_sh, \
                 patch.object(agents.ui, "confirm", return_value=False):
                ok = agents.link_workspace_two_phase(root, "alice", "alice/workspace", interactive=True)
                self.assertTrue(ok)
                m_gh.assert_called_once_with("alice")
                cmds = [c.args[1][0] for c in m_sh.call_args_list]
                self.assertEqual(cmds, ["workspace-clone"])

            # Symlinked install.sh must never execute even when confirm=True
            (ws / "install.sh").unlink()
            (ws / "real.sh").write_text("#!/bin/sh\n")
            (ws / "install.sh").symlink_to(ws / "real.sh")
            with patch.object(agents, "get_user_home", return_value=home), \
                 patch.object(agents, "_run_agents_sh") as m_sh, \
                 patch.object(agents.ui, "confirm", return_value=True):
                agents.link_workspace_two_phase(root, "alice", "https://github.com/alice/ws.git", has_skillshare=True, interactive=True)
                cmds = [c.args[1][0] for c in m_sh.call_args_list]
                self.assertEqual(cmds, ["workspace-clone", "skillshare-sync"])

            # Partial tool failure continues & preserves legacy web role -> role="full"
            def fake_agents_sh(_root, args, **_kw):
                if args[0] == "install" and args[2] == "codex":
                    raise RuntimeError("npm failed")
                return subprocess.CompletedProcess(args, 0, "", "")

            with patch.object(agents, "_run_agents_sh", side_effect=fake_agents_sh):
                installed, failed = agents.apply_ai_setup(root, data_dir, "alice", ["claude", "codex"], interactive=False)
                self.assertEqual(installed, ["claude"])
                self.assertEqual(failed, ["codex"])
                st = state.load_server_state(data_dir)
                self.assertEqual(st["role"], "full")
                self.assertTrue(st["web_enabled"])

    def test_onboard_role_matrix_and_user_enforcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            alice_home = root / "home" / "alice"
            alice_home.mkdir(parents=True)

            # 1) agents role with no non-root user fails closed (returns 1)
            pf_clean = {"os_supported": True, "dpkg_dirty": False, "podman_detected": False}
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_clean), \
                 patch.object(onboard, "_resolve_target_user", return_value=""):
                rc = onboard.run_onboard(root, role="agents", non_interactive=True)
                self.assertEqual(rc, 1)

            # 2) security role runs harden.sh only (no docker.sh, compose_up, or apply_ai_setup)
            cmds_seen = []
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_clean), \
                 patch.object(onboard, "_resolve_target_user", return_value=""), \
                 patch.object(onboard, "run_cmd", side_effect=lambda cmd, **_kw: cmds_seen.append(" ".join(cmd))), \
                 patch.object(onboard, "compose_up") as m_up, \
                 patch.object(onboard, "apply_ai_setup") as m_ai, \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc = onboard.run_onboard(root, role="security", non_interactive=True)
                self.assertEqual(rc, 0)
                self.assertTrue(any("system/harden.sh" in c for c in cmds_seen))
                self.assertFalse(any("system/docker.sh" in c for c in cmds_seen))
                m_up.assert_not_called()
                m_ai.assert_not_called()

            # 3) web + docker-only (alias `base`) installs docker.sh, skips compose_up & routes.sh
            cmds_web = []
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=pf_clean), \
                 patch.object(onboard, "_resolve_target_user", return_value="alice"), \
                 patch.object(onboard, "get_user_home", return_value=alice_home), \
                 patch.object(onboard, "run_cmd", side_effect=lambda cmd, **_kw: cmds_web.append(" ".join(cmd))), \
                 patch.object(onboard, "compose_up") as m_up, \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc = onboard.run_onboard(root, role="web", preset="base", non_interactive=True)
                self.assertEqual(rc, 0)
                self.assertTrue(any("system/docker.sh" in c for c in cmds_web))
                self.assertFalse(any("system/routes.sh" in c for c in cmds_web))
                m_up.assert_not_called()

            # 4) _folders_for_role matches spec
            self.assertEqual(onboard._folders_for_role("security", False), ["Server"])
            self.assertEqual(onboard._folders_for_role("web", False), ["Server", "Github"])
            self.assertEqual(onboard._folders_for_role("agents", True), ["Server", "Github", "Workspace"])

    def test_self_update_git_and_non_git_preserve_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "cli").mkdir()
            (repo / "cli/__init__.py").write_text('VERSION = "4.1.0"\n')
            (repo / "cli/main.py").write_text("#!/usr/bin/env python3\n")
            (repo / "system").mkdir()
            (repo / "stack/backup").mkdir(parents=True)
            (repo / "stack/backup/backup-failure.py").write_text("#!/usr/bin/env python3\n")
            (repo / "install.sh").write_text("#!/usr/bin/env bash\n")

            # Read-only repo requires root
            with patch.object(menus.os, "access", return_value=False), \
                 patch.object(menus, "require_root", return_value=False):
                self.assertEqual(menus.action_self_update(repo), 1)

            # Writable PC repo updates WITHOUT requiring root + supports pinned tag (--to v4.2.0)
            calls = []
            def fake_git(cmd, **_kw):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(menus, "require_root", side_effect=AssertionError("should not require root on writable PC dir")), \
                 patch.object(menus, "run_cmd", side_effect=fake_git):
                self.assertEqual(menus.action_self_update(repo, target_ref="v4.2.0"), 0)
            self.assertTrue(any("fetch" in c and "v4.2.0" in c for c in calls))
            self.assertTrue(any("checkout" in c and "--detach" in c and "FETCH_HEAD" in c for c in calls))

            # Malformed ref rejected before running git
            self.assertEqual(menus.action_self_update(repo, target_ref="--upload-pack=evil"), 1)

            # Non-git install preserves runtime .env, state.json, caddy/ while updating code & chmod backup-failure.py
            (repo / ".git").rmdir()
            (repo / ".env").write_text("KEEP=1\n")
            (repo / "state.json").write_text('{"role":"web"}\n')
            (repo / "caddy").mkdir()
            (repo / "caddy/Caddyfile").write_text("# custom\n")
            def fake_clone(cmd, **_kw):
                dst = Path(cmd[-1])
                (dst / "cli").mkdir(parents=True)
                (dst / "cli/__init__.py").write_text('VERSION = "4.2.0"\n')
                (dst / "cli/main.py").write_text("#!/usr/bin/env python3\n# updated\n")
                (dst / "stack/backup").mkdir(parents=True)
                (dst / "stack/backup/backup-failure.py").write_text("#!/usr/bin/env python3\n")
                (dst / "install.sh").write_text("#!/usr/bin/env bash\n")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            with patch.object(menus, "run_cmd", side_effect=fake_clone):
                self.assertEqual(menus.action_self_update(repo), 0)
            self.assertEqual((repo / ".env").read_text(), "KEEP=1\n")
            self.assertEqual((repo / "caddy/Caddyfile").read_text(), "# custom\n")
            self.assertIn("# updated", (repo / "cli/main.py").read_text())
            self.assertTrue(bool((repo / "cli/main.py").stat().st_mode & 0o111))
            self.assertTrue(bool((repo / "stack/backup/backup-failure.py").stat().st_mode & 0o111))

    def test_configured_detection_legacy_inference_and_dynamic_menu(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertFalse(state.is_server_configured(d))

            # Security-only state.json -> 4 top-level options (features, health, settings, exit)
            state.save_server_state(d, {"role": "security", "web_enabled": False, "agents_enabled": False})
            self.assertTrue(state.is_server_configured(d))
            self.assertEqual(state.infer_server_role(d), "security")
            sec_keys = [o[0] for o in main.build_main_menu_options(d)]
            self.assertEqual(sec_keys, ["features", "health", "settings", "exit"])

            # Agents-only -> card + ai + features + health + settings + exit (no web)
            state.save_server_state(d, {"role": "agents", "web_enabled": False, "agents_enabled": True})
            ai_keys = [o[0] for o in main.build_main_menu_options(d)]
            self.assertEqual(ai_keys, ["card", "ai", "features", "health", "settings", "exit"])

            # Full -> all 6 groups + exit
            state.save_server_state(d, {"role": "full", "web_enabled": True, "agents_enabled": True})
            full_keys = [o[0] for o in main.build_main_menu_options(d)]
            self.assertEqual(full_keys, ["card", "web", "ai", "features", "health", "settings", "exit"])

        # Legacy .env without state.json infers web when profiles active
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / ".env").write_text("COMPOSE_PROFILES=openship,sso\n")
            self.assertTrue(state.is_server_configured(d))
            self.assertEqual(state.infer_server_role(d), "web")

    def test_cli_parser_supports_v4_and_legacy_flags(self):
        parser = main.build_parser()
        a1 = parser.parse_args(["--onboard", "--role", "agents", "--user", "cameron", "--non-interactive"])
        self.assertEqual((a1.role, a1.user, a1.non_interactive), ("agents", "cameron", True))
        a2 = parser.parse_args(["--onboard", "--preset", "app", "--non-interactive"])
        self.assertEqual(a2.preset, "app")
        a3 = parser.parse_args(["update"])
        self.assertEqual(a3.command, "update")

    def test_env_backfill_secret_gen_and_bcrypt_single_quoting(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            (work / ".env").write_text("SERVER_DOMAIN=demo.example\n", encoding="utf-8")
            env_path = state.ensure_env_file(work)
            state.ensure_secrets(env_path)
            state.set_env_vars(env_path, {"TINYAUTH_USERS": "admin:$2y$10$abcdef1234567890"})

            raw = env_path.read_text(encoding="utf-8")
            self.assertNotIn("CHANGE_TO_", raw)
            self.assertIn("TINYAUTH_USERS='admin:$2y$10$abcdef1234567890'", raw)
            parsed = state.read_env(env_path)
            self.assertEqual(parsed["TINYAUTH_USERS"], "admin:$2y$10$abcdef1234567890")
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)

    def test_user_config_upsert_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "serverup" / "config.json"
            data = state.load_user_config(cfg_file)
            data["lang"] = "ru"
            state.upsert_server(data, name="eu-1", host="1.2.3.4", user="admin", port=22, domain="1-2-3-4.sslip.io")
            state.upsert_server(data, name="eu-1", host="1.2.3.4", user="admin", port=22, domain="shop.example.com")
            state.save_user_config(data, cfg_file)
            loaded = state.load_user_config(cfg_file)
            self.assertEqual(loaded["lang"], "ru")
            self.assertEqual(len(loaded["servers"]), 1)
            self.assertEqual(loaded["servers"][0]["domain"], "shop.example.com")
            self.assertEqual(cfg_file.stat().st_mode & 0o777, 0o600)

    def test_normalize_profiles_auto_includes_sso_for_passkeys(self):
        self.assertEqual(state.normalize_profiles(["openship", "passkeys", "unknown"]), ["openship", "passkeys", "sso"])

    def test_detect_ram_mb_and_swap_mb(self):
        with tempfile.TemporaryDirectory() as tmp:
            meminfo = Path(tmp) / "meminfo"
            meminfo.write_text("MemTotal:        2015232 kB\nSwapTotal:       2097152 kB\n", encoding="utf-8")
            self.assertEqual(state.detect_ram_mb(meminfo), 1968)
            self.assertEqual(state.detect_swap_mb(meminfo), 2048)

    def test_redacted_report_contains_zero_secrets_domains_or_workspace_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / ".env").write_text(
                "SERVER_DOMAIN=secret-company.example\n"
                "COMPOSE_PROFILES=openship,sso,postgres\n"
                "POSTGRES_PASSWORD=super_secret_password_999\n"
                "TELEGRAM_BOT_TOKEN=123456:SECRET_TG_TOKEN\n",
                encoding="utf-8",
            )
            state.save_server_state(work, {
                "role": "full",
                "user": "secretuser",
                "shell_style": "nerd",
                "ai_tools": ["claude", "skillshare"],
                "workspace_repo": "secretuser/private-workspace",
            })
            report_path = actions.generate_redacted_report(work)
            self.assertEqual(report_path.stat().st_mode & 0o777, 0o600)
            body = report_path.read_text(encoding="utf-8")
            for forbidden in ("secret-company.example", "super_secret_password_999", "SECRET_TG_TOKEN", "secretuser", "private-workspace"):
                self.assertNotIn(forbidden, body)
            self.assertIn("domain_mode: custom", body)
            self.assertIn("role: full", body)
            self.assertIn("ai_tools_count: 2", body)

    def test_remote_tarball_excludes_runtime_secrets_openspec_and_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp) / "repo"
            fake_repo.mkdir()
            (fake_repo / "compose.yml").write_text("name: serverup\n")
            (fake_repo / ".env").write_text("SECRET=1\n")
            (fake_repo / "state.json").write_text('{"role":"full"}\n')
            (fake_repo / ".age-identity").write_text("AGE-SECRET-KEY-1\n")
            (fake_repo / ".git").mkdir()
            (fake_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
            (fake_repo / "openspec").mkdir()
            (fake_repo / "openspec" / "config.yaml").write_text("schema: verified-spec\n")
            (fake_repo / "credentials").mkdir()
            (fake_repo / "credentials" / "db.env").write_text("PASS=1\n")
            (fake_repo / "backups").mkdir()
            (fake_repo / "backups" / "dump.age").write_text("data\n")

            archive = Path(tmp) / "out.tar.gz"
            remote._build_repo_tarball(fake_repo, archive)
            with tarfile.open(archive, "r:gz") as tar:
                names = set(tar.getnames())
            self.assertIn("compose.yml", names)
            for forbidden in (".env", "state.json", ".age-identity", ".git", "credentials", "backups", "openspec"):
                self.assertFalse(any(n == forbidden or n.startswith(forbidden + "/") for n in names), f"Leaked {forbidden}")

    def test_ui_unpack_and_ansi_visible_len(self):
        self.assertEqual(ui._unpack_option(("a", "Title")), ("a", "Title", ""))
        self.assertEqual(ui._unpack_option(("a", "Title", "Hint")), ("a", "Title", "Hint"))
        self.assertEqual(ui._visible_len("\033[36mhello\033[0m"), 5)

    def test_sysinfo_passport_motd_and_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            os_rel = root / "os-release"
            os_rel.write_text('PRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\nVERSION_ID="24.04"\n', encoding="utf-8")
            cpuinfo = root / "cpuinfo"
            cpuinfo.write_text("processor : 0\nmodel name : AMD EPYC 7763 64-Core Processor\n", encoding="utf-8")
            meminfo = root / "meminfo"
            meminfo.write_text("MemTotal: 2048000 kB\nMemAvailable: 1536000 kB\nSwapTotal: 2097152 kB\n", encoding="utf-8")

            with patch.object(sysinfo, "_detect_virt", return_value="kvm"), \
                 patch.object(sysinfo, "_probe_local_ip", side_effect=lambda fam: "203.0.113.10" if fam == "4" else ""):
                info = sysinfo.collect_server_passport(os_release=os_rel, cpuinfo=cpuinfo, meminfo=meminfo, root_path=tmp)
            self.assertEqual(info["os"], "Ubuntu 24.04.1 LTS")
            self.assertIn("AMD EPYC", str(info["cpu_model"]))
            self.assertEqual(info["virt"], "kvm")
            self.assertEqual(info["ipv4"], "203.0.113.10")
            self.assertFalse(info["ipv6"])

            for lang in ("en", "ru"):
                rows = sysinfo.format_passport_lines(info, lang=lang)
                text = "\n".join(rows)
                self.assertIsNone(_EMOJI_RE.search(text), f"Emoji in passport ({lang})")
                self.assertIn("203.0.113.10", text)
                self.assertGreaterEqual(len(rows), 6)  # 5 rows + low-RAM hint

            # Graceful unknown degradation when system files are missing
            missing = root / "does-not-exist"
            with patch.object(sysinfo, "_detect_virt", return_value="unknown"), \
                 patch.object(sysinfo, "_probe_local_ip", return_value=""):
                empty = sysinfo.collect_server_passport(os_release=missing, cpuinfo=missing, meminfo=missing, root_path=tmp)
            self.assertEqual(empty["ram_total_mb"], 0)
            self.assertIn("unknown", "\n".join(sysinfo.format_passport_lines(empty, "en")))

            # MOTD text has zero emojis
            motd = sysinfo.render_motd_text("en")
            self.assertIn("serverup", motd)
            self.assertIsNone(_EMOJI_RE.search(motd))

            # Benchmark validates mode, stops on curl error (unlinking temp file), and supports YABS
            with self.assertRaises(ValueError):
                sysinfo.run_benchmark("invalid")
            with patch.object(sysinfo.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as mrun:
                self.assertEqual(sysinfo.run_benchmark("quick"), 0)
                self.assertEqual(mrun.call_count, 2)
                self.assertIn("https://bench.sh", mrun.call_args_list[0].args[0])
            with patch.object(sysinfo.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as mrun_full:
                self.assertEqual(sysinfo.run_benchmark("full"), 0)
                self.assertIn("https://yabs.sh", mrun_full.call_args_list[0].args[0])
            seen_tmp: list[Path] = []
            def fake_curl_fail(cmd, **_kw):
                seen_tmp.append(Path(cmd[-1]))
                return subprocess.CompletedProcess(cmd, 22, "", "404")
            with patch.object(sysinfo.subprocess, "run", side_effect=fake_curl_fail) as mfail:
                self.assertEqual(sysinfo.run_benchmark("quick"), 22)
                self.assertEqual(mfail.call_count, 1)
                self.assertFalse(seen_tmp[0].exists())

    def test_v41_validators_security_state_and_ai_catalog(self):
        # Folder name validator
        for good in ("Github", "Gitlab", "Projects", "My_Code.1", "dev-apps"):
            self.assertTrue(catalog.is_valid_folder_name(good), good)
        for bad in ("", ".", "..", "Server", "server", "Workspace", "a/b", "-bad", "my code"):
            self.assertFalse(catalog.is_valid_folder_name(bad), bad)

        # Custom SSH port validator
        for good_p in ("22", "1024", "2222", "65535"):
            self.assertTrue(catalog.is_valid_custom_ssh_port(good_p), good_p)
        for bad_p in ("0", "80", "443", "1023", "65536", "abc"):
            self.assertFalse(catalog.is_valid_custom_ssh_port(bad_p), bad_p)

        # _folders_for_role keeps security Server-only even with custom projects_dir
        self.assertEqual(onboard._folders_for_role("security", False, "Gitlab"), ["Server"])
        self.assertEqual(onboard._folders_for_role("web", False, "Gitlab"), ["Server", "Gitlab"])
        self.assertEqual(onboard._folders_for_role("agents", True, "Projects"), ["Server", "Projects", "Workspace"])

        # Canonical state.json --security-json CLI helper
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            state.save_server_state(d, {
                "role": "security",
                "ips_engine": "crowdsec",
                "ssh_auth_mode": "password",
                "ssh_tailscale_only": False,
                "ssh_port": 2222,
                "sudo_mode": "password",
                "projects_dir": "Gitlab",
                "motd_enabled": True,
            })
            res = subprocess.run(
                [sys.executable, str(ROOT / "cli/state.py"), "--security-json", str(d)],
                capture_output=True, text=True, check=True,
            )
            sec = json.loads(res.stdout)
            self.assertEqual(sec["ips_engine"], "crowdsec")
            self.assertEqual(sec["ssh_auth_mode"], "password")
            self.assertEqual(sec["ssh_port"], 2222)
            self.assertEqual(sec["projects_dir"], "Gitlab")
            self.assertTrue(sec["motd_enabled"])

            # Absent ssh_port returns 0 so harden.sh does not force port 22 on non-22 hosts
            state.save_server_state(d, {"role": "security"})
            sec_default = state.get_security_settings(d)
            self.assertEqual(sec_default["ssh_port"], 0)
            self.assertEqual(sec_default["ips_engine"], "fail2ban")

        # Background AI tools strictly bind loopback / local gateway
        bg = {t.id: t for t in catalog.background_tools()}
        self.assertEqual(set(bg), {"t3code", "opencode", "hermes", "openclaw"})
        self.assertIn("127.0.0.1", bg["t3code"].service_cmd)
        self.assertIn("127.0.0.1", bg["opencode"].service_cmd)
        self.assertIn("loopback", bg["openclaw"].service_cmd)
        self.assertEqual(bg["hermes"].service_cmd, ("gateway", "run"))

    def test_lynis_summary_parser_and_ai_uninstall_preserves_data(self):
        # Real Lynis stdout format (integer BEFORE progress bar)
        sample_out = (
            "  Hardening index : 68 [##############      ]\n"
            "  * Install a PAM module for password strength testing\n"
            "  ! Found pending security updates\n"
        )
        score, sugg = menus.parse_lynis_summary(sample_out, report_path=Path("/nonexistent"))
        self.assertEqual(score, "68")
        self.assertEqual(len(sugg), 2)

        # Fallback to /var/log/lynis-report.dat
        with tempfile.TemporaryDirectory() as tmp:
            dat = Path(tmp) / "lynis-report.dat"
            dat.write_text("lynis_version=3.0.9\nhardening_index=74\n", encoding="utf-8")
            score2, _ = menus.parse_lynis_summary("no score on stdout", report_path=dat)
            self.assertEqual(score2, "74")

        # apply_ai_setup passes configured projects_dir & action_uninstall_tool updates state.json cleanly
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            state.save_server_state(data_dir, {"role": "agents", "projects_dir": "Gitlab", "ai_tools": ["claude", "t3code"]})
            seen = []
            with patch.object(agents, "_run_agents_sh", side_effect=lambda _r, a, **_k: seen.append(a)):
                agents.apply_ai_setup(root, data_dir, "alice", [], interactive=False)
            self.assertIn(["foundation", "alice", "--projects-dir", "Gitlab"], seen)

            with patch.object(agents, "get_user_home", return_value=None), \
                 patch.object(agents.ui, "select", return_value="t3code"), \
                 patch.object(agents.ui, "confirm", return_value=True), \
                 patch.object(agents, "_run_agents_sh") as m_un:
                agents.action_uninstall_tool(root, data_dir, "alice")
                m_un.assert_called_once_with(root, ["uninstall", "alice", "t3code"], capture=True)
            st = state.load_server_state(data_dir)
            self.assertEqual(st["ai_tools"], ["claude"])

            # action_manage_services dispatches enable when off and disable when active
            svc_calls = []
            with patch.object(agents, "get_user_home", return_value=None), \
                 patch.object(agents, "detect_installed_tools", return_value=[]), \
                 patch.object(agents, "get_service_state", side_effect=["off", "off", "active", "active", "off"]), \
                 patch.object(agents.ui, "select", side_effect=["t3code", "t3code", "back"]), \
                 patch.object(agents.ui, "confirm", return_value=True), \
                 patch.object(agents, "_run_agents_sh", side_effect=lambda _r, a, **_k: svc_calls.append(a)):
                state.save_server_state(data_dir, {"role": "agents", "ai_tools": ["t3code"]})
                agents.action_manage_services(root, data_dir, "alice")
            self.assertEqual(svc_calls, [
                ["service", "alice", "t3code", "enable"],
                ["service", "alice", "t3code", "disable"],
            ])

    def test_local_ssh_setup_tailscale_password_and_custom_port_flows(self):
        # 1) Tailscale unconfirmed -> NEVER calls ssh.sh harden, returns tailscale_only=False
        cmds_ts_fail = []
        with patch.object(onboard, "_ssh_is_hardened", return_value=False), \
             patch.object(onboard, "_detect_ssh_port", return_value="22"), \
             patch.object(onboard.ui, "confirm", side_effect=[True, False]), \
             patch.object(onboard.ui, "prompt_text", return_value="alice"), \
             patch.object(onboard.ui, "select", side_effect=["tailscale", "nopasswd", "skip"]), \
             patch.object(onboard, "_run_provision_with_stdin") as m_prov, \
             patch.object(onboard, "install_tailscale", return_value=True) as m_ts, \
             patch.object(onboard, "_detect_tailscale_ipv4", return_value="100.64.0.9"), \
             patch.object(onboard, "run_cmd", side_effect=lambda c, **_k: cmds_ts_fail.append(c)):
            res = onboard._local_ssh_setup(ROOT, "alice")
            self.assertFalse(res["tailscale_only"])
            self.assertFalse(res["changed"])
            m_ts.assert_called_once_with(ssh=True)
            self.assertIn("--no-key", m_prov.call_args.args[1])
            self.assertFalse(any("harden" in c for c in cmds_ts_fail))

        # 2) Tailscale confirmed -> calls harden --auth-mode tailscale --verified & sets tailscale_only=True
        cmds_ts_ok = []
        with patch.object(onboard, "_ssh_is_hardened", return_value=False), \
             patch.object(onboard, "_detect_ssh_port", return_value="22"), \
             patch.object(onboard.ui, "confirm", side_effect=[True, True]), \
             patch.object(onboard.ui, "prompt_text", return_value="alice"), \
             patch.object(onboard.ui, "select", side_effect=["tailscale", "nopasswd"]), \
             patch.object(onboard, "_run_provision_with_stdin"), \
             patch.object(onboard, "install_tailscale", return_value=True), \
             patch.object(onboard, "_detect_tailscale_ipv4", return_value="100.64.0.9"), \
             patch.object(onboard, "run_cmd", side_effect=lambda c, **_k: cmds_ts_ok.append(c)):
            res = onboard._local_ssh_setup(ROOT, "alice")
            self.assertTrue(res["tailscale_only"])
            self.assertTrue(res["changed"])
            self.assertEqual(res["auth_mode"], "tailscale")
            self.assertTrue(any("--auth-mode" in c and "tailscale" in c and "--verified" in c for c in cmds_ts_ok))

        # 3) Password mode + revert custom port (2222 -> 22): password via stdin only, stage-password + stage-port + harden
        cmds_pw = []
        with patch.object(onboard, "_ssh_is_hardened", return_value=False), \
             patch.object(onboard, "_detect_ssh_port", return_value="2222"), \
             patch.object(onboard.ui, "confirm", side_effect=[True, True]), \
             patch.object(onboard.ui, "prompt_text", side_effect=["alice", "Str0ngPass!", "Str0ngPass!", "22"]), \
             patch.object(onboard.ui, "select", return_value="password"), \
             patch.object(onboard.ui, "pause"), \
             patch.object(onboard, "detect_public_ipv4", return_value="203.0.113.5"), \
             patch.object(onboard, "_run_provision_with_stdin") as m_prov, \
             patch.object(onboard, "run_cmd", side_effect=lambda c, **_k: (cmds_pw.append(c), subprocess.CompletedProcess(c, 0, "", ""))[1]):
            res = onboard._local_ssh_setup(ROOT, "alice")
            prov_args, prov_pw = m_prov.call_args.args[1], m_prov.call_args.args[2]
            self.assertEqual(prov_pw, "Str0ngPass!")
            self.assertNotIn("Str0ngPass!", prov_args)
            self.assertIn("--password-stdin", prov_args)
            self.assertTrue(any("stage-password" in c for c in cmds_pw))
            self.assertTrue(any("stage-port" in c and "22" in c and "2222" in c for c in cmds_pw))
            self.assertTrue(any("harden" in c and "--port" in c and "22" in c for c in cmds_pw))
            self.assertEqual(res["ssh_port"], 22)

    def test_action_security_audit_lynis_root_and_on_demand_install(self):
        # Non-root aborts cleanly
        with patch.object(menus, "require_root", return_value=False), \
             patch.object(menus, "run_cmd") as mrun:
            menus.action_security_audit()
            mrun.assert_not_called()

        # When lynis is already installed -> skips apt-get, runs --quick --no-colors
        cmds_present = []
        with patch.object(menus, "require_root", return_value=True), \
             patch.object(menus.shutil, "which", return_value="/usr/sbin/lynis"), \
             patch.object(menus, "run_cmd", side_effect=lambda c, **_k: (cmds_present.append(c), subprocess.CompletedProcess(c, 0, "Hardening index : 72 [####]\n", ""))[1]):
            menus.action_security_audit()
        self.assertEqual(cmds_present, [["lynis", "audit", "system", "--quick", "--no-colors"]])

        # When lynis is absent -> installs from apt (with lock timeout) then runs audit
        cmds_absent = []
        with patch.object(menus, "require_root", return_value=True), \
             patch.object(menus.shutil, "which", return_value=None), \
             patch.object(menus, "run_cmd", side_effect=lambda c, **_k: (cmds_absent.append(c), subprocess.CompletedProcess(c, 0, "Hardening index : 70 [####]\n", ""))[1]):
            menus.action_security_audit()
        self.assertEqual(cmds_absent[0], ["apt-get", "-o", "DPkg::Lock::Timeout=120", "update", "-y"])
        self.assertEqual(cmds_absent[1], ["apt-get", "-o", "DPkg::Lock::Timeout=120", "install", "-y", "lynis"])
        self.assertEqual(cmds_absent[2], ["lynis", "audit", "system", "--quick", "--no-colors"])

    def test_v42_engines_extra_ports_git_refs_hygiene_and_reonboard_preservation(self):
        # Extra port rules accept valid bindings and reject loopback / leading-zero / denylisted ports
        self.assertTrue(catalog.is_valid_extra_port_rule("8443/tcp"))
        self.assertTrue(catalog.is_valid_extra_port_rule("198.51.100.5:9000/udp"))
        for bad in (
            "8080/tcp", "08080/tcp", "02377/tcp", "2377/tcp", "7946/udp", "4789/udp", "3773/tcp", "4096/tcp", "18789/tcp",
            "127.0.0.1:9000/tcp", "0.0.0.0:9000/tcp", "00.0.0.0:9000/tcp", "999.1.1.1:8443/tcp", "80/icmp", "80;rm",
        ):
            self.assertFalse(catalog.is_valid_extra_port_rule(bad), bad)
        self.assertFalse(catalog.is_valid_avoid_extra("\nnode"))
        self.assertTrue(catalog.is_valid_email("admin@demo.example"))
        self.assertFalse(catalog.is_valid_email("a@b.com; rm -rf /"))

        # Git ref validator blocks option injection & traversal
        self.assertTrue(catalog.is_valid_git_ref("v4.2.0"))
        self.assertTrue(catalog.is_valid_git_ref("release/4.2"))
        for bad_ref in ("", "-v", "--upload-pack=x", "a..b", "a//b", "bad ref"):
            self.assertFalse(catalog.is_valid_git_ref(bad_ref), bad_ref)

        # normalize_profiles enforces openship XOR caddy and auto-adds sso for protected UIs
        self.assertEqual(state.normalize_profiles(["openship", "caddy", "whodb"]), ["openship", "whodb", "sso"])
        self.assertEqual(state.normalize_profiles(["openship", "whodb"], deploy_engine="caddy"), ["caddy", "whodb", "sso"])
        self.assertEqual(state.normalize_profiles(["openship", "postgres"], deploy_engine="dokploy"), ["postgres"])

        # upsert_server deduplicates by both name and (host, port)
        cfg = {"servers": []}
        state.upsert_server(cfg, name="prod-1", host="1.2.3.4", user="admin", port=2222)
        state.upsert_server(cfg, name="prod-renamed", host="1.2.3.4", user="admin", port=2222)
        self.assertEqual(len(cfg["servers"]), 1)
        self.assertEqual(cfg["servers"][0]["name"], "prod-renamed")

        # Parser supports --engine, --preset lean, and update --to <ref> without colliding with --version
        parser = main.build_parser()
        a_eng = parser.parse_args(["--onboard", "--role", "web", "--engine", "caddy", "--preset", "lean"])
        self.assertEqual((a_eng.engine, a_eng.preset), ("caddy", "lean"))
        a_upd = parser.parse_args(["update", "--to", "v4.2.0"])
        self.assertEqual((a_upd.command, a_upd.target_ref), ("update", "v4.2.0"))

        # run_docker_hygiene prunes ONLY serverup containers (label=, NEVER label!=)
        hygiene_cmds = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {"SERVER_HYGIENE_LOCK": str(root / "h.lock"), "SERVER_BACKUP_LOCK_FILE": str(root / "b.lock")}), \
                 patch.object(actions.subprocess, "run", side_effect=lambda cmd, **_kw: (hygiene_cmds.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1]):
                actions.run_docker_hygiene(root)
        prune_cmd = next(c for c in hygiene_cmds if c[:3] == ["docker", "container", "prune"])
        self.assertIn("label=com.docker.compose.project=serverup", prune_cmd)
        self.assertNotIn("label!=com.docker.compose.project=serverup", prune_cmd)

        # Re-onboarding preserves existing custom TZ and local-first data_dir
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            (root / ".env").write_text("TZ=Europe/Moscow\nSERVER_DOMAIN=my.example.com\n", encoding="utf-8")
            state.save_server_state(root, {"role": "web", "ips_engine": "crowdsec", "projects_dir": "Gitlab", "ai_tools": ["claude"]})
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value={"os_supported": True, "dpkg_dirty": False, "podman_detected": False}), \
                 patch.object(onboard, "_resolve_target_user", return_value=""), \
                 patch.object(onboard, "run_cmd"), \
                 patch.object(onboard, "compose_up"), \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc = onboard.run_onboard(root, role="web", preset="lean", engine="caddy", non_interactive=True)
            self.assertEqual(rc, 0)
            self.assertEqual(state.read_env(root / ".env")["TZ"], "Europe/Moscow")
            self.assertEqual(state.get_deploy_engine(root), "caddy")
            self.assertEqual(state.get_security_settings(root)["ips_engine"], "crowdsec")
            self.assertEqual(state.load_server_state(root)["ai_tools"], ["claude"])

        # Upgrade inference: missing deploy_engine infers openship / caddy / none from COMPOSE_PROFILES
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / ".env").write_text("COMPOSE_PROFILES=openship,sso\n", encoding="utf-8")
            self.assertEqual(state.get_deploy_engine(d), "openship")
            (d / ".env").write_text("COMPOSE_PROFILES=caddy,postgres\n", encoding="utf-8")
            self.assertEqual(state.get_deploy_engine(d), "caddy")
            (d / ".env").write_text("COMPOSE_PROFILES=postgres\n", encoding="utf-8")
            self.assertEqual(state.get_deploy_engine(d), "none")

        # PC Fleet: IdentitiesOnly=yes in ssh opts, add_existing_server dedup, open_remote_server -t on sudo commands
        opts = remote._ssh_base_opts(2222, identity_file="/home/u/.ssh/id_ed25519")
        self.assertIn("IdentitiesOnly=yes", opts)
        self.assertIn("/home/u/.ssh/id_ed25519", opts)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_f = Path(tmp) / "cfg.json"
            with patch.object(remote, "load_user_config", side_effect=lambda: state.load_user_config(cfg_f)), \
                 patch.object(remote, "save_user_config", side_effect=lambda d: state.save_user_config(d, cfg_f)), \
                 patch.object(remote.ui, "prompt_text", side_effect=["203.0.113.9", "prod", "alice", "2222", "prod.example.com"]):
                remote.add_existing_server()
            saved = state.load_user_config(cfg_f)["servers"]
            self.assertEqual(len(saved), 1)
            self.assertEqual((saved[0]["name"], saved[0]["port"]), ("prod", 2222))

        ssh_calls = []
        with patch.object(remote.ui, "select", side_effect=["status", "doctor", "update", "back"]), \
             patch.object(remote.ui, "pause"), \
             patch.object(remote.subprocess, "run", side_effect=lambda cmd, **_kw: ssh_calls.append(cmd)):
            remote.open_remote_server({"name": "prod", "host": "203.0.113.9", "user": "alice", "port": 2222})
        self.assertEqual(len(ssh_calls), 3)
        for cmd in ssh_calls:
            self.assertIn("-t", cmd)
            self.assertIn("--", cmd)

        # Remote option injection rejected before spawning ssh
        with self.assertRaises(ValueError):
            remote.open_remote_server({"name": "bad", "host": "203.0.113.9", "user": "-oProxyCommand=evil", "port": 22})

        # Non-interactive brownfield host with busy :80 + competing firewall falls back safely to none + external
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text(), encoding="utf-8")
            dirty_pf = {
                "os_supported": True, "dpkg_dirty": False, "podman_detected": False,
                "busy_web_ports": [(80, "nginx")], "competing_firewalls": ["firewalld"], "user_docker_ports": [],
            }
            with patch.object(onboard, "require_root", return_value=True), \
                 patch.object(onboard, "collect_preflight", return_value=dirty_pf), \
                 patch.object(onboard, "_resolve_target_user", return_value=""), \
                 patch.object(onboard, "run_cmd"), \
                 patch.object(onboard, "compose_up") as m_up, \
                 patch.object(onboard, "run_doctor", return_value=0), \
                 patch.object(onboard, "show_access_card"):
                rc = onboard.run_onboard(root, role="web", non_interactive=True)
            self.assertEqual(rc, 0)
            m_up.assert_not_called()
            sec = state.get_security_settings(root)
            self.assertEqual(sec["deploy_engine"], "none")
            self.assertEqual(sec["firewall_mode"], "external")


if __name__ == "__main__":
    unittest.main()
