import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'scripts').mkdir()
        shutil.copy(ROOT / 'scripts/validate.py', self.root / 'scripts')
        self.index = self.root / 'report.md'
        self.evidence = self.root / 'evidence.md'
        self.week = self.root / 'reports/2026-W49.md'

    def validate(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, 'scripts/validate.py', *args], cwd=self.root,
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return result.stderr

    def test_first_check_is_read_only(self):
        self.assertIn('--refresh', self.validate(success=False))
        self.assertFalse(self.index.exists())
        self.assertFalse(self.evidence.exists())
        self.assertFalse(self.week.parent.exists())

    def test_empty_start_and_refresh_preserve_notes(self):
        self.validate('--refresh')
        self.assertTrue(self.week.parent.is_dir())
        self.assertTrue(self.evidence.is_file())
        self.validate()
        self.evidence.write_text('Ручные заметки', encoding='utf-8')
        with self.index.open('a', encoding='utf-8') as stream:
            stream.write('Моя пометка\n')
        shutil.copy(ROOT / 'templates/report.md', self.week)
        self.validate('--refresh')
        self.validate()
        index = self.index.read_text(encoding='utf-8')
        self.assertIn('reports/2026-W49.md', index)
        self.assertIn('Моя пометка', index)
        self.assertEqual(self.evidence.read_text(encoding='utf-8'), 'Ручные заметки')

    def test_week_before_index(self):
        self.week.parent.mkdir()
        shutil.copy(ROOT / 'templates/report.md', self.week)
        self.validate('--refresh')
        self.validate()
        previous = self.index.read_bytes(), self.week.read_bytes()
        self.validate('--refresh')
        self.assertEqual(previous, (self.index.read_bytes(), self.week.read_bytes()))

    def test_invalid_week_is_not_rewritten(self):
        self.week.parent.mkdir()
        template = (ROOT / 'templates/report.md').read_text(encoding='utf-8')
        for original, replacement, error in [
            ('· 6 ч', '· 5 ч', 'неверная сумма'),
            ('Вторник', 'Среда', 'неверный день недели'),
            ('Замените пример', 'x' * 1001, 'лимит 1000'),
        ]:
            with self.subTest(error=error):
                invalid = template.replace(original, replacement)
                self.week.write_text(invalid, encoding='utf-8')
                self.assertIn(error, self.validate('--refresh', success=False))
                self.assertEqual(self.week.read_text(encoding='utf-8'), invalid)


if __name__ == '__main__':
    unittest.main()
