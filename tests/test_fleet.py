"""Unit tests for private SSH fleet mesh sync (cli/fleet.py)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import fleet

SAMPLE_PUB_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyDataAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA alpha"
SAMPLE_PUB_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyDataBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB beta"
SAMPLE_PUB_EXISTING = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyDataCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC mac"


class FleetTests(unittest.TestCase):
    def test_alias_validation(self):
        for good in ("Turkey", "My_Server", "Gamebis_Timeweb", "prod-01.eu"):
            self.assertTrue(fleet.is_valid_fleet_alias(good), good)
        for bad in ("", "*", "all", "localhost", "-flag", "a b", "../etc", "a*b"):
            self.assertFalse(fleet.is_valid_fleet_alias(bad), bad)

    def test_servers_conf_upsert_rename_and_remove(self):
        base = (
            "# Header\n\n"
            "Host New_Server\n"
            "  HostName 185.34.101.65\n"
            "  User cameronclass\n"
            "  Port 22\n"
            "  ServerAliveInterval 30\n"
        )
        renamed = fleet.upsert_server_in_conf(
            base, alias="Turkey", hostname="185.34.101.65", user="cameronclass", port=2222, rename_from="New_Server",
        )
        entries = fleet.parse_servers_conf(renamed)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["alias"], "Turkey")
        self.assertEqual(entries[0]["port"], "2222")

        added = fleet.upsert_server_in_conf(
            renamed, alias="My_Server", hostname="185.216.202.167", user="cameronclass", port=22,
        )
        self.assertEqual([e["alias"] for e in fleet.parse_servers_conf(added)], ["Turkey", "My_Server"])

        removed = fleet.remove_server_from_conf(added, "Turkey")
        self.assertEqual([e["alias"] for e in fleet.parse_servers_conf(removed)], ["My_Server"])

    def test_sync_authorized_keys_preserves_existing_and_rejects_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir(parents=True)
            auth = ssh_dir / "authorized_keys"
            auth.write_text(f"{SAMPLE_PUB_EXISTING}\n", encoding="utf-8")

            keys_dir = Path(tmp) / "keys"
            keys_dir.mkdir()
            (keys_dir / "Turkey.pub").write_text(f"{SAMPLE_PUB_A}\n", encoding="utf-8")
            (keys_dir / "Mac.pub").write_text(f"{SAMPLE_PUB_EXISTING}\n", encoding="utf-8")
            # Attempt option injection & invalid key — must be rejected
            (keys_dir / "Evil.pub").write_text(f'command="/bin/sh" {SAMPLE_PUB_B}\nnot-a-key\n', encoding="utf-8")

            count = fleet.sync_fleet_authorized_keys(home, keys_dir)
            self.assertEqual(count, 1)  # Turkey only (Mac deduplicated against outside key, Evil rejected)
            body = auth.read_text(encoding="utf-8")
            self.assertIn(SAMPLE_PUB_EXISTING, body)
            self.assertIn(fleet.FLEET_KEYS_BEGIN, body)
            self.assertIn("AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyDataAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", body)
            self.assertNotIn('command="/bin/sh"', body)
            self.assertEqual(auth.stat().st_mode & 0o777, 0o600)

            # Removing Turkey.pub revokes it cleanly while keeping outside Mac key intact
            (keys_dir / "Turkey.pub").unlink()
            count2 = fleet.sync_fleet_authorized_keys(home, keys_dir)
            self.assertEqual(count2, 0)
            body2 = auth.read_text(encoding="utf-8")
            self.assertIn(SAMPLE_PUB_EXISTING, body2)
            self.assertNotIn(fleet.FLEET_KEYS_BEGIN, body2)

    def test_sync_ssh_config_prepends_include_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir(parents=True)
            (ssh_dir / "config").write_text("Host localbox\n  HostName 10.0.0.5\n", encoding="utf-8")

            src = Path(tmp) / "servers.conf"
            src.write_text("Host Turkey\n  HostName 185.34.101.65\n  User alice\n  Port 22\n", encoding="utf-8")

            entries = fleet.sync_ssh_config_and_servers(home, src)
            self.assertEqual(len(entries), 1)
            cfg = (ssh_dir / "config").read_text(encoding="utf-8")
            self.assertTrue(cfg.splitlines()[1].startswith("Include ~/.ssh/servers.conf"))
            self.assertIn("Host localbox", cfg)
            self.assertTrue(list(ssh_dir.glob("config.bak.*")))
            self.assertEqual((ssh_dir / "servers.conf").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
