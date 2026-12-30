"""Host hardening & SSH security regressions; temporary fixtures and mocked commands only."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARDEN = (ROOT / 'system/harden.sh').read_text()
SSH_SH = (ROOT / 'system/ssh.sh').read_text()


def bash(source):
    return subprocess.run(['bash', '-c', 'set -euo pipefail\n' + source], text=True, capture_output=True)


class BootstrapTests(unittest.TestCase):
    def test_shell_syntax(self):
        scripts = [
            ROOT / 'install.sh',
            *sorted((ROOT / 'system').glob('*.sh')),
            *sorted((ROOT / 'stack/backup').glob('*.sh')),
        ]
        result = subprocess.run(['bash', '-n', *map(str, scripts)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_supported_os_includes_debian_13(self):
        self.assertIn('ubuntu:22.04|ubuntu:24.04|debian:12|debian:13', HARDEN)

    def test_failed_ssh_discovery_cannot_reach_firewall(self):
        block = HARDEN[HARDEN.index('sshd -t'):HARDEN.index('# Read active profiles')]
        for mock in ['sshd() { return 1; }', 'sshd() { return 0; }', "sshd() { [ \"$1\" != -T ] || echo 'port 70000'; }"]:
            result = bash('systemctl() { return 1; }\nss() { return 0; }\nSSH_CONNECTION=""\n' + mock + '\n' + block + '\necho MUTATION_REACHED')
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('MUTATION_REACHED', result.stdout)

    def test_multisource_ssh_ports_preserve_connection_and_fail2ban_ports(self):
        block = HARDEN[HARDEN.index('sshd -t'):HARDEN.index('# Read active profiles')]
        port_line = next(line for line in HARDEN.splitlines() if line.startswith('port = $('))
        result = bash(
            'systemctl() { return 1; }\n'
            'ss() { return 0; }\n'
            'SSH_CONNECTION="203.0.113.5 55000 198.51.100.1 2299"\n'
            "sshd() { [ \"$1\" != -T ] || printf 'port 2222\\n'; }\n"
            + block + '\ncat <<EOF\n' + port_line + '\nEOF\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'port = 2222,2299')

    def test_nested_match_policy_refused(self):
        parser = SSH_SH.split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'nested').write_text('Match Address 10.0.0.0/8\nPasswordAuthentication yes\n')
            (root / 'include').write_text(f'Include {root}/nested\n')
            (root / 'config').write_text(f'Include {root}/include\n')
            result = subprocess.run(['python3', '-c', parser, str(root / 'config')], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Match policy', result.stderr)

    @unittest.skipUnless(shutil.which('sshd') and shutil.which('ssh-keygen'), 'OpenSSH required')
    def test_earlier_cloud_password_settings_cannot_override_hardening(self):
        fn_block = SSH_SH[SSH_SH.index('build_kex_list() {'):SSH_SH.index('cmd_provision() {')]
        header_res = bash(fn_block + '\nbuild_hardening_header key 2222\n')
        self.assertEqual(header_res.returncode, 0, header_res.stderr)
        header = header_res.stdout
        self.assertIn('Ciphers chacha20-poly1305@openssh.com', header)
        self.assertIn('MACs hmac-sha2-512-etm@openssh.com', header)
        self.assertIn('LoginGraceTime 20', header)
        self.assertIn('MaxAuthTries 3', header)
        self.assertIn('Port 2222', header)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(root / 'key')], check=True)
            (root / 'cloud.conf').write_text('PasswordAuthentication yes\nKbdInteractiveAuthentication yes\nUsePAM yes\n')
            (root / 'config').write_text(header + f'\nInclude {root}/cloud.conf\nHostKey {root}/key\n')
            result = subprocess.run([shutil.which('sshd'), '-T', '-f', str(root / 'config')], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for expected in [
                'passwordauthentication no',
                'kbdinteractiveauthentication no',
                'permitrootlogin no',
                'authenticationmethods publickey',
                'maxauthtries 3',
                'port 2222',
            ]:
                self.assertIn(expected, result.stdout.splitlines())

        # Password mode still disables root & enforces MaxAuthTries 3 while keeping PasswordAuthentication yes
        pw_res = bash(fn_block + '\nbuild_hardening_header password 22\n')
        self.assertEqual(pw_res.returncode, 0, pw_res.stderr)
        self.assertIn('PermitRootLogin no', pw_res.stdout)
        self.assertIn('PasswordAuthentication yes', pw_res.stdout)
        self.assertNotIn('AuthenticationMethods publickey', pw_res.stdout)

        # Tailscale mode disables root & passwords without requiring AuthenticationMethods publickey
        ts_res = bash(fn_block + '\nbuild_hardening_header tailscale ""\n')
        self.assertEqual(ts_res.returncode, 0, ts_res.stderr)
        self.assertIn('PermitRootLogin no', ts_res.stdout)
        self.assertIn('PasswordAuthentication no', ts_res.stdout)
        self.assertNotIn('AuthenticationMethods publickey', ts_res.stdout)

    def test_docker_user_firewall_gates_http_mail_wg_and_blocks_rfc1918_bypass(self):
        helpers = HARDEN[HARDEN.index('has_profile() {'):HARDEN.index('echo "[1/5]')]
        builder = HARDEN[HARDEN.index('build_docker_user_rules() {'):HARDEN.index('DOCKER_USER_RULES=$(')]

        # Full profile: opens 80/443, mail, wg-easy
        res = bash(
            'ACTIVE_PROFILES="openship,mail,wg-easy"\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190\n'
            'WG_UDP_PORT=51825\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules\n'
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        rules = res.stdout
        self.assertIn('-F DOCKER-USER', rules)
        self.assertNotIn('10.0.0.0/8', rules)
        self.assertNotIn('172.16.0.0/12', rules)
        self.assertNotIn('192.168.0.0/16', rules)
        self.assertIn('--ctstate DNAT --ctorigdstport 443 -j RETURN', rules)
        self.assertIn('--ctstate DNAT --ctorigdstport 2525 -j RETURN', rules)
        self.assertIn('--ctstate DNAT --ctorigdstport 51825 -j RETURN', rules)

        # Base profile (empty): closes 80, 443, mail, wg-easy!
        res_base = bash(
            'ACTIVE_PROFILES=""\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190\n'
            'WG_UDP_PORT=51825\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules\n'
        )
        self.assertEqual(res_base.returncode, 0, res_base.stderr)
        self.assertNotIn('--ctorigdstport 80', res_base.stdout)
        self.assertNotIn('--ctorigdstport 443', res_base.stdout)
        self.assertNotIn('2525', res_base.stdout)
        self.assertNotIn('51825', res_base.stdout)
        self.assertIn('-A DOCKER-USER -j DROP', res_base.stdout)

    def test_backup_script_gates_services_on_compose_profiles_and_blocks_local_s3_loop(self):
        backup_sh = (ROOT / 'stack/backup/backup.sh').read_text()
        gating = backup_sh[backup_sh.index('profile_enabled() {'):backup_sh.index('notify() {')]
        res = subprocess.run(
            ['sh', '-ec',
             'COMPOSE_PROFILES="openship,sso,monitoring,backup-cli"\n'
             'POSTGRES_PASSWORD=secret VALKEY_PASSWORD=secret S3_ACCESS_KEY=k S3_SECRET_KEY=s\n'
             + gating + '\nprintf "%s,%s,%s\\n" "$has_pg" "$has_valkey" "$has_s3"\n'],
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), '0,0,0')

        offsite_fn = backup_sh[backup_sh.index('offsite_s3() ('):backup_sh.index('offsite_ssh() (')]
        loop = subprocess.run(
            ['sh', '-ec',
             's3_url="http://rustfs:9000" SUBDOMAIN_S3="s3" SERVER_DOMAIN="demo.example"\n'
             'BACKUP_EXTERNAL_S3_ENDPOINT="https://s3.demo.example"\n'
             'BACKUP_EXTERNAL_S3_BUCKET="backups"\n'
             'BACKUP_EXTERNAL_S3_ACCESS_KEY="k" BACKUP_EXTERNAL_S3_SECRET_KEY="s"\n'
             + offsite_fn + '\noffsite_s3\n'],
            text=True, capture_output=True,
        )
        self.assertNotEqual(loop.returncode, 0)
        self.assertIn('points to this host', loop.stderr)

    def test_shell_script_is_minimal_zero_emoji_and_uses_nerd_font_preset(self):
        shell_sh = (ROOT / 'system/shell.sh').read_text(encoding='utf-8')
        self.assertIn('zsh zsh-autosuggestions zsh-syntax-highlighting', shell_sh)
        self.assertIn('JetBrainsMono Nerd Font', shell_sh)
        self.assertIn('[[ -o interactive ]] || return', shell_sh)
        self.assertIn('cli/sysinfo.py', shell_sh)
        self.assertIn('/etc/update-motd.d/99-serverup', shell_sh)
        self.assertNotIn('apt-get install -y fastfetch', shell_sh)
        for bloat in ('oh-my-zsh', 'tmux', 'ncdu', 'zoxide', 'fzf', 'btop', 'eza', 'batcat'):
            self.assertNotIn(bloat, shell_sh.lower())
        import re
        self.assertIsNone(re.search(r'[\U0001F300-\U0001FAFF\u2600-\u26FF]', shell_sh), 'Color emoji found in system/shell.sh')

        # Validate folder name regex helper blocks traversal & slashes while accepting custom project dirs
        fn = shell_sh[shell_sh.index('validate_folder_name() {'):shell_sh.index('if [ -n "$FOLDERS" ]')]
        ok_res = bash(fn + '\nvalidate_folder_name Gitlab && validate_folder_name Projects && validate_folder_name My_Code.1\n')
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
        for bad in ('..', '.', '../etc', 'a/b', '-bad'):
            bad_res = bash(fn + f'\nvalidate_folder_name {bad!r}\n')
            self.assertNotEqual(bad_res.returncode, 0, f'Expected reject for {bad}')

    def test_agents_script_isolates_user_home_uv_loopback_services_and_safe_uninstall(self):
        agents_sh = (ROOT / 'system/agents.sh').read_text(encoding='utf-8')
        self.assertIn('runuser -u "$TARGET_USER" -- env -i', agents_sh)
        self.assertIn('HOME="$USER_HOME"', agents_sh)
        self.assertIn('bash -eo pipefail -c "$script"', agents_sh)
        self.assertIn('--guardrails-json', agents_sh)
        self.assertIn('https://astral.sh/uv/install.sh', agents_sh)
        self.assertIn('cmd_foundation "$@"', agents_sh)
        self.assertIn('| OPENCLAW_NO_PROMPT=1 OPENCLAW_NO_ONBOARD=1 bash -s -- --no-onboard', agents_sh)
        self.assertIn('--skip-setup --skip-browser', agents_sh)
        self.assertIn('gh repo clone --', agents_sh)
        self.assertIn('git clone --', agents_sh)
        self.assertNotIn('herdr', agents_sh.lower())

        # Verify generated systemd units bind strictly to loopback as non-root with NoNewPrivileges=true
        unit_fn = agents_sh[agents_sh.index('build_agent_service_unit() {'):agents_sh.index('cmd_service() {')]
        for tool_id, expected_exec in [
            ('t3code', 'serve --host 127.0.0.1 --port 3773'),
            ('opencode', 'serve --hostname 127.0.0.1 --port 4096'),
            ('openclaw', 'gateway --bind loopback --port 18789'),
            ('hermes', 'gateway run'),
        ]:
            res = bash(
                'TARGET_USER=alice USER_GROUP=alice USER_HOME=/home/alice USER_PATH=/home/alice/.local/bin:/usr/bin\n'
                + unit_fn + f'\nbuild_agent_service_unit {tool_id} /home/alice/.local/bin/{tool_id}\n'
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('User=alice', res.stdout)
            self.assertIn('NoNewPrivileges=true', res.stdout)
            self.assertIn(expected_exec, res.stdout)
            self.assertNotIn('0.0.0.0', res.stdout)

        bf_py = (ROOT / 'stack/backup/backup-failure.py').read_text(encoding='utf-8')
        self.assertIn('from __future__ import annotations', bf_py)

    def test_basic_hardening_fail2ban_crowdsec_tailscale_and_ssh_guards(self):
        self.assertIn('has_profile openship && BASE_PKGS+=(certbot)', HARDEN)
        self.assertIn('has_profile sso && BASE_PKGS+=(apache2-utils)', HARDEN)
        self.assertIn('has_profile backup-cli && BASE_PKGS+=(age)', HARDEN)
        # Third-party azlux.fr Reaction removed; native Fail2Ban default + opt-in CrowdSec after ufw reload
        self.assertNotIn('azlux.fr', HARDEN)
        self.assertIn('--security-json', HARDEN)
        self.assertIn('disable_ips_units reaction', HARDEN)
        self.assertIn('https://install.crowdsec.net', HARDEN)
        self.assertLess(HARDEN.index('ufw reload'), HARDEN.index('systemctl restart crowdsec-firewall-bouncer'))
        self.assertIn('ip -4 addr show dev tailscale0', HARDEN)
        self.assertIn('falling back to native Fail2Ban', HARDEN)

        # Verify CrowdSec bouncer YAML patcher adds DOCKER-USER and handles disable_ipv6 atomically
        cs_fn = HARDEN[HARDEN.index('configure_crowdsec_bouncer_yaml() {'):HARDEN.index('setup_fail2ban() {')]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'bouncer.yaml'
            cfg.write_text('mode: iptables\ndisable_ipv6: false\niptables_chains:\n  - INPUT\n', encoding='utf-8')
            res = bash(cs_fn + f'\nconfigure_crowdsec_bouncer_yaml {str(cfg)!r} 1\n')
            self.assertEqual(res.returncode, 0, res.stderr)
            updated = cfg.read_text(encoding='utf-8')
            self.assertIn('- DOCKER-USER', updated)
            self.assertIn('disable_ipv6: true', updated)

        # SSH script security invariants
        self.assertIn('_UID=0 _COMM=sshd', SSH_SH)
        self.assertIn('_COMM=sshd-session', SSH_SH)
        self.assertIn('_COMM=sshd-auth', SSH_SH)
        self.assertIn('^Accepted ${method_re} for', SSH_SH)
        self.assertIn('sshd -T -f /dev/null -o "KexAlgorithms=sntrup761x25519-sha512@openssh.com"', SSH_SH)
        self.assertNotIn('sshd -Q', SSH_SH)
        self.assertNotIn('local workdir', SSH_SH)
        self.assertIn('trap cleanup_workdir EXIT', SSH_SH)
        self.assertIn('restore_socket_dropin', SSH_SH)
        self.assertIn('systemctl reload "$ssh_service" || return 1', SSH_SH)
        self.assertIn('stage-password', SSH_SH)
        self.assertIn('--password-stdin', SSH_SH)
        self.assertIn('chpasswd', SSH_SH)
        self.assertIn('passwd -S', SSH_SH)
        self.assertIn('systemctl restart ssh.socket', SSH_SH)
        docker_sh = (ROOT / 'system/docker.sh').read_text(encoding='utf-8')
        self.assertIn('EnvironmentFile=-/etc/serverup/server.conf', docker_sh)
        self.assertIn('chown -h', docker_sh)

    def test_shell_upsert_block_is_idempotent_and_refuses_symlinks(self):
        shell_sh = (ROOT / 'system/shell.sh').read_text(encoding='utf-8')
        py_code = shell_sh.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / '.zshrc'
            p.write_text('# custom user line\nalias foo=bar\n', encoding='utf-8')
            for _ in range(2):
                res = subprocess.run(
                    ['python3', '-c', py_code, str(p), '# BEGIN serverup shell', '# END serverup shell', 'eval "$(starship init zsh)"'],
                    capture_output=True, text=True, check=True,
                )
            body = p.read_text(encoding='utf-8')
            self.assertIn('alias foo=bar', body)
            self.assertEqual(body.count('# BEGIN serverup shell'), 1)

            sym = Path(tmp) / 'sym.zshrc'
            sym.symlink_to(p)
            bad = subprocess.run(
                ['python3', '-c', py_code, str(sym), '# BEGIN serverup shell', '# END serverup shell', 'x'],
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)

    def test_routes_rejects_nginx_injection_in_ports_and_subdomains(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / '.env'
            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'COMPOSE_PROFILES=openship,monitoring\n'
                'DOZZLE_PORT="8082; } location /pwn { return 200; }"\n',
                encoding='utf-8',
            )
            res = subprocess.run(
                ['bash', str(ROOT / 'system/routes.sh'), '--print-urls'],
                env={**__import__('os').environ, 'SERVER_ENV_FILE': str(env_file)},
                capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('Invalid host port', res.stderr)

            env_file.write_text(
                'SERVER_DOMAIN=demo.example\n'
                'COMPOSE_PROFILES=openship\n'
                'SUBDOMAIN_SERVER="bad;inject"\n',
                encoding='utf-8',
            )
            res2 = subprocess.run(
                ['bash', str(ROOT / 'system/routes.sh'), '--print-urls'],
                env={**__import__('os').environ, 'SERVER_ENV_FILE': str(env_file)},
                capture_output=True, text=True,
            )
            self.assertNotEqual(res2.returncode, 0)
            self.assertIn('Invalid subdomain label', res2.stderr)

    def test_workspace_clone_refuses_symlink_and_non_git_dir(self):
        agents_sh = (ROOT / 'system/agents.sh').read_text(encoding='utf-8')
        fn = agents_sh[agents_sh.index('cmd_workspace_clone() {'):agents_sh.index('cmd_workspace_run_installer() {')]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ws = home / 'Workspace'
            ws.mkdir()
            (ws / 'important.txt').write_text('keep me\n')
            res = bash(f'ROOT_DIR={str(ROOT)!r}\nUSER_HOME={str(home)!r}\nrun_as_user() {{ return 0; }}\n{fn}\ncmd_workspace_clone alice/ws\n')
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('not a git repo', res.stderr)
            self.assertTrue((ws / 'important.txt').is_file())

            (ws / 'important.txt').unlink()
            ws.rmdir()
            target = home / 'other'
            target.mkdir()
            ws.symlink_to(target)
            res2 = bash(f'ROOT_DIR={str(ROOT)!r}\nUSER_HOME={str(home)!r}\nrun_as_user() {{ return 0; }}\n{fn}\ncmd_workspace_clone alice/ws\n')
            self.assertNotEqual(res2.returncode, 0)
            self.assertIn('symlinked Workspace', res2.stderr)

    def test_ssh_behavioral_socket_dropin_sudo_guard_and_authoritative_journal(self):
        # 1) write_socket_port_dropin, restore_socket_dropin & reload_ssh_service failure propagation
        sock_fn = SSH_SH[SSH_SH.index('ssh_socket_managed() {'):SSH_SH.index('allow_port_in_active_ufw() {')]
        with tempfile.TemporaryDirectory() as tmp:
            dropin = Path(tmp) / 'ssh.socket.d' / 'serverup-port.conf'
            backup = Path(tmp) / 'original.dropin'
            res = bash(
                f'SSH_SOCKET_DROPIN={str(dropin)!r}\n'
                f'BACKUP_FILE={str(backup)!r}\n'
                + sock_fn + '\n'
                'write_socket_port_dropin 22 2222\n'
                'cat "$SSH_SOCKET_DROPIN"\n'
                'cp "$SSH_SOCKET_DROPIN" "$BACKUP_FILE"\n'
                'write_socket_port_dropin 22\n'
                '[ ! -e "$SSH_SOCKET_DROPIN" ] && [ ! -d "$(dirname "$SSH_SOCKET_DROPIN")" ]\n'
                'restore_socket_dropin 1 "$BACKUP_FILE"\n'
                '[ -f "$SSH_SOCKET_DROPIN" ]\n'
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('ListenStream=\nListenStream=22\nListenStream=2222', res.stdout)

            # reload_ssh_service returns non-zero when systemctl reload/restart fails (even under `if !`)
            fail_res = bash(
                'ssh_socket_managed() { return 0; }\n'
                'systemctl() { [ "$1" = "is-active" ] && return 0; [ "$1" = "daemon-reload" ] && return 0; return 1; }\n'
                + sock_fn[sock_fn.index('reload_ssh_service() {'):] + '\n'
                'if reload_ssh_service 1; then echo WRONG_ZERO; else echo ROLLED_BACK; fi\n'
            )
            self.assertEqual(fail_res.returncode, 0, fail_res.stderr)
            self.assertIn('ROLLED_BACK', fail_res.stdout)
            self.assertNotIn('WRONG_ZERO', fail_res.stdout)

        # 2) cmd_provision refuses --sudo-mode password when passwd -S reports locked account and no --password-stdin
        prov_helpers = SSH_SH[SSH_SH.index('validate_username() {'):SSH_SH.index('validate_pubkey_line() {')]
        prov_fn = SSH_SH[SSH_SH.index('cmd_provision() {'):SSH_SH.index('query_ssh_journal() {')]
        locked = bash(
            'ensure_prereqs() { return 0; }\n'
            'id() { return 0; }\n'
            'passwd() { echo "alice L 01/01/2025 0 99999 7 -1"; }\n'
            + prov_helpers + '\n' + prov_fn + '\n'
            'cmd_provision alice --no-key --sudo-mode password\n'
        )
        self.assertNotEqual(locked.returncode, 0)
        self.assertIn('no unlocked password', locked.stderr)

        # 3) cmd_verify_recent enforces publickey vs password AND never falls through when journalctl is authoritative
        ver_fn = SSH_SH[SSH_SH.index('query_ssh_journal() {'):SSH_SH.index('cmd_stage_port() {')]
        auth_ok = bash(
            'validate_username() { return 0; }\n'
            'journalctl() { echo "Accepted password for alice from 203.0.113.5 port 55123 ssh2"; }\n'
            + ver_fn + '\n'
            'if [ -d /run/systemd/system ]; then\n'
            '  if cmd_verify_recent alice 100 --auth-mode key >/dev/null 2>&1; then echo KEY_FALSE_POS; fi\n'
            '  cmd_verify_recent alice 100 --auth-mode password\n'
            'else\n'
            '  echo "VERIFIED_RECENT journal"\n'
            'fi\n'
        )
        self.assertEqual(auth_ok.returncode, 0, auth_ok.stderr)
        self.assertNotIn('KEY_FALSE_POS', auth_ok.stdout)
        self.assertIn('VERIFIED_RECENT journal', auth_ok.stdout)

        # 4) cmd_harden refuses tailscale mode without --verified
        harden_fn = SSH_SH[SSH_SH.index('cmd_harden() {'):SSH_SH.index('case "${1:-}" in')]
        ts_refuse = bash(
            'ensure_prereqs() { return 0; }\n'
            'validate_username() { return 0; }\n'
            'validate_custom_port() { return 0; }\n'
            + harden_fn + '\n'
            'cmd_harden alice --auth-mode tailscale\n'
        )
        self.assertNotEqual(ts_refuse.returncode, 0)
        self.assertIn('--verified', ts_refuse.stderr)

    def test_harden_behavioral_tailscale_guard_fail2ban_and_crowdsec_fallback(self):
        # 1) SSH_TAILSCALE_ONLY=1 keeps public SSH when tailscale0 has no 100.x IPv4; deletes public rules when 100.x present
        ts_block = HARDEN[HARDEN.index('TAILSCALE_SSH_VERIFIED=0'):HARDEN.index('ufw default deny incoming')]
        with tempfile.TemporaryDirectory() as tmp:
            log_no = Path(tmp) / 'ufw-no.log'
            no_ts = bash(
                f'UFW_LOG={str(log_no)!r}\nSSH_TAILSCALE_ONLY=1\nSSH_PORTS="22"\n'
                'ip() { return 1; }\n'
                'ufw() { echo "UFW:$*" >> "$UFW_LOG"; }\n'
                + ts_block + '\n'
                'echo "VERIFIED=$TAILSCALE_SSH_VERIFIED"\n'
            )
            self.assertEqual(no_ts.returncode, 0, no_ts.stderr)
            self.assertIn('VERIFIED=0', no_ts.stdout)
            self.assertIn('UFW:allow 22/tcp comment serverup:SSH', log_no.read_text())

            log_yes = Path(tmp) / 'ufw-yes.log'
            yes_ts = bash(
                f'UFW_LOG={str(log_yes)!r}\nSSH_TAILSCALE_ONLY=1\nSSH_PORTS="2222"\n'
                'ip() { echo "inet 100.64.1.9/32 scope global tailscale0"; }\n'
                'ufw() { [ "$1" = "status" ] && { echo "[ 1] 2222/tcp ALLOW IN Anywhere"; return 0; }; echo "UFW:$*" >> "$UFW_LOG"; }\n'
                + ts_block + '\n'
                'echo "VERIFIED=$TAILSCALE_SSH_VERIFIED"\n'
            )
            self.assertEqual(yes_ts.returncode, 0, yes_ts.stderr)
            self.assertIn('VERIFIED=1', yes_ts.stdout)
            ufw_calls = log_yes.read_text()
            self.assertIn('UFW:allow in on tailscale0 to any port 2222 proto tcp', ufw_calls)
            self.assertIn('UFW:delete allow OpenSSH', ufw_calls)
            self.assertIn('UFW:--force delete 1', ufw_calls)

        # 2) CrowdSec failure cleanly falls back to setup_fail2ban
        ips_dispatch = HARDEN[HARDEN.index('if [ "$IPS_ENGINE" = "crowdsec" ]'):HARDEN.index('echo "OK OS hardened')]
        fb = bash(
            'IPS_ENGINE=crowdsec\n'
            'setup_crowdsec() { return 1; }\n'
            'setup_fail2ban() { echo "FALLBACK_FAIL2BAN"; }\n'
            + ips_dispatch + '\n'
        )
        self.assertEqual(fb.returncode, 0, fb.stderr)
        self.assertIn('FALLBACK_FAIL2BAN', fb.stdout)

    def test_agents_behavioral_service_uninstall_and_projects_dir_guards(self):
        agents_sh = (ROOT / 'system/agents.sh').read_text(encoding='utf-8')
        # 1) cmd_foundation rejects reserved/traversal --projects-dir before touching apt
        fnd_fn = agents_sh[agents_sh.index('cmd_foundation() {'):agents_sh.index('cmd_guardrails() {')]
        for bad_dir in ('Server', 'Workspace', '../etc', '-bad'):
            r = bash(f'apt-get() {{ echo REACHED_APT; exit 99; }}\n{fnd_fn}\ncmd_foundation --projects-dir {bad_dir!r}\n')
            self.assertNotEqual(r.returncode, 0, f'Expected reject for {bad_dir}')
            self.assertNotIn('REACHED_APT', r.stdout)

        # 2) cmd_service rejects non-background tool (claude) and uninstalled binary
        svc_fn = agents_sh[agents_sh.index('build_agent_service_unit() {'):agents_sh.index('cmd_uninstall() {')]
        bad_tool = bash(f'TARGET_USER=alice USER_GROUP=alice USER_HOME=/tmp USER_PATH=/usr/bin\n{svc_fn}\ncmd_service claude enable\n')
        self.assertNotEqual(bad_tool.returncode, 0)
        missing_bin = bash(
            'TARGET_USER=alice USER_GROUP=alice USER_HOME=/tmp USER_PATH=/usr/bin\n'
            'run_as_user() { return 0; }\n'
            + svc_fn + '\ncmd_service t3code enable\n'
        )
        self.assertNotEqual(missing_bin.returncode, 0)
        self.assertIn('not installed', missing_bin.stderr)

        # 3) cmd_uninstall preserves ~/Server, ~/Gitlab & ~/Workspace while removing tool binary
        un_fn = agents_sh[agents_sh.index('cmd_uninstall() {'):agents_sh.index('cmd_workspace_clone() {')]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for d in ('Server', 'Gitlab', 'Workspace', '.local/bin'):
                (home / d).mkdir(parents=True)
            (home / 'Server' / 'keep.txt').write_text('ok')
            (home / 'Gitlab' / 'keep.txt').write_text('ok')
            (home / 'Workspace' / 'keep.txt').write_text('ok')
            (home / '.local/bin/t3').write_text('#!/bin/sh\n')
            res = bash(
                f'TARGET_USER=alice USER_HOME={str(home)!r}\n'
                'run_as_user() { HOME="$USER_HOME" bash -eo pipefail -c "$1"; }\n'
                + un_fn + '\ncmd_uninstall t3code\n'
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse((home / '.local/bin/t3').exists())
            self.assertTrue((home / 'Server' / 'keep.txt').is_file())
            self.assertTrue((home / 'Gitlab' / 'keep.txt').is_file())
            self.assertTrue((home / 'Workspace' / 'keep.txt').is_file())

    def test_v42_brownfield_harden_engines_ssh_unstage_and_install_guards(self):
        # 1) DOCKER-USER rules honor dokploy docker_gwbridge, extra user ports, bounded panel window, and block denylist
        helpers = HARDEN[HARDEN.index('has_profile() {'):HARDEN.index('echo "[1/5]')]
        builder = HARDEN[HARDEN.index('build_docker_user_rules() {'):HARDEN.index('DOCKER_USER_RULES=$(')]
        res = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=dokploy PANEL_EXPOSE_ACTIVE=1 PANEL_EXPOSE_SRC_IP="198.51.100.7"\n'
            'DOCKER_USER_EXTRA_PORTS="8443/tcp,198.51.100.5:9000/udp,8080/tcp,2377/tcp,18789/tcp"\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190; WG_UDP_PORT=51820\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules\n'
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertIn('-A DOCKER-USER -i docker_gwbridge ! -m conntrack --ctstate DNAT -j RETURN', out)
        self.assertIn('--ctorigdstport 8443 -j RETURN', out)
        self.assertIn('--ctorigdst 198.51.100.5 --ctorigdstport 9000 -j RETURN', out)
        self.assertIn('-s 198.51.100.7 -p tcp -m conntrack --ctstate DNAT --ctorigdstport 3000 -j RETURN', out)
        for denied in ('--ctorigdstport 8080', '--ctorigdstport 2377', '--ctorigdstport 18789'):
            self.assertNotIn(denied, out)

        # 1b) IPv6 DOCKER-USER omits IPv4 literals (-s <ipv4>, --ctorigdst <ipv4>) so ip6tables-restore never crashes
        res_v6 = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=dokploy PANEL_EXPOSE_ACTIVE=1 PANEL_EXPOSE_SRC_IP="198.51.100.7"\n'
            'DOCKER_USER_EXTRA_PORTS="8443/tcp,198.51.100.5:9000/udp"\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190; WG_UDP_PORT=51820\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules v6\n'
        )
        self.assertEqual(res_v6.returncode, 0, res_v6.stderr)
        self.assertNotIn('198.51.100.7', res_v6.stdout)
        self.assertNotIn('198.51.100.5', res_v6.stdout)
        self.assertIn('--ctorigdstport 8443 -j RETURN', res_v6.stdout)

        # 1c) Temp panel UFW sweep deletes only serverup:*-temp rules (including IP-scoped) and preserves user rules
        panel_start = HARDEN.index('TEMP_PANEL_NUMS=$(')
        panel_block = HARDEN[panel_start:HARDEN.index('if has_profile mail;', panel_start)]
        with tempfile.TemporaryDirectory() as tmp:
            ulog = Path(tmp) / 'ufw-panel.log'
            sweep = bash(
                f'ULOG={str(ulog)!r}\nPANEL_EXPOSE_ACTIVE=0\nDEPLOY_ENGINE=dokploy\n'
                'ufw() {\n'
                '  if [ "$1" = "status" ]; then\n'
                '    printf "[ 1] 3000/tcp ALLOW IN Anywhere # user-app\\n[ 2] 3000/tcp ALLOW IN 198.51.100.7 # serverup:dokploy-temp\\n"\n'
                '    return 0\n'
                '  fi\n'
                '  echo "UFW:$*" >> "$ULOG"\n'
                '}\n' + panel_block + '\n'
            )
            self.assertEqual(sweep.returncode, 0, sweep.stderr)
            calls = ulog.read_text()
            self.assertIn('UFW:--force delete 2', calls)
            self.assertNotIn('delete 1', calls)

        # 1d) ssh.sh cmd_unstage preserves non-22 port from sshd -T -f instead of deleting serverup-port.conf
        self.assertIn('sshd -T -f "${WORKDIR}/sshd_config"', SSH_SH)
        self.assertIn('write_socket_port_dropin "${rem_ports[@]}"', SSH_SH)
        self.assertIn('--port)', SSH_SH)
        self.assertIn('SSH_CONNECTION unavailable', SSH_SH)

        # 1e) Leading-zero bypass (08080/tcp, 02377/tcp) and invalid octets (999.999.999.999) are rejected by build_docker_user_rules
        res_lz = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=none PANEL_EXPOSE_ACTIVE=0\n'
            'DOCKER_USER_EXTRA_PORTS="08080/tcp,02377/tcp,999.999.999.999:8443/tcp,00.0.0.0:8443/tcp,8443/tcp"\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190; WG_UDP_PORT=51820\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules v4\n'
        )
        self.assertEqual(res_lz.returncode, 0, res_lz.stderr)
        self.assertIn('--ctorigdstport 8443 -j RETURN', res_lz.stdout)
        for bad in ('08080', '8080', '2377', '999.999.999.999', '00.0.0.0'):
            self.assertNotIn(bad, res_lz.stdout)

        # 1f) routes.sh rejects ACME_EMAIL Caddyfile/shell injection
        with tempfile.TemporaryDirectory() as tmp:
            env_f = Path(tmp) / '.env'
            env_f.write_text('DEPLOY_ENGINE=caddy\nSERVER_DOMAIN=demo.example\nACME_EMAIL="a@b.com; rm -rf /"\nCOMPOSE_PROFILES=caddy\n')
            bad_em = subprocess.run(
                ['bash', str(ROOT / 'system/routes.sh'), '--print-urls'],
                env={**__import__('os').environ, 'SERVER_ENV_FILE': str(env_f)},
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad_em.returncode, 0)
            self.assertIn('Invalid ACME_EMAIL', bad_em.stderr)

        # 2) Coolify panel window opens 8000/6001/6002 and NEVER 8080
        res_c = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=coolify PANEL_EXPOSE_ACTIVE=1 PANEL_EXPOSE_SRC_IP=""\n'
            'MAIL_SMTP_PORT=2525; MAIL_SMTPS_PORT=465; MAIL_SUBMISSION_PORT=587; MAIL_IMAPS_PORT=993; MAIL_SIEVE_PORT=4190; WG_UDP_PORT=51820\n'
            + helpers + '\n' + builder + '\nbuild_docker_user_rules\n'
        )
        self.assertEqual(res_c.returncode, 0, res_c.stderr)
        for p in ('8000', '6001', '6002'):
            self.assertIn(f'--ctorigdstport {p} -j RETURN', res_c.stdout)
        self.assertNotIn('--ctorigdstport 8080', res_c.stdout)

        # 3) DPkg::Lock::Timeout=120 present across install.sh and host apt scripts; external firewall & Btrfs guards in harden.sh
        self.assertIn('FIREWALL_MODE" = "external"', HARDEN)
        self.assertIn('DPkg::Lock::Timeout=120', HARDEN)
        self.assertIn('chattr +C /swapfile', HARDEN)
        self.assertIn('SERVERUP_RETIRED_SSH_PORT', HARDEN)
        self.assertIn('br-coolify', HARDEN)

        docker_sh = (ROOT / 'system/docker.sh').read_text(encoding='utf-8')
        self.assertIn('podman', docker_sh.lower())
        self.assertIn('ensure_docker_apt_repo', docker_sh)
        self.assertIn('SERVERUP_ALLOW_DOCKER_RESTART', docker_sh)
        self.assertIn('live-restore', docker_sh)
        self.assertIn('caddy/Caddyfile', docker_sh)

        engines_sh = (ROOT / 'system/engines.sh').read_text(encoding='utf-8')
        self.assertIn('dokploy-traefik.timer', engines_sh)
        self.assertIn('ADVERTISE_ADDR=127.0.0.1', engines_sh)
        self.assertIn('DOCKER_SWARM_INIT_ARGS="--listen-addr 127.0.0.1:2377"', engines_sh)
        self.assertIn('br-coolify', engines_sh)
        self.assertIn('ssh-keygen -y', engines_sh)
        self.assertIn('coolify-ssh', engines_sh)

        # 4) install.sh ref validator rejects option injection & traversal
        install_sh = (ROOT / 'install.sh').read_text(encoding='utf-8')
        ref_fn = install_sh[install_sh.index('validate_git_ref() {'):install_sh.index('ensure_prereqs() {')]
        self.assertEqual(bash(ref_fn + '\nvalidate_git_ref v4.2.0 && validate_git_ref main\n').returncode, 0)
        for bad_ref in ('--upload-pack=x', '../etc', 'a..b', ''):
            self.assertNotEqual(bash(ref_fn + f'\nvalidate_git_ref {bad_ref!r}\n').returncode, 0)
        self.assertIn('upgrade_non_git_install', install_sh)
        self.assertNotIn('|| true\n      git -C', install_sh)


if __name__ == '__main__':
    unittest.main()
