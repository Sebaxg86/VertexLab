import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sims.iracing_ini import enable_all_iracing_auto_logs, enable_iracing_auto_log, inspect_iracing_app_ini


class IracingAppIniTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_reports_not_ready_and_refuses_blind_write(self):
        missing = self.root / 'app.ini'
        info = inspect_iracing_app_ini(missing)
        self.assertFalse(info['exists'])
        self.assertFalse(info['ready'])
        with self.assertRaisesRegex(ValueError, 'app.ini'):
            enable_iracing_auto_log(missing)

    def test_enables_autolog_preserving_inline_comments_crlf_and_backup(self):
        ini = self.root / 'app.ini'
        original = (
            '[Graphics]\r\n'
            'fullScreen=1\r\n'
            '\r\n'
            '[Misc]\r\n'
            'irsdkAutoLogDisk=0                      \t; Automatically log disk telemetry\r\n'
            'irsdkEnableDisk=0                       \t; enable disk based telemetry\r\n'
            'irsdkEnableMem=1                        \t; enable memory based telemetry\r\n'
            'irsdkLogSetup=1                         \t; Log setup\r\n'
        )
        ini.write_bytes(original.encode('utf-8'))

        before = inspect_iracing_app_ini(ini)
        self.assertTrue(before['exists'])
        self.assertFalse(before['autoLogDisk'])
        self.assertFalse(before['enableDisk'])
        self.assertTrue(before['enableMem'])
        self.assertFalse(before['ready'])

        after = enable_iracing_auto_log(ini)
        self.assertTrue(after['ready'])
        self.assertTrue(after['autoLogDisk'])
        self.assertTrue(after['enableDisk'])
        self.assertTrue(after['updated'])

        updated_bytes = ini.read_bytes()
        self.assertIn(b'\r\n', updated_bytes)
        updated_text = updated_bytes.decode('utf-8')
        self.assertIn('irsdkAutoLogDisk=1                      \t; Automatically log disk telemetry', updated_text)
        self.assertIn('irsdkEnableDisk=1                       \t; enable disk based telemetry', updated_text)
        self.assertIn('fullScreen=1', updated_text)

        backup = self.root / 'app.ini.vertexlab.bak'
        self.assertTrue(backup.exists())
        self.assertEqual(backup.read_bytes(), original.encode('utf-8'))

        # Idempotent second call does not clobber backup or re-mark updated.
        second = enable_iracing_auto_log(ini)
        self.assertTrue(second['ready'])
        self.assertFalse(second['updated'])
        self.assertEqual(backup.read_bytes(), original.encode('utf-8'))

    def test_inserts_key_when_missing_from_misc_or_creates_section(self):
        ini = self.root / 'app_no_key.ini'
        ini.write_text('[Misc]\notherKey=42\n\n[Audio]\nvol=1\n', encoding='utf-8')
        res = enable_iracing_auto_log(ini)
        self.assertTrue(res['ready'])
        text = ini.read_text(encoding='utf-8')
        self.assertIn('otherKey=42\nirsdkAutoLogDisk=1\n\n[Audio]', text)

        ini2 = self.root / 'app_no_misc.ini'
        ini2.write_text('[Audio]\nvol=1\n', encoding='utf-8')
        res2 = enable_iracing_auto_log(ini2)
        self.assertTrue(res2['ready'])
        self.assertIn('[Misc]\nirsdkAutoLogDisk=1\n', ini2.read_text(encoding='utf-8'))

    def test_enable_all_iracing_auto_logs_updates_multiple_ini_files(self):
        d1 = self.root / 'local' / 'iRacing'
        d2 = self.root / 'onedrive' / 'iRacing'
        d1.mkdir(parents=True)
        d2.mkdir(parents=True)
        (d1 / 'app.ini').write_text('[Misc]\nirsdkAutoLogDisk=0\n', encoding='utf-8')
        (d2 / 'app.ini').write_text('[Misc]\nirsdkAutoLogDisk=0\n', encoding='utf-8')

        with patch('sims.iracing_ini.candidate_iracing_dirs', return_value=[d1, d2]), \
             patch('sims.iracing_ini.windows_documents_dir', return_value=self.root / 'local'):
            results = enable_all_iracing_auto_logs()

        self.assertEqual(len(results), 2)
        self.assertTrue(all(r['ready'] and r['updated'] for r in results))
        self.assertTrue(inspect_iracing_app_ini(d1 / 'app.ini')['ready'])
        self.assertTrue(inspect_iracing_app_ini(d2 / 'app.ini')['ready'])


if __name__ == '__main__':
    unittest.main()
