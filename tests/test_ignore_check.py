"""The ignore gate validates tracked comments and caps their total at a Git ref."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import override
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'devtools/ignore_check.py'


class IgnoreCheckTests(unittest.TestCase):
    root: Path = Path()

    @override
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix='cvr-ignore-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Offline Test')
        self.git('config', 'user.email', 'offline@example.invalid')
        self.commit_base('value = 1\n')

    def git(self, *args: str) -> None:
        _ = subprocess.run(['git', '-C', str(self.root), *args], check=True,
                           capture_output=True, text=True)

    def write(self, source: str, path: str = 'app.py') -> None:
        _ = (self.root / path).write_text(source, encoding='utf-8')

    def commit_base(self, source: str) -> None:
        self.write(source)
        self.git('add', 'app.py')
        self.git('commit', '-qm', 'fixture')

    def check(self, base: str = 'HEAD') -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT), '--base', base],
                              cwd=self.root, capture_output=True, text=True)

    def test_type_ignore_fails_with_location(self) -> None:
        self.write('value = 1\nvalue = 2  # type: ignore[assignment]\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('app.py:2: type: ignore is forbidden', result.stdout)

    def test_other_checker_directives_fail_with_location(self) -> None:
        for comment in ('# pyright: basic', '# pyright: strict', '# pyright: reportAny=false',
                        '# pyright: reportMissingImports=none', '# mypy: ignore-errors',
                        '# mypy: disable-error-code="assignment"',
                        '# pyright: ignore[reportAny] reason # pyright: basic'):
            with self.subTest(comment=comment):
                self.write('value = 1\n' + comment + '\n')
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn('app.py:2:', result.stdout)
                self.assertIn('directive is forbidden', result.stdout)

    def test_plain_type_comments_remain_allowed(self) -> None:
        self.write('value = 1  # type: int\n' +
                   'def identity(value):  # type: (int) -> int\n    return value\n')
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Pyright ignore comments: 0 -> 0', result.stdout)

    def test_pyright_ignore_requires_nonempty_rule_list(self) -> None:
        for comment in ('# pyright: ignore', '# pyright: ignore  reason',
                        '# pyright: ignore[] reason', '# pyright: ignore[ ] reason',
                        '# pyright: ignore[reportArgumentType,] reason',
                        '# pyright: ignore[reportArgumentType reason'):
            with self.subTest(comment=comment):
                self.write('value = 1  ' + comment + '\n')
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn('app.py:1: pyright: ignore requires a nonempty rule list', result.stdout)

    def test_pyright_ignore_requires_reason_after_bracket(self) -> None:
        for suffix in ('', '   ', '  #   ', 'reason', ', reportAny=false reason'):
            with self.subTest(suffix=suffix):
                self.write('value = 1  # pyright: ignore[reportArgumentType]' + suffix + '\n')
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn('app.py:1: pyright: ignore requires a nonempty reason after the rule list',
                              result.stdout)

    def test_count_increase_fails_across_new_and_deleted_tracked_files(self) -> None:
        self.commit_base('value = 1  # pyright: ignore[reportArgumentType] existing reason\n')
        (self.root / 'app.py').unlink()
        self.write('value = 1  # pyright: ignore[reportArgumentType] first reason\n' +
                   'value = 2  # pyright: ignore[reportArgumentType, reportUnknownVariableType] second reason\n',
                   'new.py')
        self.git('add', 'new.py')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Pyright ignore comments: 1 -> 2', result.stdout)
        self.assertIn('count increased against HEAD', result.stdout)

    def test_count_growth_reports_increased_files_not_unchanged_later_files(self) -> None:
        comment = '# pyright: ignore[reportArgumentType] existing reason\n'
        self.write(comment, 'z_existing.py')
        self.git('add', 'z_existing.py')
        self.commit_base(comment)
        self.write(comment * 3)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('app.py: pyright: ignore count increased 1 -> 3', result.stdout)
        self.assertNotIn('z_existing.py', result.stdout)
        self.assertIn('Pyright ignore comments: 2 -> 4', result.stdout)

    def test_count_relocation_without_total_growth_passes(self) -> None:
        comment = '# pyright: ignore[reportArgumentType] existing reason\n'
        self.commit_base(comment)
        self.write('value = 1\n')
        self.write(comment, 'new.py')
        self.git('add', 'new.py')
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Pyright ignore comments: 1 -> 1', result.stdout)

    def test_clean_equal_and_lower_counts_pass_at_named_ref(self) -> None:
        original = ('value = 1  # pyright: ignore[reportArgumentType, reportUnknownVariableType] existing reason\n'
                    '# pyright: ignore[reportArgumentType] # second reason\n')
        self.commit_base(original)
        self.git('tag', 'ignore-base')
        self.commit_base('value = 1\n')
        for source, count in ((original, 2), (original.splitlines()[0] + '\n', 1), ('value = 1\n', 0)):
            with self.subTest(count=count):
                self.write(source)
                result = self.check('ignore-base')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f'Pyright ignore comments: 2 -> {count}', result.stdout)

    def test_strings_untracked_files_and_non_python_files_are_ignored(self) -> None:
        source = ('text = "# type: ignore"\n'
                  'other = "# pyright: ignore"\n'
                  'multiline = """\n# pyright: ignore[reportArgumentType]\n"""\n')
        self.commit_base(source)
        self.write('value = 1  # type: ignore\n', 'untracked.py')
        self.write('# pyright: ignore\n', 'notes.txt')
        self.git('add', 'notes.txt')
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Pyright ignore comments: 0 -> 0', result.stdout)

    def test_all_offending_comments_are_reported(self) -> None:
        self.write('value = 1  # type: ignore\n' +
                   'value = 2  # pyright: ignore\n' +
                   'value = 3  # pyright: ignore[reportArgumentType]\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        for line in (1, 2, 3):
            self.assertIn(f'app.py:{line}:', result.stdout)
        self.assertIn('Pyright ignore comments: 0 -> 2', result.stdout)

    def test_invalid_ref_fails_clearly(self) -> None:
        result = self.check('missing-ref')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Cannot check ignore comments:', result.stderr)

    def test_unreadable_python_tokens_fail_clearly(self) -> None:
        self.write('text = """unterminated\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Cannot check ignore comments:', result.stderr)

    @unittest.skipUnless(os.name == 'posix', 'Non-UTF-8 filenames require POSIX')
    def test_non_utf8_tracked_filename_fails_clearly_in_working_tree_and_base(self) -> None:
        path = os.fsdecode(b'invalid-\xff.py')
        self.write('value = 1\n', path)
        self.git('add', path)
        for location in ('working tree', 'base'):
            with self.subTest(location=location):
                if location == 'base':
                    self.git('commit', '-qm', 'non-UTF-8 filename fixture')
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn('Cannot check ignore comments: Git returned a non-UTF-8 repository path',
                              result.stderr)
                self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    _ = unittest.main()
