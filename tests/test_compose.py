"""Minimal v5.0 Caddy Compose validation & removal of legacy manual DIY stacks."""

import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ComposeV5Tests(unittest.TestCase):
    def compose_json(self, profiles: str):
        env = dict(os.environ, COMPOSE_PROFILES=profiles)
        out = subprocess.check_output(
            [
                "docker", "compose",
                "--env-file", str(ROOT / ".env.example"),
                "-f", str(ROOT / "compose.yml"),
                "config", "--format", "json",
            ],
            env=env,
            text=True,
            stderr=subprocess.PIPE,
        )
        return json.loads(out)

    def test_compose_includes_only_caddy_with_unpublished_admin_port(self):
        cfg = self.compose_json("caddy")
        services = cfg.get("services", {})
        self.assertEqual(set(services.keys()), {"caddy"})
        caddy = services["caddy"]
        ports = {(int(p["published"]), p.get("protocol", "tcp")) for p in caddy.get("ports", [])}
        self.assertEqual(ports, {(80, "tcp"), (443, "tcp"), (443, "udp")})
        self.assertNotIn(2019, {p[0] for p in ports})
        self.assertIn("edge-proxy", caddy.get("networks", {}))

    def test_default_env_example_is_lean_and_openship_default(self):
        env_text = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("DEPLOY_ENGINE=openship", env_text)
        self.assertIn("COMPOSE_PROFILES=\n", env_text)
        for removed in ("TINYAUTH_USERS", "POSTGRES_PASSWORD", "RUSTFS_SECRET_KEY", "STALWART_", "WG_EASY_", "BACKUP_AGE_"):
            self.assertNotIn(removed, env_text)

    def test_legacy_manual_diy_stacks_and_routes_are_removed(self):
        removed_paths = [
            "stack/openship.yml",
            "stack/sso.yml",
            "stack/data.yml",
            "stack/storage.yml",
            "stack/monitoring.yml",
            "stack/mail.yml",
            "stack/mail",
            "stack/vpn.yml",
            "stack/vpn",
            "stack/proxy",
            "stack/backup.yml",
            "stack/backup",
            "system/routes.sh",
        ]
        for rel in removed_paths:
            self.assertFalse((ROOT / rel).exists(), f"Legacy path still present: {rel}")


if __name__ == "__main__":
    unittest.main()
