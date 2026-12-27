"""Unit tests for the serverup bilingual CLI, state, redaction, and tarball filtering."""

from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli import i18n, state, actions, remote, ui  # noqa: E402


class CliUnitTests(unittest.TestCase):
    def test_i18n_en_and_ru_key_parity(self):
        en_keys = set(i18n.STRINGS["en"])
        ru_keys = set(i18n.STRINGS["ru"])
        self.assertEqual(en_keys, ru_keys, f"Key mismatch: en-ru={en_keys - ru_keys}, ru-en={ru_keys - en_keys}")
        i18n.set_lang("ru")
        self.assertEqual(i18n.t("yes"), "Да")
        i18n.set_lang("en")
        self.assertEqual(i18n.t("yes"), "Yes")

    def test_validators_and_sslip_helpers(self):
        self.assertTrue(state.is_valid_domain("myserver.example.com"))
        self.assertFalse(state.is_valid_domain("example.com"))
        self.assertFalse(state.is_valid_domain("not a domain"))
        self.assertEqual(state.ip_to_sslip("91.107.12.34"), "91-107-12-34.sslip.io")
        self.assertTrue(state.is_temp_domain("91-107-12-34.sslip.io"))
        self.assertTrue(state.is_temp_domain("91-107-12-34.nip.io"))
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

    def test_detect_ram_mb_and_lite_preset(self):
        self.assertIn("openship", state.PRESETS["lite"])
        self.assertNotIn("rustfs", state.PRESETS["lite"])
        self.assertNotIn("databasus", state.PRESETS["lite"])
        with tempfile.TemporaryDirectory() as tmp:
            meminfo = Path(tmp) / "meminfo"
            meminfo.write_text("MemTotal:        2015232 kB\nMemFree: 500000 kB\n", encoding="utf-8")
            self.assertEqual(state.detect_ram_mb(meminfo), 1968)

    def test_redacted_report_contains_zero_secrets_or_domains(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / ".env").write_text(
                "SERVER_DOMAIN=secret-company.example\n"
                "COMPOSE_PROFILES=openship,sso,postgres\n"
                "POSTGRES_PASSWORD=super_secret_password_999\n"
                "TELEGRAM_BOT_TOKEN=123456:SECRET_TG_TOKEN\n",
                encoding="utf-8",
            )
            report_path = actions.generate_redacted_report(work)
            self.assertEqual(report_path.stat().st_mode & 0o777, 0o600)
            body = report_path.read_text(encoding="utf-8")
            self.assertNotIn("secret-company.example", body)
            self.assertNotIn("super_secret_password_999", body)
            self.assertNotIn("SECRET_TG_TOKEN", body)
            self.assertIn("domain_mode: custom", body)
            self.assertIn("active_profiles: openship,sso,postgres", body)

    def test_remote_tarball_excludes_runtime_secrets_and_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = Path(tmp) / "repo"
            fake_repo.mkdir()
            (fake_repo / "compose.yml").write_text("name: serverup\n")
            (fake_repo / ".env").write_text("SECRET=1\n")
            (fake_repo / ".age-identity").write_text("AGE-SECRET-KEY-1\n")
            (fake_repo / ".git").mkdir()
            (fake_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
            (fake_repo / "credentials").mkdir()
            (fake_repo / "credentials" / "db.env").write_text("PASS=1\n")
            (fake_repo / "backups").mkdir()
            (fake_repo / "backups" / "dump.age").write_text("data\n")

            archive = Path(tmp) / "out.tar.gz"
            remote._build_repo_tarball(fake_repo, archive)
            with tarfile.open(archive, "r:gz") as tar:
                names = set(tar.getnames())
            self.assertIn("compose.yml", names)
            for forbidden in (".env", ".age-identity", ".git", "credentials", "backups"):
                self.assertFalse(any(n == forbidden or n.startswith(forbidden + "/") for n in names), f"Leaked {forbidden}")

    def test_ui_unpack_and_ansi_visible_len(self):
        self.assertEqual(ui._unpack_option(("a", "Title")), ("a", "Title", ""))
        self.assertEqual(ui._unpack_option(("a", "Title", "Hint")), ("a", "Title", "Hint"))
        self.assertEqual(ui._visible_len("\033[36mhello\033[0m"), 5)


if __name__ == "__main__":
    unittest.main()
