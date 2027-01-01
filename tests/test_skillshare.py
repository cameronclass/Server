"""Unit tests for cli.skillshare (subdomain suggestions, OpenResty vhost & credentials)."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import unittest

from cli.i18n import set_lang
from cli.skillshare import (
    SKILLSHARE_UI_PORT,
    _suggest_skillshare_domains,
    build_openship_skillshare_vhost,
    clear_skillshare_ui_credentials,
    load_skillshare_ui_credentials,
    save_skillshare_ui_credentials,
    skillshare_ui_access_lines,
)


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
        self.assertIn("ssl_certificate /etc/letsencrypt/live/skills.93-184-216-34.sslip.io/fullchain.pem;", vhost)

    def test_credentials_save_load_access_card_and_clear(self) -> None:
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
        self.assertEqual(loaded["SKILLSHARE_UI_USER"], "admin")
        self.assertEqual(loaded["SKILLSHARE_UI_PASSWORD"], "test-secret-value")

        lines = skillshare_ui_access_lines(self.data_dir)
        joined = "\n".join(lines)
        self.assertIn("https://skills.example.org", joined)
        self.assertIn("admin", joined)
        self.assertIn("test-secret-value", joined)

        clear_skillshare_ui_credentials(self.data_dir)
        self.assertEqual(load_skillshare_ui_credentials(self.data_dir), {})
        self.assertEqual(skillshare_ui_access_lines(self.data_dir), [])


if __name__ == "__main__":
    unittest.main()
