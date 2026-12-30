# Contributing to `serverup`

Thank you for helping improve `serverup`!

## Core Design Principles

1. **Pure Python 3 stdlib CLI:** `cli/*.py` must stay zero-dependency (Python 3.9+ stdlib only) so `serverup` runs instantly on any fresh Ubuntu/Debian VPS or macOS/Linux PC.
2. **Bilingual EN / RU parity & zero emojis:** every UI string belongs in both `"en"` and `"ru"` inside `cli/i18n.py`. Use clean geometric glyphs (`◆`, `◇`, `●`, `○`, `❯`, `✓`, `✕`, `▲`) — never color emojis. Keep Russian text concise and human-readable («Пиши, сокращай»).
3. **Safety first (anti-lockout & brownfield safe):** never break SSH access, never delete Docker volumes or user data (`~/Server`, projects folder, `~/Workspace`), and never expose internal admin/agent ports publicly by default.
4. **Keep `Tailscale` strictly opt-in:** standard public HTTPS must always work out of the box without requiring Tailscale.

## Local Checks Before Opening a PR

Run the fast static and unit suite (requires `python3`, `bash`, `shellcheck`, and optionally `openssh-server` + `docker` for Compose/SSH checks):

```bash
shellcheck --severity=warning install.sh system/*.sh stack/backup/*.sh
python3 -m py_compile cli/*.py stack/backup/backup-failure.py tests/*.py
for f in tests/test_*.py; do
  case "$(basename "$f")" in
    test_backup.py|test_runtime.py) continue ;;
  esac
  python3 -B -m unittest discover -s tests -p "$(basename "$f")" -v
done
```

## Pull Request Checklist

- [ ] Updated both `"en"` and `"ru"` strings in `cli/i18n.py` (no missing keys, no emojis).
- [ ] Added or updated unit/behavioral tests under `tests/`.
- [ ] Verified `shellcheck` passes with zero warnings (`--severity=warning`, no inline `# shellcheck disable=` suppressions).
- [ ] Verified no personal URLs, IPs, credentials, or secrets appear anywhere in the diff.
