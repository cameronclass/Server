# Contributing to `serverup`

Thank you for helping improve `serverup`!

## Core Design Principles

1. **Pure Python 3 stdlib CLI:** `cli/*.py` must stay zero-dependency (Python 3.9+ stdlib only) so `serverup` runs instantly on any fresh Ubuntu/Debian VPS or macOS/Linux PC.
2. **One hosting platform, zero DIY duplication:** delegate databases, mail, S3, backups, and app templates to official self-updating platforms (`Openship`, `Dokploy`, `Coolify`, or minimal `Caddy`). Keep `serverup` focused on VPS security, brownfield pre-flight, clean terminal, AI Agents Hub, opt-in Tailscale Serve, and PC Fleet management.
3. **Bilingual EN / RU parity & zero emojis:** every UI string belongs in both `"en"` and `"ru"` inside `cli/i18n.py`. Use clean geometric glyphs (`◆`, `◇`, `●`, `○`, `❯`, `✓`, `✕`, `▲`) — never color emojis. Keep Russian text concise and human-readable («Пиши, сокращай»).
4. **Safety first (anti-lockout & brownfield safe):** never break SSH access, never delete Docker volumes or user data (`~/Server`, projects folder, `~/Workspace`), and never expose internal admin/agent ports publicly by default.
5. **Keep `Tailscale` strictly opt-in:** standard public HTTPS must always work out of the box without requiring Tailscale.

## Local Checks Before Opening a PR

Run the static and unit test suite (requires `python3`, `bash`, `shellcheck`, and optionally `openssh-server` + `docker` for Compose/SSH checks):

```bash
shellcheck --severity=warning install.sh system/*.sh
python3 -m py_compile cli/*.py tests/*.py
for f in tests/test_*.py; do
  python3 -B -m unittest discover -s tests -p "$(basename "$f")" -v
done
```

## Pull Request Checklist

- [ ] Updated both `"en"` and `"ru"` strings in `cli/i18n.py` (no missing keys, no emojis).
- [ ] Added or updated unit/behavioral tests under `tests/`.
- [ ] Verified `shellcheck` passes with zero warnings (`--severity=warning`, no inline `# shellcheck disable=` suppressions).
- [ ] Verified no personal URLs, IPs, credentials, or secrets appear anywhere in the diff.
