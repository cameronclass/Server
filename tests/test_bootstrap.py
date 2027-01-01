"""Host hardening, official Openship engine primitives & SSH security regressions."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARDEN = (ROOT / "system/harden.sh").read_text(encoding="utf-8")
SSH_SH = (ROOT / "system/ssh.sh").read_text(encoding="utf-8")
ENGINES_SH = (ROOT / "system/engines.sh").read_text(encoding="utf-8")
DOCKER_SH = (ROOT / "system/docker.sh").read_text(encoding="utf-8")


def bash(source: str):
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + source], text=True, capture_output=True)


class BootstrapV5Tests(unittest.TestCase):
    def test_shell_syntax(self):
        scripts = [ROOT / "install.sh", *sorted((ROOT / "system").glob("*.sh"))]
        result = subprocess.run(["bash", "-n", *map(str, scripts)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_supported_os_includes_debian_13(self):
        self.assertIn("ubuntu:22.04|ubuntu:24.04|debian:12|debian:13", HARDEN)

    def test_failed_ssh_discovery_cannot_reach_firewall(self):
        block = HARDEN[HARDEN.index("sshd -t"):HARDEN.index("# Read active profiles")]
        for mock in ["sshd() { return 1; }", "sshd() { return 0; }", "sshd() { [ \"$1\" != -T ] || echo 'port 70000'; }"]:
            result = bash('systemctl() { return 1; }\nss() { return 0; }\nSSH_CONNECTION=""\n' + mock + "\n" + block + "\necho MUTATION_REACHED")
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("MUTATION_REACHED", result.stdout)

    def test_multisource_ssh_ports_preserve_connection_and_fail2ban_ports(self):
        block = HARDEN[HARDEN.index("sshd -t"):HARDEN.index("# Read active profiles")]
        port_line = next(line for line in HARDEN.splitlines() if line.startswith("port = $("))
        result = bash(
            'systemctl() { return 1; }\nss() { return 0; }\n'
            'SSH_CONNECTION="203.0.113.5 55000 198.51.100.1 2299"\n'
            "sshd() { [ \"$1\" != -T ] || printf 'port 2222\\n'; }\n"
            + block + "\ncat <<EOF\n" + port_line + "\nEOF\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "port = 2222,2299")

    def test_nested_match_policy_refused(self):
        parser = SSH_SH.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "nested").write_text("Match Address 10.0.0.0/8\nPasswordAuthentication yes\n")
            (root / "include").write_text(f"Include {root}/nested\n")
            (root / "config").write_text(f"Include {root}/include\n")
            result = subprocess.run(["python3", "-c", parser, str(root / "config")], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Match policy", result.stderr)

    @unittest.skipUnless(shutil.which("sshd") and shutil.which("ssh-keygen"), "OpenSSH required")
    def test_earlier_cloud_password_settings_cannot_override_hardening(self):
        fn_block = SSH_SH[SSH_SH.index("build_kex_list() {"):SSH_SH.index("cmd_provision() {")]
        header_res = bash(fn_block + "\nbuild_hardening_header key 2222\n")
        self.assertEqual(header_res.returncode, 0, header_res.stderr)
        header = header_res.stdout
        self.assertIn("Ciphers chacha20-poly1305@openssh.com", header)
        self.assertIn("Port 2222", header)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(root / "key")], check=True)
            (root / "cloud.conf").write_text("PasswordAuthentication yes\nKbdInteractiveAuthentication yes\nUsePAM yes\n")
            (root / "config").write_text(header + f"\nInclude {root}/cloud.conf\nHostKey {root}/key\n")
            result = subprocess.run([shutil.which("sshd"), "-T", "-f", str(root / "config")], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for expected in [
                "passwordauthentication no",
                "permitrootlogin no",
                "permitemptypasswords no",
                "permituserenvironment no",
                "compression no",
                "usedns no",
                "authenticationmethods publickey",
                "loglevel VERBOSE",
                "clientaliveinterval 300",
                "banner /etc/issue.net",
                "port 2222",
            ]:
                self.assertIn(expected, result.stdout.splitlines())

        # Password stdin check allows any non-empty password (<8 chars ok) and rejects empty input
        pw_check = SSH_SH[SSH_SH.index('local user_pw=""'):SSH_SH.index('if [ "$sudo_mode" = "password" ]')]
        ok_short = bash('check_pw() {\n  local password_stdin=1\n  ' + pw_check + '\n  echo "OK:${user_pw}"\n}\nprintf "1234\\n" | check_pw\n')
        self.assertEqual(ok_short.returncode, 0, ok_short.stderr)
        self.assertEqual(ok_short.stdout.strip(), "OK:1234")
        bad_empty = bash('check_pw() {\n  local password_stdin=1\n  ' + pw_check + '\n}\nprintf "\\n" | check_pw\n')
        self.assertNotEqual(bad_empty.returncode, 0)

    def test_docker_user_firewall_gates_web_mail_and_blocks_rfc1918_and_leading_zeros(self):
        helpers = HARDEN[HARDEN.index("has_profile() {"):HARDEN.index('echo "[1/5]')]
        builder = HARDEN[HARDEN.index("build_docker_user_rules() {"):HARDEN.index("DOCKER_USER_RULES=$(")]

        # Openship + OPEN_MAIL_PORTS=1 emits 80/443 + 25/465/587/993/4190 in both v4 and v6
        for fam in ("v4", "v6"):
            res = bash(
                f'ACTIVE_PROFILES="" DEPLOY_ENGINE=openship OPEN_MAIL_PORTS=1\n'
                + helpers + "\n" + builder + f"\nbuild_docker_user_rules {fam}\n"
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            for p in ("80", "443", "25", "465", "587", "993", "4190"):
                self.assertIn(f"--ctorigdstport {p} -j RETURN", res.stdout)
            self.assertNotIn("10.0.0.0/8", res.stdout)
            self.assertNotIn("! -m ", res.stdout)
            self.assertIn("-A DOCKER-USER -j DROP", res.stdout)

        # Base / none + OPEN_MAIL_PORTS=0 closes 80, 443, and mail ports
        res_base = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=none OPEN_MAIL_PORTS=0\n'
            + helpers + "\n" + builder + "\nbuild_docker_user_rules v4\n"
        )
        self.assertEqual(res_base.returncode, 0, res_base.stderr)
        for closed in ("80", "443", "25", "587", "993"):
            self.assertNotIn(f"--ctorigdstport {closed}", res_base.stdout)

        # Dokploy panel window + extra ports + denylist/leading-zero rejection
        res_dk = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=dokploy PANEL_EXPOSE_ACTIVE=1 PANEL_EXPOSE_SRC_IP="198.51.100.7"\n'
            'DOCKER_USER_EXTRA_PORTS="8443/tcp,198.51.100.5:9000/udp,08080/tcp,02377/tcp,999.999.999.999:8443/tcp,18789/tcp"\n'
            + helpers + "\n" + builder + "\nbuild_docker_user_rules v4\n"
        )
        self.assertEqual(res_dk.returncode, 0, res_dk.stderr)
        self.assertIn("-A DOCKER-USER -i docker_gwbridge -m conntrack ! --ctstate DNAT -j RETURN", res_dk.stdout)
        self.assertNotIn("! -m ", res_dk.stdout)
        self.assertIn("-s 198.51.100.7 -p tcp -m conntrack --ctstate DNAT --ctorigdstport 3000 -j RETURN", res_dk.stdout)
        self.assertIn("--ctorigdstport 8443 -j RETURN", res_dk.stdout)
        self.assertIn("--ctorigdst 198.51.100.5 --ctorigdstport 9000 -j RETURN", res_dk.stdout)
        for bad in ("08080", "8080", "2377", "999.999.999.999", "18789"):
            self.assertNotIn(bad, res_dk.stdout)

        # IPv6 omits IPv4 literals so ip6tables-restore never crashes
        res_v6 = bash(
            'ACTIVE_PROFILES="" DEPLOY_ENGINE=dokploy PANEL_EXPOSE_ACTIVE=1 PANEL_EXPOSE_SRC_IP="198.51.100.7"\n'
            'DOCKER_USER_EXTRA_PORTS="8443/tcp,198.51.100.5:9000/udp"\n'
            + helpers + "\n" + builder + "\nbuild_docker_user_rules v6\n"
        )
        self.assertEqual(res_v6.returncode, 0, res_v6.stderr)
        self.assertNotIn("198.51.100.7", res_v6.stdout)
        self.assertNotIn("198.51.100.5", res_v6.stdout)
        self.assertNotIn("! -m ", res_v6.stdout)
        self.assertIn("--ctorigdstport 8443 -j RETURN", res_v6.stdout)

    def test_harden_mail_ufw_sweep_openship_bridge_and_trimmed_packages(self):
        # Fallback SEC_JSON includes open_mail_ports:false and drops certbot/apache2-utils/age bloat
        self.assertIn('"open_mail_ports":false', HARDEN)
        for bloat in ("certbot", "apache2-utils", "BASE_PKGS+=(age)"):
            self.assertNotIn(bloat, HARDEN)
        # Safe Lynis OS/kernel hardening present without breaking Docker forwarding or Tailscale loose rp_filter
        for hardening_token in (
            "libpam-tmpdir",
            "debsums",
            "apt-show-versions",
            "auditd",
            "SHA_CRYPT_MIN_ROUNDS",
            "/boot/grub/grub.cfg",
            "NEEDRESTART_MODE=a",
            '--force-confold',
            "kernel.kptr_restrict = 2",
            "kernel.dmesg_restrict = 1",
            "kernel.randomize_va_space = 2",
            "net.core.bpf_jit_harden = 2",
            "fs.suid_dumpable = 0",
            "net.ipv4.conf.all.rp_filter = 2",
            "net.ipv4.conf.all.accept_redirects = 0",
            "Storage=none",
            "/etc/issue.net",
            "install dccp /bin/true",
            "install cramfs /bin/true",
        ):
            self.assertIn(hardening_token, HARDEN)
        self.assertNotIn("net.ipv4.conf.all.rp_filter = 1", HARDEN)
        self.assertNotIn("net.ipv4.ip_forward = 0", HARDEN)
        self.assertIn("openship_default", HARDEN)
        self.assertIn("serverup:openship-ssh", HARDEN)

        # Mail UFW sweep deletes serverup:mail and legacy v4 serverup:SMTP..ManageSieve while preserving user rules; OPEN_MAIL_PORTS=1 opens all 5 ports (TE-5)
        mail_start = HARDEN.index("MAIL_RULE_NUMS=$(")
        mail_block = HARDEN[mail_start:HARDEN.index("if [ -f /etc/ufw/after.rules ];", mail_start)]
        with tempfile.TemporaryDirectory() as tmp:
            ulog = Path(tmp) / "ufw-mail.log"
            sweep = bash(
                f"ULOG={str(ulog)!r}\nOPEN_MAIL_PORTS=0\n"
                'ufw() {\n'
                '  if [ "$1" = "status" ]; then\n'
                '    printf "[ 1] 25/tcp ALLOW IN Anywhere # user-custom-mail\\n[ 2] 25/tcp ALLOW IN Anywhere # serverup:SMTP\\n[ 3] 587/tcp ALLOW IN Anywhere # serverup:mail\\n"\n'
                '    return 0\n'
                '  fi\n'
                '  echo "UFW:$*" >> "$ULOG"\n'
                '}\n' + mail_block + "\n"
            )
            self.assertEqual(sweep.returncode, 0, sweep.stderr)
            calls = ulog.read_text()
            self.assertIn("UFW:--force delete 3", calls)
            self.assertIn("UFW:--force delete 2", calls)
            self.assertNotIn("delete 1", calls)

            ulog_on = Path(tmp) / "ufw-mail-on.log"
            opened = bash(
                f"ULOG={str(ulog_on)!r}\nOPEN_MAIL_PORTS=1\n"
                'ufw() { [ "$1" = "status" ] && return 0; echo "UFW:$*" >> "$ULOG"; }\n'
                + mail_block + "\n"
            )
            self.assertEqual(opened.returncode, 0, opened.stderr)
            on_calls = ulog_on.read_text()
            for mp in (25, 465, 587, 993, 4190):
                self.assertIn(f"UFW:allow {mp}/tcp comment serverup:mail", on_calls)

            # Behavioral SSH_TAILSCALE_ONLY=1 + DEPLOY_ENGINE=openship bridge allowance, sweep preservation & kernel verification (TE-5)
            ts_start = HARDEN.index("OPENSHIP_BRIDGE=")
            ts_block = HARDEN[ts_start:HARDEN.index("ufw default deny incoming", ts_start)]
            kern_start = HARDEN.index('ALLOWED_SSH_IFACES="tailscale0|br-coolify"')
            kern_block = HARDEN[kern_start:HARDEN.index('iptables -S DOCKER-USER', kern_start)]
            ulog_os = Path(tmp) / "ufw-os.log"
            os_ts = bash(
                f"ULOG={str(ulog_os)!r}\nDEPLOY_ENGINE=openship\nSSH_TAILSCALE_ONLY=1\nSSH_PORTS='2222'\nRETIRED_PORT_CONFIRMED=''\n"
                'docker() { echo "br-0123456789ab"; }\n'
                'ip() {\n'
                '  if [ "$1" = "-4" ]; then echo "inet 100.64.1.9/32 scope global tailscale0"; return 0; fi\n'
                '  if [ "$1" = "link" ] && [ "$3" = "br-0123456789ab" ]; then return 0; fi\n'
                '  return 1\n'
                '}\n'
                'ufw() {\n'
                '  if [ "$1" = "status" ]; then\n'
                '    printf "[ 1] 2222/tcp ALLOW IN Anywhere\\n[ 2] 2222/tcp on br-0123456789ab ALLOW IN Anywhere # serverup:openship-ssh\\n"\n'
                '    return 0\n'
                '  fi\n'
                '  echo "UFW:$*" >> "$ULOG"\n'
                '}\n'
                'iptables() {\n'
                '  printf "%s\\n" "-A ufw-user-input -i tailscale0 -p tcp -m tcp --dport 2222 -j ACCEPT" "-A ufw-user-input -i br-0123456789ab -p tcp -m tcp --dport 2222 -j ACCEPT"\n'
                '}\n'
                'ip6tables() { return 0; }\n'
                + ts_block + "\n" + kern_block + "\n"
            )
            self.assertEqual(os_ts.returncode, 0, os_ts.stderr)
            os_calls = ulog_os.read_text()
            self.assertIn("UFW:--force delete 1", os_calls)
            self.assertNotIn("delete 2", os_calls)
            self.assertIn("UFW:allow in on br-0123456789ab to any port 2222 proto tcp comment serverup:openship-ssh", os_calls)
            # Blind STATE_SSH_PORT append removed (SEC-01)
            self.assertNotIn("STATE_SSH_PORT", HARDEN)

    def test_engines_sh_openship_lifecycle_v4_guard_bootstrap_and_safe_stop(self):
        # Extract Openship helpers + commands from system/engines.sh for behavioral verification
        os_block = ENGINES_SH[ENGINES_SH.index("set_openship_env() {"):ENGINES_SH.index("ensure_live_restore_disabled() {")]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ohome = root / "openship-home"
            (ohome / "bin").mkdir(parents=True)
            log_file = root / "openship.log"
            fake_os = ohome / "bin" / "openship"
            fake_os.write_text(
                f"#!/usr/bin/env bash\n"
                f"printf 'HOME=%s OPENSHIP_HOME=%s PW=%s ARGS=%s\\n' \"$HOME\" \"$OPENSHIP_HOME\" \"${{OPENSHIP_ADMIN_PASSWORD:-}}\" \"$*\" >> {str(log_file)!r}\n"
            )
            fake_os.chmod(0o755)

            # 1) Fresh bootstrap passes --non-interactive + --admin-email + --acme-email + --host-ssh-port/user & seeds OPENSHIP_BIND_ADDR=127.0.0.1
            r1 = bash(
                f'OPENSHIP_HOME={str(ohome)!r}\nOPENSHIP_BOOTSTRAP=1\nexport OPENSHIP_ADMIN_PASSWORD="MySecret123!"\n'
                'docker() { return 1; }\n'
                + os_block + '\n'
                'cmd_openship_start "https://server.demo.example" "admin@demo.example" "2222" "alice"\n'
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            bind_env = (ohome / "compose/.env").read_text(encoding="utf-8")
            self.assertIn("OPENSHIP_BIND_ADDR=127.0.0.1", bind_env)
            l1 = log_file.read_text(encoding="utf-8").splitlines()[-1]
            self.assertIn("HOME=/root", l1)
            self.assertIn("PW=MySecret123!", l1)
            self.assertIn("--public-url https://server.demo.example --managed-edge --acme-email admin@demo.example", l1)
            self.assertIn("--host-ssh-port 2222 --host-ssh-user alice", l1)
            self.assertIn("--non-interactive --admin-email admin@demo.example", l1)

            # 2) Existing install (any non-seed key in compose/.env) NEVER passes --non-interactive or OPENSHIP_ADMIN_PASSWORD, and uses --no-host-control when ssh_user empty
            (ohome / "compose/.env").write_text(bind_env + "CUSTOM_KEY=abc123\n", encoding="utf-8")
            r2 = bash(
                f'OPENSHIP_HOME={str(ohome)!r}\nOPENSHIP_BOOTSTRAP=1\nexport OPENSHIP_ADMIN_PASSWORD="ShouldNotLeak"\n'
                'docker() { return 1; }\n'
                + os_block + '\n'
                'cmd_openship_start "https://new.demo.example" "admin@demo.example" "2222" ""\n'
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            l2 = log_file.read_text(encoding="utf-8").splitlines()[-1]
            self.assertNotIn("--non-interactive", l2)
            self.assertNotIn("ShouldNotLeak", l2)
            self.assertIn("--no-host-control", l2)

            # 3) Legacy v4 container OR volume collision refuses silent takeover
            r3 = bash(
                f'OPENSHIP_HOME={str(ohome)!r}\n'
                'docker() { [ "$1" = "ps" ] && echo "openship-api" && return 0; return 1; }\n'
                + os_block + '\n'
                'cmd_openship_start "https://server.demo.example" "admin@demo.example"\n'
            )
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("legacy serverup v4 Openship", r3.stderr)

            r3_vol = bash(
                f'OPENSHIP_HOME={str(ohome)!r}\n'
                'docker() { [ "$1" = "volume" ] && [ "$2" = "inspect" ] && [ "$3" = "openship-postgres" ] && return 0; return 1; }\n'
                + os_block + '\n'
                'cmd_openship_start "https://server.demo.example" "admin@demo.example"\n'
            )
            self.assertNotEqual(r3_vol.returncode, 0)
            self.assertIn("openship-postgres", r3_vol.stderr)

            # 4) openship-stop runs openship stop + stops containers without -v
            dlog = root / "docker.log"
            r4 = bash(
                f'OPENSHIP_HOME={str(ohome)!r}\nDLOG={str(dlog)!r}\n'
                'docker() { if [ "$1" = "ps" ]; then echo "cid123"; else echo "DOCKER:$*" >> "$DLOG"; fi; }\n'
                + os_block + '\n'
                'cmd_openship_stop\n'
            )
            self.assertEqual(r4.returncode, 0, r4.stderr)
            self.assertIn("ARGS=stop", log_file.read_text(encoding="utf-8"))
            d_calls = dlog.read_text(encoding="utf-8")
            self.assertIn("DOCKER:update --restart=no cid123", d_calls)
            self.assertIn("DOCKER:stop cid123", d_calls)
            self.assertNotIn(" -v", d_calls)

    def test_docker_sh_cleans_stale_backup_units_and_keeps_only_edge_proxy(self):
        self.assertIn("ensure_network edge-proxy", DOCKER_SH)
        for removed_net in ("data-internal", "data-app", "data-mail-internal", "data-proxy-egress"):
            self.assertNotIn(removed_net, DOCKER_SH)
        self.assertIn("data-backup.timer", DOCKER_SH)
        self.assertIn("rm -f /etc/systemd/system/data-backup.timer", DOCKER_SH)
        self.assertIn('base / "caddy" / "Caddyfile"', DOCKER_SH)
        self.assertIn("O_NOFOLLOW", DOCKER_SH)
        self.assertIn('runuser -u "$SERVER_USER"', DOCKER_SH)
        self.assertIn("EnvironmentFile=-/etc/serverup/server.conf", DOCKER_SH)
        # Stopped dockerd yields clean integer "0" under set -o pipefail
        rc_line = next(line for line in DOCKER_SH.splitlines() if line.startswith("RUNNING_CONTAINERS="))
        r_cnt = bash('docker() { return 1; }\n' + rc_line + '\n[ "$RUNNING_CONTAINERS" -eq 0 ] && echo "OK:$RUNNING_CONTAINERS"\n')
        self.assertEqual(r_cnt.returncode, 0, r_cnt.stderr)
        self.assertEqual(r_cnt.stdout.strip(), "OK:0")

    def test_shell_and_agents_scripts_invariants(self):
        shell_sh = (ROOT / "system/shell.sh").read_text(encoding="utf-8")
        self.assertIn("zsh zsh-autosuggestions zsh-syntax-highlighting", shell_sh)
        self.assertIn("JetBrainsMono Nerd Font", shell_sh)
        self.assertIn("[[ -o interactive ]] || return", shell_sh)

        agents_sh = (ROOT / "system/agents.sh").read_text(encoding="utf-8")
        self.assertIn('runuser -u "$TARGET_USER" -- env -i', agents_sh)
        self.assertIn("https://astral.sh/uv/install.sh", agents_sh)
        self.assertIn("--guardrails-json", agents_sh)
        for token in ("omp.sh/install", "command-code@latest", "install-orca-server.sh", "@getpaseo/cli", "tinyasr-openai", "onnx-asr[cpu,hub]", "voice_server.py", "speaches:latest-cpu", "${sp_host}:8766:8000", "LOOPBACK_HOST_URL=http://127.0.0.1:8000", "configure_paseo_voice"):
            self.assertIn(token, agents_sh)
        for removed in ("agy-swap)", "hapi)", "cloudcli)", "happy)", "rtk)", "hermes)", "openclaw)"):
            self.assertNotIn(removed, agents_sh)

        # Behavioral check: build_agent_service_unit binds strictly to loopback (or validated Tailscale/Docker bridge)
        unit_fn = agents_sh[agents_sh.index("build_agent_service_unit() {"):agents_sh.index("cmd_service() {")]
        for tid, bpath, extra_env, expected in (
            ("orca", "/home/alice/.local/bin/orca-ide", "", "serve --bind 127.0.0.1 --port 6768 --pairing-address 127.0.0.1"),
            ("orca", "/home/alice/.local/bin/orca-ide", "ORCA_BIND_IP=100.64.1.20", "serve --bind 100.64.1.20 --port 6768 --pairing-address 100.64.1.20"),
            ("orca", "/home/alice/.local/bin/orca-ide", "ORCA_BIND_IP=0.0.0.0", "serve --bind 127.0.0.1 --port 6768 --pairing-address 127.0.0.1"),
            ("paseo", "/home/alice/.npm-global/bin/paseo", "", 'PASEO_LISTEN=127.0.0.1:6767'),
            ("paseo", "/home/alice/.npm-global/bin/paseo", "PASEO_BIND_HOST=0.0.0.0", 'PASEO_LISTEN=127.0.0.1:6767'),
            ("t3code", "/home/alice/.local/bin/t3", "T3_BIND_HOST=0.0.0.0", "serve --host 127.0.0.1 --port 3773"),
            ("skillshare-ui", "/home/alice/.local/bin/skillshare", "SKILLSHARE_UI_HOST=0.0.0.0", "ui --host 127.0.0.1 --port 19420 --no-open"),
            ("voice-asr", "/home/alice/.local/share/serverup-voice/venv/bin/python", "VOICE_ASR_BIND_HOST=0.0.0.0", 'VOICE_HOST=127.0.0.1'),
            ("tinyasr", "/home/alice/.local/bin/tinyasr-server", "", 'PORT=8765'),
        ):
            ures = bash(f'TARGET_USER=alice USER_GROUP=alice USER_HOME=/home/alice USER_PATH=/usr/bin {extra_env}\n{unit_fn}\nbuild_agent_service_unit {tid} {bpath}\n')
            self.assertEqual(ures.returncode, 0, ures.stderr)
            self.assertIn(expected, ures.stdout)
            self.assertNotIn("0.0.0.0", ures.stdout)

        install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("stack/backup", install_sh)
        self.assertIn(r"\033[2J\033[3J\033[H", install_sh)
        ref_fn = install_sh[install_sh.index("validate_git_ref() {"):install_sh.index("ensure_prereqs() {")]
        self.assertEqual(bash(ref_fn + "\nvalidate_git_ref v5.0.0 && validate_git_ref main\n").returncode, 0)
        for bad_ref in ("--upload-pack=x", "../etc", "a..b", ""):
            self.assertNotEqual(bash(ref_fn + f"\nvalidate_git_ref {bad_ref!r}\n").returncode, 0)


if __name__ == "__main__":
    unittest.main()
