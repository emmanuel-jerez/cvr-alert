"""Fast, offline policy and Git plumbing checks; never run the verification gates."""
from collections.abc import Callable
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import tempfile
import subprocess
import sys
import time
from typing import TypedDict, override
import unittest
from unittest.mock import patch

from devtools.verify import (main, base_request, select_base, reproduction_command, Commands, Options, PushUpdate, Result, commit_message, cut_at_scissors,
                             check_snapshot, default_branch, install_hooks, is_expired_snapshot, merge_tree, parse_arguments,
                             parse_push_updates, prepare_cache, push_decision, rewrite_snapshot_paths,
                             ruff_command, sanitize_environment, snapshot_directory, validate_commit_message, working_tree)


TIP = 'a' * 40
OLD = 'b' * 40
ZERO = '0' * 40


class CommandHook(TypedDict):
    command: str


class HookMatcher(TypedDict):
    hooks: list[CommandHook]


class HookSettings(TypedDict):
    hooks: dict[str, list[HookMatcher]]


load_settings: Callable[[str], HookSettings] = json.loads


class VerifyPolicyTests(unittest.TestCase):
    def test_snapshot_owns_short_temporary_directory_even_on_interruption(self) -> None:
        with (tempfile.TemporaryDirectory(prefix='cvr-snapshot-test-') as cache,
              patch('devtools.verify.SHARED_TEMPORARY', Path(cache))):
            for interrupted in (False, True):
                with self.subTest(interrupted=interrupted):
                    paths: list[Path] = []
                    try:
                        with snapshot_directory(Path(cache)) as directory:
                            temporary = (directory / 'tmp').resolve()
                            paths.extend((directory, temporary))
                            self.assertEqual(temporary.parent, Path(cache).resolve())
                            self.assertTrue(temporary.name.startswith('cvr-v-'))
                            self.assertTrue(temporary.is_dir())
                            self.assertEqual((temporary / 'owner.pid').read_text(), str(os.getpid()))
                            _ = (temporary / 'child-output').write_text('test')
                            if interrupted:
                                raise InterruptedError('test interruption')
                    except InterruptedError:
                        pass
                    self.assertEqual(len(paths), 2)
                    for path in paths:
                        self.assertFalse(path.exists())

    def test_arguments(self) -> None:
        cases: list[tuple[list[str], Options]] = [([], Options('working-tree')),
                 (['pre-commit'], Options('pre-commit')),
                 (['pre-merge-commit'], Options('pre-merge-commit')),
                 (['install-hooks'], Options('install-hooks')),
                 (['commit-msg', 'message'], Options('commit-msg', ('message',))),
                 (['pre-push', 'origin', 'ssh://host/repo'], Options('pre-push', ('origin', 'ssh://host/repo'))),
                 (['--tree', 'HEAD'], Options('--tree', ('HEAD',))),
                 (['--merged-with', 'origin/main'], Options('--merged-with', ('origin/main',)))]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(parse_arguments(args), expected)
        for args in (['--tree'], ['--merged-with'], ['--merged-with', '--tree'], ['HEAD'],
                     ['--tree', 'HEAD', '--merged-with', 'main'], ['--unknown'], ['pre-commit', 'extra'],
                     ['pre-push', 'origin'], ['commit-msg'], ['--tree', '']):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'Usage:'):
                _ = parse_arguments(args)

    def test_ruff_command_uses_snapshot_pin_and_disables_noqa(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-ruff-pin-') as temporary:
            root = Path(temporary)
            requirements = root / 'requirements-dev.txt'
            for version in ('0.17.1', '0.18.2'):
                _ = requirements.write_text('-r requirements.txt\n# ruff==0.0.1\n'
                                            + f'ruff=={version}\n')
                self.assertEqual(ruff_command(root),
                                 ['uvx', f'ruff@{version}', 'check', '--ignore-noqa', '--no-cache'])

    def test_ruff_command_rejects_missing_unpinned_ambiguous_or_nonliteral_pins(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-ruff-pin-') as temporary:
            root = Path(temporary)
            for contents in ('', '# ruff==0.17.1\n', 'ruff\n', 'ruff>=0.17.1\n',
                             'ruff==*\n', 'ruff==0.17.1\nruff==0.18.2\n',
                             'ruff ==0.17.1\n', 'ruff== 0.17.1\n', 'ruff == 0.17.1\n',
                             'Ruff==0.17.1\n', 'RUFF==0.17.1\n', ' ruff==0.17.1\n',
                             'ruff==0.17.1 \n', 'ruff==0.17.1\t\n', 'ruff==0.17.1 \t\n',
                             'ruff==0.17.1\r\n',
                             'ruff==0.17.1 # correctness linter\n', 'ruff==0.17.1#comment\n'):
                with self.subTest(contents=contents):
                    _ = (root / 'requirements-dev.txt').write_bytes(contents.encode())
                    with self.assertRaisesRegex(ValueError, r'requirements-dev\.txt.*ruff=='):
                        _ = ruff_command(root)

    def test_ruff_runs_and_blocks_failures_in_fast_and_full_checks(self) -> None:
        with (tempfile.TemporaryDirectory(prefix='cvr-ruff-checks-') as temporary,
              snapshot_directory(Path(temporary)) as directory):
            checkout = directory / 'checkout'
            checkout.mkdir()
            marker = (directory / 'tmp').resolve() / 'retained-between-checks'
            _ = marker.write_text('test')
            _ = (checkout / 'requirements-dev.txt').write_text('ruff==0.17.1\n')
            for full in (False, True):
                for ruff_code in (0, 1):
                    with self.subTest(full=full, ruff_code=ruff_code):
                        commands = Commands()
                        calls: list[list[str]] = []

                        def run(args: list[str], _cwd: Path, **_options: object) -> Result:
                            with commands.lock:
                                calls.append(args)
                            return Result(ruff_code if args[0] == 'uvx' else 0, '')

                        with patch.object(commands, 'run', new=run), contextlib.redirect_stdout(io.StringIO()):
                            passed = check_snapshot(commands, checkout, checkout, directory, OLD, full)
                        self.assertEqual([args for args in calls if args[0] == 'uvx'],
                                         [['uvx', 'ruff@0.17.1', 'check', '--ignore-noqa', '--no-cache']])
                        self.assertEqual(passed, ruff_code == 0)
                        self.assertEqual(marker.read_text(), 'test')

    def test_valid_messages(self) -> None:
        for message in ('Add verification', 'Wipe stale rows', 'Élargir les tests', 'A' * 100,
                        'Add hooks\n\nExplain why\n\nCo-Authored-By: Agent <agent@example.com>',
                        'Merge ' + 'a' * 110, 'Revert "' + 'A' * 110 + '"',
                        'Reapply "' + 'A' * 110 + '"', 'Revert "Add hooks"', 'Reapply "Add hooks"'):
            with self.subTest(message=message):
                self.assertEqual(validate_commit_message(message), [])

    def test_invalid_messages_report_all_reasons(self) -> None:
        for message, reason in (('', 'non-empty'), ('add hooks', 'uppercase'), ('1 Add', 'uppercase'), ('Ⓐdd', 'uppercase'),
                                ('fixup! Add hooks', 'Autosquash'), ('squash! Add hooks', 'Autosquash'),
                                ('amend! Add hooks', 'Autosquash'), ('wIp Add hooks', 'WIP'), ('WIP: thing', 'WIP'),
                                ('fix: thing.', 'Conventional Commit'), ('Fix(ui)!: Change', 'Conventional Commit'),
                                ('Add hooks.', 'trailing period'), ('A' * 101, '100 characters'),
                                ('Add hooks\nBody', 'second line')):
            with self.subTest(message=message):
                self.assertIn(reason, '\n'.join(validate_commit_message(message)))
        self.assertEqual(len(validate_commit_message('fix: thing.\nBody')), 4)

    def test_scissors(self) -> None:
        self.assertEqual(cut_at_scissors('Add hooks\n; ------------------------ >8 ------------------------\nbody', ';'),
                         'Add hooks\n')
        self.assertIn('; ------------------------', cut_at_scissors('Add\n; ------------------------ >8 ------------------------', '#'))
        self.assertEqual(cut_at_scissors('Add\n# ------------------------ >8 ------------------------ extra', '#'),
                         'Add\n# ------------------------ >8 ------------------------ extra')

    def test_auto_scissors_only_matches_single_character_markers(self) -> None:
        for prefix in ('#', ';', '@'):
            self.assertEqual(cut_at_scissors('Add\n' + prefix
                                             + ' ------------------------ >8 ------------------------\nbody', 'auto'),
                             'Add\n')
        for marker in ('// ------------------------ >8 ------------------------',
                       '# ------------------------ >8 ------------------------ extra'):
            self.assertEqual(cut_at_scissors('Add\n' + marker, 'auto'), 'Add\n' + marker)

    def test_push_parsing(self) -> None:
        updates = parse_push_updates(f'refs/heads/topic {TIP} refs/heads/topic {OLD}\n\n'
                                     + f'  (delete) {ZERO} refs/heads/other {OLD}\n')
        self.assertEqual(updates, [PushUpdate('refs/heads/topic', TIP, 'refs/heads/topic', OLD),
                                   PushUpdate('(delete)', ZERO, 'refs/heads/other', OLD)])
        self.assertEqual(parse_push_updates(' \n'), [])
        self.assertEqual(parse_push_updates(f'HEAD {"a" * 64} refs/heads/topic {"0" * 64}')[0].local_sha, 'a' * 64)
        for line in ('refs/heads/topic invalid', f'HEAD {TIP} refs/heads/topic {OLD} extra',
                     f'HEAD {"g" * 40} refs/heads/topic {OLD}', f'HEAD {TIP} refs/heads/topic {OLD[:-1]}'):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, 'Invalid pre-push line'):
                _ = parse_push_updates(line)

    def test_push_decisions(self) -> None:
        for target, sha, old, default, allow, decision in (
                ('main', TIP, OLD, 'main', False, 'refuse'),
                ('main', ZERO, OLD, 'main', False, 'refuse'),
                ('main', TIP, TIP, 'main', False, 'refuse'),
                ('trunk', TIP, OLD, 'trunk', False, 'refuse'),
                ('main', ZERO, OLD, 'main', True, 'skip'),
                ('main', TIP, OLD, 'main', True, 'verify'),
                ('topic', TIP, OLD, 'main', False, 'verify'),
                ('topic', ZERO, OLD, 'main', False, 'skip'),
                ('topic', TIP, TIP, 'main', False, 'skip')):
            with self.subTest(target=target, sha=sha, default=default, allow=allow):
                self.assertEqual(push_decision(PushUpdate('HEAD', sha, 'refs/heads/' + target, old), default, allow), decision)
        self.assertEqual(push_decision(PushUpdate('refs/tags/v1', TIP, 'refs/tags/v1', OLD), 'main', False), 'verify')

    def test_rewrite_paths_at_boundaries(self) -> None:
        self.assertEqual(rewrite_snapshot_paths('/cache/snap/a.py:2\n\'/cache/snap\'\n/cache/snap-other/a.py',
                                                Path('/cache/snap'), Path('/repo')),
                         '/repo/a.py:2\n\'/repo\'\n/cache/snap-other/a.py')
        self.assertEqual(rewrite_snapshot_paths('/cache/a+b/a.py', Path('/cache/a+b'), Path('/repo$')),
                         '/repo$/a.py')

    def test_reproduction_commands_use_gate_variables_and_repo_directories(self) -> None:
        checkout = Path('/cache/run/checkout')
        root = Path('/repo')
        self.assertEqual(reproduction_command(['/cache/run/runtime/bin/python', '-B', '-m', 'unittest',
                                              'discover', '-s', 'tests', '-p', 'test_*.py'], checkout, root, checkout),
                         '\"$rt/bin/python\" -B -m unittest discover -s tests -p \'test_*.py\'')
        self.assertEqual(reproduction_command(['/cache/run/checkers/bin/basedpyright', '--pythonpath',
                                              '/cache/run/checkers/bin/python'], checkout, root, checkout),
                         '\"$tc/bin/basedpyright\" --pythonpath \"$tc/bin/python\"')
        self.assertEqual(reproduction_command(['node', '--test'], checkout / 'watchdog', root, checkout),
                         '(cd watchdog && node --test)')
        self.assertEqual(reproduction_command(['python3', '/cache/run/checkout/a b.py'], checkout, root, checkout),
                         "python3 '/repo/a b.py'")

    def test_environment_separates_source_index_from_snapshot(self) -> None:
        environment = {'PATH': '/bin', 'CI': '1', 'GIT_INDEX_FILE': 'index.lock', 'GIT_DIR': 'git',
                       'GIT_WORK_TREE': 'tree', 'GIT_PREFIX': 'sub/', 'GIT_CONFIG_COUNT': '1',
                       'BWS_ACCESS_TOKEN': 'private', 'DATABASE_URL': 'private', 'PGHOST': 'private',
                       'BACKFILL_DATABASE_URL': 'private', 'POSTGRES_URL': 'private',
                       'WATCHDOG_URL': 'private', 'WATCHDOG_FAIL_URL': 'private', 'service_dsn': 'private',
                       'MY_DATABASE_NAME': 'private', 'MY_POSTGRES_HOST': 'private', 'MY_PGPASSFILE': 'private',
                       'BWS_PROJECT_ID': 'private', 'PGPORT': 'private',
                       'API_TOKEN': 'private', 'PASSWORD': 'private', 'MY_SECRET': 'private', 'CLERK_KEY': 'private'}
        self.assertEqual(sanitize_environment(environment), {'PATH': '/bin', 'CI': '1'})
        self.assertEqual(sanitize_environment(environment, keep_git=True),
                         {key: value for key, value in environment.items() if key in ('PATH', 'CI') or key.startswith('GIT_')})

    def test_snapshot_package_commands_keep_explicit_index_settings(self) -> None:
        indexes = {'UV_INDEX_URL': 'https://mirror.example/simple',
                   'UV_EXTRA_INDEX_URL': 'https://extra.example/simple https://other.example/simple',
                   'UV_DEFAULT_INDEX': 'https://default.example/simple',
                   'UV_INDEX': 'internal=https://internal.example/simple',
                   'PIP_INDEX_URL': 'https://pip.example/simple',
                   'PIP_EXTRA_INDEX_URL': 'https://pip-extra.example/simple https://other.example/simple'}
        environment = {**indexes, 'UV_SERVICE_URL': 'private', 'PIP_SECRET_URL': 'private',
                       'DATABASE_URL': 'private', 'UV_INDEX_TOKEN': 'private'}
        self.assertEqual(sanitize_environment(environment), indexes)
        with patch.dict(os.environ, environment):
            commands = Commands()
        for key, value in indexes.items():
            self.assertEqual(commands.environment.get(key), value, key)
        for key in ('UV_SERVICE_URL', 'PIP_SECRET_URL', 'DATABASE_URL', 'UV_INDEX_TOKEN'):
            self.assertNotIn(key, commands.environment)

    def test_source_git_keeps_complete_config_with_credentialed_url(self) -> None:
        url = 'https://user:password@git.example/repo'
        git_config = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'url.https://git.example/.insteadOf',
                      'GIT_CONFIG_VALUE_0': url}
        environment = {**git_config, 'FOO': url, 'UV_INDEX_URL': url}
        self.assertEqual(sanitize_environment(environment, keep_git=True), git_config)
        self.assertEqual(sanitize_environment(environment, keep_git=False), {})

    def test_snapshot_strips_any_variable_containing_a_url_with_userinfo(self) -> None:
        for key in ('UV_INDEX_URL', 'UV_EXTRA_INDEX_URL', 'UV_DEFAULT_INDEX', 'UV_INDEX',
                    'PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL', 'FOO'):
            for url in ('https://user@mirror.example/simple', 'https://:password@mirror.example/simple',
                        'https://user:password@mirror.example/simple', 'https://@mirror.example/simple',
                        'Git+SSH.v1-transport://user:password@mirror.example/simple'):
                for value in (url, 'internal=' + url, 'https://public.example/simple ' + url,
                              url + ' https://public.example/simple', 'https://public.example/simple,' + url):
                    with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}, clear=True):
                        self.assertNotIn(key, Commands().environment)

    def test_base_request_uses_verified_commit_or_explicit_parent(self) -> None:
        self.assertEqual(base_request(TIP, 'trunk', None),
                         (('merge-base', 'origin/trunk', TIP), 'merge-base origin/trunk ' + TIP))
        self.assertEqual(base_request(OLD, 'main', ''),
                         (('merge-base', 'origin/main', OLD), 'merge-base origin/main ' + OLD))
        self.assertEqual(base_request(TIP, 'main', 'origin/parent'),
                         (('rev-parse', '--verify', '--end-of-options', 'origin/parent^{commit}'),
                          'CVR_VERIFY_BASE=origin/parent'))

    def test_optional_machine_guard_preserves_exit_status(self) -> None:
        settings = load_settings((Path(__file__).resolve().parent.parent / '.claude/settings.json').read_text())
        command = settings['hooks']['PreToolUse'][0]['hooks'][0]['command']
        with tempfile.TemporaryDirectory(prefix='cvr-guard-home-') as temporary:
            guard = Path(temporary) / '.claude/hooks/git-guard.mjs'
            guard.parent.mkdir(parents=True)
            for status in (None, 0, 2, 7):
                with self.subTest(status=status):
                    if status is not None:
                        _ = guard.write_text(f'process.exit({status});\n')
                    result = subprocess.run(['sh', '-c', command], env={**sanitize_environment(os.environ), 'HOME': temporary},
                                            capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, status or 0, result.stderr)

    def test_expiry(self) -> None:
        self.assertTrue(is_expired_snapshot('snapshot-abcdefgh', 0, 3601))
        self.assertFalse(is_expired_snapshot('snapshot-abcdefgh', 0, 3600))
        self.assertFalse(is_expired_snapshot('snapshot-abcdefgh', 3601, 0))
        for name in ('unrelated', '../snapshot-abcdefgh', 'snapshot-short', 'snapshot-abcdefgh\n'):
            self.assertFalse(is_expired_snapshot(name, 0, 7200))

    def test_expired_snapshot_requires_a_gone_or_unknown_owner(self) -> None:
        for owner_alive, expected in ((True, False), (False, True), (None, True)):
            with self.subTest(owner_alive=owner_alive):
                self.assertEqual(is_expired_snapshot('snapshot-abcdefgh', 0, 3601, owner_alive), expected)
                self.assertFalse(is_expired_snapshot('snapshot-abcdefgh', 0, 3600, owner_alive))

    def test_cache_sweeps_only_old_snapshots_and_rejects_inside_repo(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-cache-test-') as temporary:
            root = Path(temporary) / 'repo'
            root.mkdir()
            with patch.dict(os.environ, {'XDG_CACHE_HOME': str(root)}), self.assertRaisesRegex(ValueError, 'outside'):
                _ = prepare_cache(root)
            cache_home = Path(temporary) / 'cache'
            with patch.dict(os.environ, {'XDG_CACHE_HOME': str(cache_home)}):
                cache = prepare_cache(root)
                old, fresh, unrelated = (cache / name for name in ('snapshot-abcdefgh', 'snapshot-ijklmnop', 'keep'))
                for path in (old, fresh, unrelated):
                    path.mkdir()
                os.utime(old, (0, 0))
                _ = prepare_cache(root)
                self.assertFalse(old.exists())
                self.assertTrue(fresh.exists())
                self.assertTrue(unrelated.exists())
                link = cache_home / 'symlink'
                link.symlink_to(root, target_is_directory=True)
                with patch.dict(os.environ, {'XDG_CACHE_HOME': str(link)}), self.assertRaisesRegex(ValueError, 'outside'):
                    _ = prepare_cache(root)

    def test_sweep_preserves_an_old_live_snapshot_and_reclaims_dead_or_missing_owners(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-owner-test-') as temporary:
            root = Path(temporary) / 'repo'
            root.mkdir()
            with patch.dict(os.environ, {'XDG_CACHE_HOME': temporary}):
                cache = prepare_cache(root)
                live, dead, missing, unreadable = (cache / name for name in
                    ('snapshot-aaaaaaaa', 'snapshot-bbbbbbbb', 'snapshot-cccccccc', 'snapshot-dddddddd'))
                for directory in (live, dead, missing, unreadable):
                    directory.mkdir()
                _ = (live / 'owner.pid').write_text(str(os.getpid()))
                owner = subprocess.Popen(['python3', '-c', 'pass'])
                _ = owner.wait(timeout=5)
                _ = (dead / 'owner.pid').write_text(str(owner.pid))
                _ = (unreadable / 'owner.pid').write_bytes(b'\xff')
                for directory in (live, dead, missing, unreadable):
                    os.utime(directory, (0, 0))
                _ = prepare_cache(root)
                self.assertTrue(live.is_dir())
                for directory in (dead, missing, unreadable):
                    self.assertFalse(directory.exists())

    def test_sweep_short_temporary_directories_requires_a_dead_owner(self) -> None:
        with (tempfile.TemporaryDirectory(prefix='cvr-owner-test-') as cache_home,
              tempfile.TemporaryDirectory() as shared,
              patch('devtools.verify.SHARED_TEMPORARY', Path(shared))):
            root = Path(cache_home) / 'repo'
            root.mkdir()
            owner = subprocess.Popen([sys.executable, '-c', 'pass'])
            _ = owner.wait(timeout=5)
            for state in ('dead', 'live', 'eperm', 'missing'):
                with (self.subTest(state=state),
                      tempfile.TemporaryDirectory(prefix='cvr-v-', dir=shared) as temporary,
                      patch.dict(os.environ, {'XDG_CACHE_HOME': cache_home})):
                    directory = Path(temporary)
                    if state != 'missing':
                        _ = (directory / 'owner.pid').write_text(str(owner.pid if state == 'dead' else os.getpid()))
                    os.utime(directory, (0, 0))
                    if state == 'eperm':
                        with patch('devtools.verify.os.kill', side_effect=PermissionError('not our process')):
                            _ = prepare_cache(root)
                    else:
                        _ = prepare_cache(root)
                    self.assertEqual(directory.exists(), state != 'dead')

    def test_sweep_ignores_permission_denied_only_in_shared_temporary_directory(self) -> None:
        with (tempfile.TemporaryDirectory(prefix='cvr-owner-test-') as cache_home,
              tempfile.TemporaryDirectory() as shared,
              patch('devtools.verify.SHARED_TEMPORARY', Path(shared)),
              tempfile.TemporaryDirectory(prefix='cvr-v-', dir=shared) as temporary,
              patch.dict(os.environ, {'XDG_CACHE_HOME': cache_home})):
            root = Path(cache_home) / 'repo'
            root.mkdir()
            cache = prepare_cache(root)
            owner = subprocess.Popen([sys.executable, '-c', 'pass'])
            _ = owner.wait(timeout=5)
            directory = Path(temporary)
            _ = (directory / 'owner.pid').write_text(str(owner.pid))
            os.utime(directory, (0, 0))
            with patch('devtools.verify.shutil.rmtree', side_effect=PermissionError('not removable')):
                self.assertEqual(prepare_cache(root), cache)
                self.assertTrue(directory.is_dir())
                snapshot = cache / 'snapshot-denied01'
                snapshot.mkdir()
                _ = (snapshot / 'owner.pid').write_text(str(owner.pid))
                os.utime(snapshot, (0, 0))
                with self.assertRaisesRegex(PermissionError, 'not removable'):
                    _ = prepare_cache(root)

    def test_reporting_clean_tree_and_advisory_failures(self) -> None:
        commands = Commands()
        with patch.object(commands, 'run', return_value=Result(0, ' M tracked.py\n')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(commands.report('clean', ['git', 'status', '--porcelain'], Path('/snap'), Path('/repo'), clean=True))
        self.assertIn('FAIL clean', output.getvalue())
        commands.reproduction = 'python3 devtools/verify.py --tree abc'
        with patch.object(commands, 'run', return_value=Result(1, '/snap/tests/a.py:2')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(commands.report('tests', ['/deleted/venv/python'], Path('/snap'), Path('/repo')))
        self.assertIn('/repo/tests/a.py:2', output.getvalue())
        self.assertIn('Reproduce in the repo: /deleted/venv/python', output.getvalue())
        self.assertIn('Or re-run this tree: python3 devtools/verify.py --tree abc', output.getvalue())
        with patch.object(commands, 'run', return_value=Result(1, 'Found 12 errors in 3 files\n')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertTrue(commands.report('mypy', ['mypy'], Path('/snap'), Path('/repo'), note=True))
        self.assertIn('NOTE mypy: 12 errors', output.getvalue())

    def test_command_timeout_kills_descendants_and_keeps_partial_output(self) -> None:
        descendant = 'import time; print("descendant ready", flush=True); time.sleep(3); print("survived")'
        script = ('import subprocess, sys, time; '
                  + f'subprocess.Popen([sys.executable, "-c", {descendant!r}]); '
                  + 'time.sleep(3)')
        commands = Commands()
        result = commands.run([sys.executable, '-c', script], Path.cwd(), timeout=1)
        self.assertNotEqual(result.code, 0)
        self.assertIn('descendant ready', result.output)
        self.assertNotIn('survived', result.output)
        self.assertEqual(commands.children, set())

    def test_command_timeout_bounds_drain_when_a_detached_descendant_holds_the_pipe(self) -> None:
        descendant = 'import time; print("detached ready", flush=True); time.sleep(10); print("survived")'
        script = ('import subprocess, sys, time; from pathlib import Path; '
                  + f'child = subprocess.Popen([sys.executable, "-c", {descendant!r}], start_new_session=True); '
                  + 'Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(20)')
        with tempfile.TemporaryDirectory(prefix='cvr-verify-detached-') as temporary:
            pid_file = Path(temporary) / 'pid'
            started = time.monotonic()
            try:
                result = Commands().run([sys.executable, '-c', script, str(pid_file)], Path.cwd(), timeout=1)
                self.assertLess(time.monotonic() - started, 8)
                self.assertNotEqual(result.code, 0)
                self.assertIn('Command timed out after 1 seconds', result.output)
                self.assertIn('detached ready', result.output)
                self.assertNotIn('survived', result.output)
            finally:
                if pid_file.exists():
                    try:
                        os.kill(int(pid_file.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass


class VerifyGitTests(unittest.TestCase):
    def test_git_plumbing_without_running_gates(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-verify-git-') as temporary:
            root = Path(temporary) / 'repo'
            root.mkdir()
            commands = Commands()
            # Use a fresh environment so these fixtures work inside a real hook.
            commands.source_environment = commands.environment
            git = commands.git
            _ = git(root, 'init', '-b', 'main')
            _ = git(root, 'config', 'user.name', 'Verifier test')
            _ = git(root, 'config', 'user.email', 'test@localhost')
            _ = git(root, 'config', 'core.hooksPath', '/dev/null')
            _ = (root / 'file').write_text('base\n')
            _ = (root / '.gitignore').write_text('ignored\n')
            _ = git(root, 'add', '.')
            _ = git(root, 'commit', '-m', 'Initial')
            base = git(root, 'rev-parse', 'HEAD')
            index = root / '.git/index'
            before = index.read_bytes()
            _ = (root / 'file').write_text('working\n')
            _ = (root / 'untracked').write_text('included\n')
            _ = (root / 'ignored').write_text('excluded\n')
            tree = working_tree(commands, root, Path(temporary))
            self.assertEqual(index.read_bytes(), before)
            self.assertEqual(git(root, 'show', tree + ':file'), 'working')
            self.assertEqual(git(root, 'show', tree + ':untracked'), 'included')
            self.assertNotIn('ignored', git(root, 'ls-tree', '--name-only', tree))
            self.assertEqual(default_branch(commands, root, 'origin'), 'main')
            _ = git(root, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
            self.assertEqual(default_branch(commands, root, 'origin'), 'trunk')
            # Two diverged commits: merge-tree must report conflicts without changing HEAD or the index.
            _ = git(root, 'add', 'file')
            _ = git(root, 'commit', '-m', 'Change left')
            left = git(root, 'rev-parse', 'HEAD')
            _ = git(root, 'checkout', '-b', 'right', base)
            _ = (root / 'file').write_text('right\n')
            _ = git(root, 'add', 'file')
            _ = git(root, 'commit', '-m', 'Change right')
            before = index.read_bytes()
            _ = git(root, 'update-ref', 'refs/remotes/origin/main', left)
            # HEAD diverged from left: its baseline must not be reused for left.
            self.assertEqual(select_base(commands, root, left, 'main', None).sha, left)
            self.assertEqual(select_base(commands, root, 'HEAD', 'main', None).sha, base)
            self.assertEqual(select_base(commands, root, left, 'main', 'right').sha,
                             git(root, 'rev-parse', 'right'))
            with self.assertRaisesRegex(ValueError, 'CONFLICT'):
                _ = merge_tree(commands, root, left)
            self.assertEqual(index.read_bytes(), before)
            self.assertEqual(merge_tree(commands, root, 'HEAD'), git(root, 'rev-parse', 'HEAD^{tree}'))

    def test_comments_and_scissors_use_git_configuration(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-verify-message-') as temporary:
            root = Path(temporary)
            commands = Commands()
            commands.source_environment = commands.environment
            _ = commands.git(root, 'init')
            message = root / 'message'
            for comment in ('#', ';'):
                with self.subTest(comment=comment):
                    _ = commands.git(root, 'config', 'core.commentChar', comment)
                    _ = message.write_text(f'{comment} editor help\n\nAdd hooks  \n\n{comment} status\n'
                                       + f'{comment} ------------------------ >8 ------------------------\ninvalid body')
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(commit_message(commands, root, str(message)), 0)
                    self.assertIn('PASS commit-msg', output.getvalue())
                    _ = message.write_text(comment + ' only a comment\n')
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(commit_message(commands, root, str(message)), 1)
                    self.assertIn('non-empty', output.getvalue())

    def test_comment_string_and_auto_scissors(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-verify-scissors-') as temporary:
            root = Path(temporary)
            commands = Commands()
            commands.source_environment = commands.environment
            _ = commands.git(root, 'init')
            message = root / 'message'
            for setting, marker in (('core.commentString', '//'), ('core.commentChar', 'auto')):
                _ = commands.git(root, 'config', setting, marker)
                for prefix in (('//',) if marker == '//' else ('#', ';', '@')):
                    with self.subTest(setting=setting, prefix=prefix):
                        _ = message.write_text('Add hooks\n' + prefix
                                               + ' ------------------------ >8 ------------------------\ninvalid body')
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.assertEqual(commit_message(commands, root, str(message)), 0)
                _ = commands.git(root, 'config', '--unset', setting)

    def test_install_requires_the_repository_top_level_even_on_vercel(self) -> None:
        commands = Commands()
        with patch.dict(os.environ, {'VERCEL': '1'}), patch.object(commands, 'run', return_value=Result(0, '/different')) as run, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(install_hooks(commands, Path.cwd()), 1)
            self.assertEqual(run.call_count, 1)
        self.assertIn('FAIL install-hooks', output.getvalue())
        self.assertIn(str(Path.cwd()), output.getvalue())
        with tempfile.TemporaryDirectory(prefix='cvr-verify-install-') as temporary:
            root = Path(temporary)
            _ = commands.git(root, 'init')
            with patch.dict(os.environ, {'VERCEL': '1'}), patch('os.getcwd', return_value=str(root)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install_hooks(commands, root), 0)
            self.assertEqual(commands.git(root, 'config', '--local', 'core.hooksPath'), '.githooks')


class VerifyModeTests(unittest.TestCase):
    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.temporary: tempfile.TemporaryDirectory[str]
        self.directory: Path
        self.root: Path
        self.remote: Path
        self.commands: Commands
        self.initial: str
        self.advanced: str

    @override
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix='cvr-verify-modes-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.remote, self.root = self.directory / 'remote', self.directory / 'source'
        self.remote.mkdir()
        self.commands = Commands()
        self.commands.source_environment = self.commands.environment
        _ = self.commands.git(self.remote, 'init', '-b', 'trunk')
        _ = self.commands.git(self.remote, 'config', 'user.name', 'Verifier test')
        _ = self.commands.git(self.remote, 'config', 'user.email', 'test@localhost')
        _ = (self.remote / 'file').write_text('base\n')
        _ = (self.remote / 'requirements-dev.txt').write_text('ruff==0.17.1\n')
        _ = self.commands.git(self.remote, 'add', '.')
        _ = self.commands.git(self.remote, '-c', 'core.hooksPath=/dev/null', 'commit', '-m', 'Initial')
        self.initial = self.commands.git(self.remote, 'rev-parse', 'HEAD')
        _ = self.commands.git(self.directory, 'clone', str(self.remote), str(self.root))
        _ = self.commands.git(self.root, 'config', 'user.name', 'Verifier test')
        _ = self.commands.git(self.root, 'config', 'user.email', 'test@localhost')
        _ = self.commands.git(self.root, 'checkout', '-b', 'topic')
        _ = (self.root / 'topic').write_text('topic\n')
        _ = self.commands.git(self.root, 'add', '.')
        _ = self.commands.git(self.root, '-c', 'core.hooksPath=/dev/null', 'commit', '-m', 'Topic')
        _ = (self.remote / 'file').write_text('advanced\n')
        _ = self.commands.git(self.remote, 'add', '.')
        _ = self.commands.git(self.remote, '-c', 'core.hooksPath=/dev/null', 'commit', '-m', 'Advance')
        self.advanced = self.commands.git(self.remote, 'rev-parse', 'HEAD')

    def invoke(self, arguments: list[str], *, override: str = '',
               dirty: bool = False, hang_fetch: bool = False,
               fetch_output: str = '') -> tuple[int, str, list[tuple[list[str], dict[str, str]]]]:
        calls: list[tuple[list[str], dict[str, str]]] = []
        original = Commands.run

        def run(commands: Commands, args: list[str], cwd: Path, *, env: dict[str, str] | None = None,
                input_text: str | None = None, timeout: float | None = None) -> Result:
            calls.append((args, dict(commands.environment if env is None else env)))
            if args[:2] == ['git', 'fetch'] and hang_fetch:
                self.assertEqual(timeout, 60)
                return original(commands, [sys.executable, '-c', 'import time; time.sleep(3)'],
                                cwd, env=env, timeout=0.05 if timeout is not None else None)
            if args[0] == 'git':
                result = original(commands, args, cwd, env=env, input_text=input_text, timeout=timeout)
                return Result(result.code, result.output + fetch_output) if args[:2] == ['git', 'fetch'] else result
            if dirty and '-m' in args and 'unittest' in args:
                _ = (cwd / 'untracked-output').write_text('generated\n')
            return Result(0, '')

        tip = self.commands.git(self.root, 'rev-parse', 'HEAD')
        updates = f'HEAD {tip} refs/heads/topic {ZERO}\nHEAD {ZERO} refs/heads/deleted {tip}\n'
        with (patch('devtools.verify.__file__', str(self.root / 'devtools/verify.py')),
              patch.object(Commands, 'run', new=run),
              patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.directory / 'cache'),
                                      'CVR_VERIFY_BASE': override, 'ALLOW_PUSH_TO_MAIN': '',
                                      'GIT_DIR': str(self.root / '.git'),
                                      'GIT_WORK_TREE': str(self.root)}),
              patch('sys.stdin', io.StringIO(updates)),
              contextlib.redirect_stdout(io.StringIO()) as output):
            code = main(arguments)
        return code, output.getvalue(), calls

    def test_full_modes_refresh_before_selecting_base_and_commit_hooks_stay_offline(self) -> None:
        for arguments in (['pre-commit'], ['pre-merge-commit'], [], ['--tree', 'HEAD'],
                          ['pre-push', 'origin', 'unused']):
            with self.subTest(arguments=arguments):
                _ = self.commands.git(self.root, 'update-ref', 'refs/remotes/origin/trunk', self.initial)
                code, output, calls = self.invoke(arguments)
                self.assertEqual(code, 0, output)
                offline = arguments in (['pre-commit'], ['pre-merge-commit'])
                self.assertEqual(self.commands.git(self.root, 'rev-parse', 'origin/trunk'),
                                 self.initial if offline else self.advanced)
                fetches = [(args, env) for args, env in calls if args[:2] == ['git', 'fetch']]
                self.assertEqual(len(fetches), 0 if offline else 1)
                if fetches:
                    self.assertEqual(fetches[0][0], ['git', 'fetch', 'origin', 'trunk'])
                    self.assertNotIn('GIT_DIR', fetches[0][1])
                    self.assertNotIn('GIT_WORK_TREE', fetches[0][1])

    def test_timed_out_fetch_keeps_verification_running_with_local_base(self) -> None:
        code, output, _ = self.invoke([], hang_fetch=True)
        self.assertEqual(code, 0, output)
        self.assertIn('NOTE fetch failed; using local origin/trunk', output)
        self.assertIn('NOTE base ' + self.initial[:12], output)

    def test_fetch_preserves_transport_settings_but_snapshot_commands_stay_sanitized(self) -> None:
        transport = {'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes', 'GIT_ASKPASS': '/test/askpass',
                     'SSH_AUTH_SOCK': '/test/agent.sock', 'GIT_CONFIG_COUNT': '1',
                     'GIT_CONFIG_KEY_0': 'credential.helper', 'GIT_CONFIG_VALUE_0': 'cache',
                     'GITLAB_TOKEN': 'gitlab-private', 'GH_TOKEN': 'github-private',
                     'CI_JOB_TOKEN': 'job-private', 'DATABASE_URL': 'private', 'API_TOKEN': 'private',
                     'UV_DEFAULT_INDEX': 'https://u:p@h/simple',
                     'UV_INDEX': 'internal=https://u:p@h/simple',
                     'PIP_EXTRA_INDEX_URL': 'https://public.example/simple https://u:p@h/simple',
                     'FOO': 'public=https://public.example/simple,internal=https://u:p@h/simple'}
        repository = {'GIT_INDEX_FILE': str(self.root / '.git/index'), 'GIT_PREFIX': 'sub/',
                      'GIT_COMMON_DIR': str(self.root / '.git'),
                      'GIT_OBJECT_DIRECTORY': str(self.root / '.git/objects'),
                      'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(self.root / '.git/objects')}
        with patch.dict(os.environ, {**transport, **repository}):
            code, output, calls = self.invoke([], fetch_output='https://user:credential-sentinel@example/repo')
        self.assertEqual(code, 0, output)
        self.assertNotIn('credential-sentinel', output)
        fetches = [env for args, env in calls if args[:2] == ['git', 'fetch']]
        self.assertEqual(len(fetches), 1)
        for key, value in transport.items():
            self.assertEqual(fetches[0].get(key), value, key)
        for key in (*repository, 'GIT_DIR', 'GIT_WORK_TREE'):
            self.assertNotIn(key, fetches[0])
        snapshots = [env for args, env in calls if args[:2] == ['uv', 'venv']]
        self.assertTrue(snapshots)
        for env in snapshots:
            self.assertFalse(any(key.startswith('GIT_') for key in env))
            for key in ('DATABASE_URL', 'API_TOKEN', 'GITLAB_TOKEN', 'GH_TOKEN', 'CI_JOB_TOKEN',
                        'UV_DEFAULT_INDEX', 'UV_INDEX', 'PIP_EXTRA_INDEX_URL', 'FOO'):
                self.assertNotIn(key, env)

    def test_pre_push_decides_each_update_once(self) -> None:
        with patch('devtools.verify.push_decision', wraps=push_decision) as decide:
            code, output, _ = self.invoke(['pre-push', 'origin', 'unused'])
        self.assertEqual(code, 0, output)
        self.assertEqual(decide.call_count, 2)

    def test_full_unit_run_requires_postgres_even_when_parent_disables_it(self) -> None:
        with patch.dict(os.environ, {'CVR_REQUIRE_POSTGRES': '0', 'DATABASE_URL': 'remote-secret'}):
            code, output, calls = self.invoke([])
        self.assertEqual(code, 0, output)
        unit_environments = [env for args, env in calls if 'unittest' in args]
        self.assertEqual(len(unit_environments), 1)
        self.assertEqual(unit_environments[0]['CVR_REQUIRE_POSTGRES'], '1')
        self.assertNotIn('DATABASE_URL', unit_environments[0])
        self.assertTrue(all('CVR_REQUIRE_POSTGRES' not in env or env['CVR_REQUIRE_POSTGRES'] == '0'
                            for args, env in calls if 'unittest' not in args))

    def test_snapshot_commands_use_short_temporary_directory_outside_checkout(self) -> None:
        with patch.dict(os.environ, {'TMPDIR': '/parent-tmp', 'TMP': '/parent-tmp', 'TEMP': '/parent-tmp'}):
            code, output, calls = self.invoke([])
        self.assertEqual(code, 0, output)
        runtime = next(Path(args[2]) for args, _ in calls if args[:2] == ['uv', 'venv'])
        snapshot = runtime.parent
        checks = [env for args, env in calls if args[0] != 'git']
        self.assertTrue(checks)
        temporary = Path(checks[0]['TMPDIR'])
        self.assertEqual(temporary.parent, Path('/tmp'))
        self.assertTrue(temporary.name.startswith('cvr-v-'))
        for environment in checks:
            for key in ('TMPDIR', 'TMP', 'TEMP'):
                self.assertEqual(environment.get(key), str(temporary))
                self.assertFalse(Path(environment[key]).is_relative_to(snapshot))
        self.assertFalse(snapshot.exists(), 'snapshot temporary files must be removed too')
        self.assertFalse(temporary.exists())

    def test_failed_fetch_keeps_verification_running_with_local_base(self) -> None:
        _ = self.remote.rename(self.directory / 'unavailable')
        code, output, _ = self.invoke([], fetch_output='https://user:credential-sentinel@example/repo')
        self.assertEqual(code, 0, output)
        self.assertNotIn('credential-sentinel', output)
        self.assertIn('NOTE fetch failed; using local origin/trunk', output)
        self.assertIn('NOTE base ' + self.initial[:12], output)

    def test_merged_tree_uses_target_commit_unless_overridden(self) -> None:
        for base_override, expected in (('', self.advanced), ('HEAD', self.commands.git(self.root, 'rev-parse', 'HEAD'))):
            with self.subTest(override=base_override):
                code, output, calls = self.invoke(['--merged-with', 'origin/trunk'], override=base_override)
                self.assertEqual(code, 0, output)
                self.assertIn('NOTE base ' + expected[:12], output)
                comparisons = [args[args.index('--base') + 1] for args, _ in calls
                               if '--base' in args]
                self.assertEqual(comparisons, [expected, expected])

    def test_clean_checks_find_untracked_files_when_user_hides_them(self) -> None:
        _ = self.commands.git(self.root, 'config', 'status.showUntrackedFiles', 'no')
        # A global setting is inherited by the temporary snapshot too.
        config = self.directory / '.gitconfig'
        _ = config.write_text('[status]\nshowUntrackedFiles = no\n')
        with patch.dict(os.environ, {'HOME': str(self.directory)}):
            code, output, _ = self.invoke([], dirty=True)
        self.assertEqual(code, 1, output)
        self.assertIn('FAIL clean after unit tests', output)
        self.assertIn('untracked-output', output)
