"""Failure notification tests never connect to Telegram."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('notify', Path(__file__).resolve().parents[1] / 'stack/backup/backup-failure.py')
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)


class Notifications(unittest.TestCase):
    def test_daemon_independent_configuration_and_no_secret_errors(self):
        env = {'TELEGRAM_BOT_TOKEN': '123:fixture_secret', 'TELEGRAM_CHAT_ID': '123'}
        result = subprocess.CompletedProcess([], 0, json.dumps({'services': {'backup': {'environment': env}}}))
        with patch.object(notify.subprocess, 'run', return_value=result) as command, patch.object(notify.urllib.request, 'urlopen', side_effect=ValueError('fixture_secret')) as request, contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(notify.main(), 1)
            self.assertIn('config', command.call_args.args[0])
            self.assertNotIn('exec', command.call_args.args[0])
            self.assertEqual(request.call_args.kwargs['timeout'], 10)
            self.assertNotIn('fixture_secret', output.getvalue())

    def test_unconfigured_notification_does_not_send(self):
        result = subprocess.CompletedProcess([], 0, '{"services":{"backup":{"environment":{}}}}')
        with patch.object(notify.subprocess, 'run', return_value=result), patch.object(notify.urllib.request, 'urlopen') as request, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(notify.main(), 0)
            request.assert_not_called()

    def test_fallback_to_dotenv_when_compose_config_fails(self):
        import tempfile

        class OkResp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text("TELEGRAM_BOT_TOKEN='123:fallback_token'\nTELEGRAM_CHAT_ID=999\n")
            err = subprocess.CalledProcessError(1, ['docker', 'compose'])
            with patch.object(notify.subprocess, 'run', side_effect=err), patch.object(notify.urllib.request, 'urlopen', return_value=OkResp(b'{"ok": true}')) as req:
                self.assertEqual(notify.main(root), 0)
                self.assertIn('123:fallback_token', req.call_args.args[0].full_url)


if __name__ == '__main__':
    unittest.main()
