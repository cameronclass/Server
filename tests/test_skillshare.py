"""Unit tests for cli.skillshare (all proxy engines, subdomains, credentials & import safety)."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cli.main  # noqa: F401 — regression guard against circular imports
from cli import menus
from cli.i18n import set_lang
from cli.skillshare import (
    SKILLSHARE_UI_PORT,
    _suggest_skillshare_domains,
    build_caddy_skillshare_snippet,
    build_openship_skillshare_vhost,
    build_traefik_skillshare_yaml,
    clear_skillshare_ui_credentials,
    load_skillshare_ui_credentials,
    save_skillshare_ui_credentials,
    skillshare_ui_access_lines,
    verify_skillshare_web_ui_e2e,
)

ROOT = Path(__file__).resolve().parents[1]


class TestSkillshareHub(unittest.TestCase):
    def setUp(self) -> None:
        set_lang("en")
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_suggest_domains_from_sslip_env(self) -> None:
        (self.data_dir / ".env").write_text("SERVER_DOMAIN=93-184-216-34.sslip.io\n", encoding="utf-8")
        free_dom, custom_dom = _suggest_skillshare_domains(self.data_dir, pub_ip="93.184.216.34")
        self.assertEqual(free_dom, "skills.93-184-216-34.sslip.io")
        self.assertEqual(custom_dom, "")

    def test_suggest_domains_from_custom_domain(self) -> None:
        (self.data_dir / ".env").write_text("SERVER_DOMAIN=panel.example.org\n", encoding="utf-8")
        free_dom, custom_dom = _suggest_skillshare_domains(self.data_dir, pub_ip="93.184.216.34")
        self.assertEqual(free_dom, "skills.93-184-216-34.sslip.io")
        self.assertEqual(custom_dom, "skills.example.org")

    def test_openship_vhost_security_and_acme(self) -> None:
        vhost = build_openship_skillshare_vhost(
            "skills.93-184-216-34.sslip.io",
            "/usr/local/openresty/nginx/conf/sites-enabled/_serverup-skillshare.htpasswd",
        )
        self.assertIn("include openship-ipv6/http.[i]nc;", vhost)
        self.assertIn("include openship-ipv6/https.[i]nc;", vhost)
        self.assertIn("proxy_pass http://127.0.0.1:49180;", vhost)
        self.assertIn('auth_basic "SkillShare";', vhost)
        self.assertIn('proxy_set_header Authorization "";', vhost)
        self.assertIn(f"proxy_pass http://127.0.0.1:{SKILLSHARE_UI_PORT};", vhost)

    def test_traefik_yaml_dokploy_and_coolify(self) -> None:
        dok = build_traefik_skillshare_yaml(
            "skills.example.org", "admin", "$apr1$salt$hash", "172.18.0.1",
            http_ep="web", https_ep="websecure",
        )
        self.assertIn("- web", dok)
        self.assertIn("- websecure", dok)
        self.assertIn("certResolver: letsencrypt", dok)
        self.assertIn("'admin:$apr1$salt$hash'", dok)
        self.assertIn('Authorization: ""', dok)
        self.assertIn(f'url: "http://172.18.0.1:{SKILLSHARE_UI_PORT}"', dok)

        cool = build_traefik_skillshare_yaml(
            "skills.example.org", "admin", "$apr1$salt$hash", "172.19.0.1",
            http_ep="http", https_ep="https",
        )
        self.assertIn("- http", cool)
        self.assertIn("- https", cool)

    def test_caddy_snippet(self) -> None:
        cad = build_caddy_skillshare_snippet("skills.example.org", "admin", "$2a$14$hash", "127.0.0.1")
        self.assertIn("basic_auth {", cad)
        self.assertIn("admin $2a$14$hash", cad)
        self.assertIn(f"reverse_proxy 127.0.0.1:{SKILLSHARE_UI_PORT}", cad)
        self.assertIn("header_up -Authorization", cad)

    def test_credentials_public_and_local_access_card(self) -> None:
        path = save_skillshare_ui_credentials(
            self.data_dir,
            domain="skills.example.org",
            username="admin",
            password="test-secret-value",
            proxy_mode="openship",
        )
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        loaded = load_skillshare_ui_credentials(self.data_dir)
        self.assertEqual(loaded["SKILLSHARE_UI_DOMAIN"], "skills.example.org")

        joined = "\n".join(skillshare_ui_access_lines(self.data_dir))
        self.assertIn("https://skills.example.org", joined)
        self.assertIn("admin", joined)
        self.assertIn("test-secret-value", joined)

        save_skillshare_ui_credentials(
            self.data_dir, domain="", username="", password="", proxy_mode="local",
        )
        local_joined = "\n".join(skillshare_ui_access_lines(self.data_dir))
        self.assertIn(f"-L {SKILLSHARE_UI_PORT}:127.0.0.1:{SKILLSHARE_UI_PORT}", local_joined)

        clear_skillshare_ui_credentials(self.data_dir)
        self.assertEqual(load_skillshare_ui_credentials(self.data_dir), {})
        self.assertEqual(skillshare_ui_access_lines(self.data_dir), [])

    def test_e2e_verifier_enforces_401_then_200_via_stdin(self) -> None:
        calls: list[tuple[list[str], str | None]] = []

        def fake_curl(cmd, **kw):
            calls.append((cmd, kw.get("input")))
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 0, "401", "")
            return subprocess.CompletedProcess(cmd, 0, "200", "")

        ok, detail = verify_skillshare_web_ui_e2e(
            "skills.example.org", "admin", "secret-pw", attempts=1, delay_sec=0, run_fn=fake_curl,
        )
        self.assertTrue(ok, detail)
        self.assertEqual(len(calls), 2)
        # Credentials MUST pass via curl -K - stdin, never on argv
        self.assertNotIn("secret-pw", " ".join(calls[1][0]))
        self.assertIn("-K", calls[1][0])
        self.assertIn("admin:secret-pw", calls[1][1] or "")

    def test_universal_restart_always_and_bash_repair_invariants(self) -> None:
        agents_src = (ROOT / "system/agents.sh").read_text(encoding="utf-8")
        self.assertIn('restart_policy="always"', agents_src)
        self.assertIn("StartLimitIntervalSec=60", agents_src)
        self.assertIn("StartLimitBurst=5", agents_src)
        self.assertIn("SERVERUP_NO_RESTART_ACTIVE", agents_src)
        self.assertIn("LOOPBACK_HOST_URL=http://127.0.0.1:8000", agents_src)

        install_src = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('if [ "\\${1:-}" = "repair" ]', install_src)

    def test_self_update_rolls_back_on_broken_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / "cli").mkdir(parents=True)
            (repo / "system").mkdir(parents=True)
            (repo / "cli/__init__.py").write_text('VERSION = "5.14.0"\n', encoding="utf-8")
            (repo / "cli/main.py").write_text("OK_V1 = True\n", encoding="utf-8")
            (repo / "install.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")

            def broken_clone(cmd, **_kw):
                dst = Path(cmd[-1])
                (dst / "cli").mkdir(parents=True)
                (dst / "system").mkdir(parents=True)
                (dst / "cli/__init__.py").write_text('VERSION = "5.99.0"\n', encoding="utf-8")
                (dst / "cli/main.py").write_text("raise ImportError('simulated circular import')\n", encoding="utf-8")
                (dst / "install.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch.object(menus, "run_cmd", side_effect=broken_clone):
                with self.assertRaises(RuntimeError) as ctx:
                    menus.action_self_update(repo, apply_system=False)
            self.assertIn("5.14.0", str(ctx.exception))
            self.assertIn('VERSION = "5.14.0"', (repo / "cli/__init__.py").read_text(encoding="utf-8"))
            self.assertIn("OK_V1 = True", (repo / "cli/main.py").read_text(encoding="utf-8"))

    def test_universal_webproxy_speaches_bearer_and_paseo_model_switch(self) -> None:
        from cli import main, state, voice, webproxy

        # Speaches OpenResty vhost allows Bearer OR Basic Auth on /v1/ so browser Web UI + external API both work
        sp_vhost = webproxy.build_openship_service_vhost(
            "voice.93-184-216-34.sslip.io",
            "/usr/local/openresty/nginx/conf/sites-enabled/_serverup-speaches.htpasswd",
            8766,
            auth_realm="Speaches",
            api_bearer_token="sk-speaches-demo123",
        )
        self.assertIn("client_max_body_size 100m;", sp_vhost)
        self.assertIn("error_page 418 = @v1_bearer_ok;", sp_vhost)
        self.assertIn('if ($http_authorization = "Bearer sk-speaches-demo123")', sp_vhost)
        self.assertIn("location @v1_bearer_ok {", sp_vhost)
        self.assertIn('auth_basic "Speaches";', sp_vhost)
        self.assertIn("location = /health {", sp_vhost)

        # Speaches Traefik YAML & Caddy snippet both include Bearer /v1/ auth
        sp_tr = webproxy.build_traefik_service_yaml(
            "speaches", "voice.example.org", "admin", "$apr1$s$h", "172.18.0.1", 8766,
            api_bearer_token="sk-speaches-demo123",
        )
        self.assertIn("Header(`Authorization`, `Bearer sk-speaches-demo123`)", sp_tr)
        sp_cad = webproxy.build_caddy_service_snippet(
            "voice.example.org", "admin", "$2a$14$h", "127.0.0.1", 8766,
            api_bearer_token="sk-speaches-demo123",
        )
        self.assertIn('header Authorization "Bearer sk-speaches-demo123"', sp_cad)

        # E2E verifier checks ALL 5 points: / unauth=401, / basic=200, /v1 unauth=401, /v1 basic=200, /v1 bearer=200
        calls: list[tuple[list[str], str | None]] = []

        def fake_curl_api(cmd, **kw):
            calls.append((cmd, kw.get("input")))
            codes = ["401", "200", "401", "200", "200"]
            return subprocess.CompletedProcess(cmd, 0, codes[len(calls) - 1], "")

        ok, _ = webproxy.verify_service_e2e(
            "voice.example.org", "admin", "pw1", api_key="sk-speaches-tok", attempts=1, delay_sec=0, run_fn=fake_curl_api,
        )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 5)
        self.assertNotIn("sk-speaches-tok", " ".join(calls[4][0]))
        self.assertIn("Bearer sk-speaches-tok", calls[4][1] or "")

        # Multi-service Access Card displays all configured subdomains
        webproxy.save_service_credentials(
            self.data_dir, "speaches",
            domain="voice.example.org", username="admin", password="pw2",
            proxy_mode="openship", api_key="sk-speaches-tok",
        )
        webproxy.save_service_credentials(
            self.data_dir, "paseo",
            domain="paseo.example.org", username="admin", password="pw3",
            proxy_mode="openship",
        )
        card = "\n".join(webproxy.all_web_service_access_lines(self.data_dir))
        self.assertIn("https://voice.example.org", card)
        self.assertIn("sk-speaches-tok", card)
        self.assertIn("https://paseo.example.org", card)

        # Independent main menu entries for Voice & SkillShare without requiring coding agents
        state.save_server_state(self.data_dir, {"role": "security", "ai_tools": ["speaches", "skillshare"], "voice_enabled": True})
        keys = [o[0] for o in main.build_main_menu_options(self.data_dir)]
        self.assertIn("voice", keys)
        self.assertIn("skills", keys)
        self.assertIn("card", keys)

        # Paseo STT model switcher writes valid 0600 JSON cleanly
        self.assertTrue(voice.is_valid_model_id("deepdml/faster-whisper-large-v3-turbo-ct2"))
        self.assertFalse(voice.is_valid_model_id("../etc/passwd"))
        fake_home = self.data_dir / "home_alice"
        fake_home.mkdir()
        voice.set_paseo_stt_model(
            "alice", fake_home, "deepdml/faster-whisper-large-v3-turbo-ct2", restart_service=False,
        )
        cfg = voice.get_paseo_stt_config(fake_home)
        self.assertEqual(cfg["model"], "deepdml/faster-whisper-large-v3-turbo-ct2")
        self.assertEqual(cfg["baseUrl"], "http://127.0.0.1:8765/v1")

        # Voice ASR server syntax & webproxy "voice" spec invariants
        vs_src = (ROOT / "system/voice_server.py").read_text(encoding="utf-8")
        compile(vs_src, "system/voice_server.py", "exec")
        self.assertIn("gigaam-v4-e2e-rnnt", vs_src)
        self.assertIn("istupakov/tinyasr-onnx", vs_src)
        self.assertIn("silero-vad", vs_src)
        self.assertIn("/v1/audio/transcriptions", vs_src)
        self.assertIn("_process_ram_mb", vs_src)
        self.assertIn("if engine.loaded_slug() and engine.loaded_slug() != slug:\n        engine.unload()", vs_src)
        self.assertNotIn('style="', vs_src)
        v_spec = webproxy.get_web_service("voice")
        self.assertEqual((v_spec.port, v_spec.subdomain_prefix, v_spec.api_bearer), (8765, "voice", True))


if __name__ == "__main__":
    unittest.main()
