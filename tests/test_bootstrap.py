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
        header = SSH_SH.split("<<'CONFIG'\n", 1)[1].split('\nCONFIG\n', 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(root / 'key')], check=True)
            (root / 'cloud.conf').write_text('PasswordAuthentication yes\nKbdInteractiveAuthentication yes\nUsePAM yes\n')
            (root / 'config').write_text(header + f'\nInclude {root}/cloud.conf\nHostKey {root}/key\n')
            result = subprocess.run([shutil.which('sshd'), '-T', '-f', str(root / 'config')], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for expected in ['passwordauthentication no', 'kbdinteractiveauthentication no', 'permitrootlogin no', 'authenticationmethods publickey']:
                self.assertIn(expected, result.stdout.splitlines())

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


if __name__ == '__main__':
    unittest.main()
