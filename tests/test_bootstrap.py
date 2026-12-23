"""Bootstrap security regressions; only temporary fixtures and mocked commands."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OS_SEC = (ROOT / 'bootstrap/02-os-security.sh').read_text()
INIT = (ROOT / 'scripts/init-user.sh').read_text()


def bash(source):
    return subprocess.run(['bash', '-c', 'set -euo pipefail\n' + source], text=True, capture_output=True)


class BootstrapTests(unittest.TestCase):
    def test_shell_syntax(self):
        scripts = [
            ROOT / 'setup.sh',
            *sorted((ROOT / 'bootstrap').glob('*.sh')),
            *sorted((ROOT / 'scripts').glob('*.sh')),
        ]
        result = subprocess.run(['bash', '-n', *map(str, scripts)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_ssh_discovery_cannot_reach_firewall(self):
        block = OS_SEC[OS_SEC.index('sshd -t'):OS_SEC.index('# Read active profiles')]
        for mock in ['sshd() { return 1; }', 'sshd() { return 0; }', "sshd() { [ \"$1\" != -T ] || echo 'port 70000'; }"]:
            result = bash(mock + '\n' + block + '\necho MUTATION_REACHED')
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('MUTATION_REACHED', result.stdout)

    def test_nonstandard_ssh_ports_reach_fail2ban_fallback(self):
        block = OS_SEC[OS_SEC.index('sshd -t'):OS_SEC.index('# Read active profiles')]
        port_line = next(line for line in OS_SEC.splitlines() if line.startswith('port = $('))
        result = bash("sshd() { [ \"$1\" != -T ] || printf 'port 2222\\nport 2200\\n'; }\n" + block + '\ncat <<EOF\n' + port_line + '\nEOF\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'port = 2222,2200')

    def test_invalid_key_fails_before_user_changes(self):
        block = INIT[INIT.index('  [[ "$SSH_PUB_KEY" !='):INIT.index('  printf \'%s ALL=')]
        with tempfile.TemporaryDirectory() as folder:
            result = bash(f'workdir={folder!r}\nSSH_PUB_KEY="ssh-ed25519 AAAA"\n' + block + '\necho USER_CHANGED')
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('USER_CHANGED', result.stdout)

    def test_nested_match_policy_refused(self):
        parser = INIT.split('<<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]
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
        header = INIT.split("<<'CONFIG'\n", 1)[1].split('\nCONFIG\n', 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(root / 'key')], check=True)
            (root / 'cloud.conf').write_text('PasswordAuthentication yes\nKbdInteractiveAuthentication yes\nUsePAM yes\n')
            (root / 'config').write_text(header + f'\nInclude {root}/cloud.conf\nHostKey {root}/key\n')
            result = subprocess.run([shutil.which('sshd'), '-T', '-f', str(root / 'config')], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for expected in ['passwordauthentication no', 'kbdinteractiveauthentication no', 'permitrootlogin no', 'authenticationmethods publickey']:
                self.assertIn(expected, result.stdout.splitlines())

    def test_git_key_name_cannot_escape_ssh_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(['bash', str(ROOT / 'scripts/setup-git-ssh.sh'), '../bad'], env={**os.environ, 'HOME': folder}, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((Path(folder) / '.ssh').exists())


if __name__ == '__main__':
    unittest.main()
