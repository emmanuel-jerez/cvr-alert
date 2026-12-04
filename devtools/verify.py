"""Verify immutable Git trees; run with system Python 3.12, without dependencies."""
import concurrent.futures
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence
    from types import FrameType


USAGE = ('Usage: python3 devtools/verify.py [pre-commit | pre-merge-commit | '
         'commit-msg <file> | pre-push <remote> <url> | install-hooks | '
         '--tree <ref> | --merged-with <ref>]')
SHA = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
SHARED_TEMPORARY = Path('/tmp')
PACKAGE_INDEX_VARIABLES = frozenset({'UV_INDEX_URL', 'UV_EXTRA_INDEX_URL',
                                     'PIP_INDEX_URL', 'PIP_EXTRA_INDEX_URL'})
GIT_REPOSITORY_VARIABLES = frozenset({'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_PREFIX',
                                     'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                                     'GIT_QUARANTINE_PATH', 'GIT_SHALLOW_FILE', 'GIT_GRAFT_FILE',
                                     'GIT_IMPLICIT_WORK_TREE', 'GIT_INTERNAL_SUPER_PREFIX'})


@dataclass(frozen=True)
class Options:
    mode: str
    arguments: tuple[str, ...] = ()


def parse_arguments(args: "Sequence[str]") -> Options:
    if not args:
        return Options('working-tree')
    mode, *rest = args
    counts = {'pre-commit': 0, 'pre-merge-commit': 0, 'commit-msg': 1,
              'pre-push': 2, 'install-hooks': 0, '--tree': 1, '--merged-with': 1}
    if mode not in counts or len(rest) != counts[mode] or any(not x or x.startswith('-') for x in rest):
        raise ValueError(USAGE)
    return Options(mode, tuple(rest))


def cut_at_scissors(message: str, comment: str) -> str:
    lines = message.split('\n')
    scissors = ' ------------------------ >8 ------------------------'
    for index, line in enumerate(lines):
        if (line[1:] == scissors if comment == 'auto' else line == comment + scissors):
            return '\n'.join(lines[:index]) + '\n'
    return message


def validate_commit_message(message: str) -> list[str]:
    lines = message.split('\n')
    subject = lines[0]
    errors: list[str] = []
    if not subject:
        errors.append('Use a non-empty subject')
    elif not (subject[0].isalpha() and subject[0].isupper()):
        errors.append('Start the subject with an uppercase letter')
    if not subject.startswith(('Merge ', 'Revert "', 'Reapply "')) and len(subject) > 100:
        errors.append('Use at most 100 characters in the subject')
    if subject.endswith('.'):
        errors.append('Remove the trailing period')
    if re.match(r'^[a-z]+(\([^)]*\))?!?:', subject, re.IGNORECASE):
        errors.append('Conventional Commit prefixes are not allowed')
    if re.match(r'^WIP\b', subject, re.IGNORECASE):
        errors.append('WIP subjects are not allowed')
    if re.match(r'^(fixup!|squash!|amend!)', subject, re.IGNORECASE):
        errors.append('Autosquash subjects are not allowed; use git commit --amend or a normal commit')
    if len(lines) > 1 and lines[1]:
        errors.append('The second line must be blank')
    return errors


@dataclass(frozen=True)
class PushUpdate:
    local_ref: str
    local_sha: str
    remote_ref: str
    remote_sha: str


def parse_push_updates(value: str) -> list[PushUpdate]:
    updates: list[PushUpdate] = []
    for line in value.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 4 or not SHA.fullmatch(fields[1]) or not SHA.fullmatch(fields[3]):
            raise ValueError(f'Invalid pre-push line: {line!r}')
        updates.append(PushUpdate(*fields))
    return updates


def push_decision(update: PushUpdate, default: str, allow: bool) -> Literal['refuse', 'skip', 'verify']:
    if update.remote_ref == 'refs/heads/' + default and not allow:
        return 'refuse'
    if set(update.local_sha) == {'0'} or update.local_sha == update.remote_sha:
        return 'skip'
    # Tags can point at commits too; verify their trees just like branch tips.
    return 'verify'


def rewrite_snapshot_paths(output: str, snapshot: Path, root: Path) -> str:
    return re.sub(re.escape(str(snapshot)) + r'''(?=$|[/\\\s:'"()\],])''', lambda _: str(root), output)


def reproduction_command(args: "Sequence[str]", cwd: Path, root: Path, checkout: Path | None = None) -> str:
    snapshot = checkout or cwd
    directory = snapshot.parent
    words: list[str] = []
    for value in args:
        for folder, variable in (('runtime', 'rt'), ('checkers', 'tc')):
            venv = str(directory / folder)
            if value == venv or value.startswith(venv + '/'):
                words.append('"$' + variable + value[len(venv):] + '"')
                break
        else:
            if value == str(directory / 'mypy-cache'):
                words.append('"${TMPDIR:-/tmp}/cvr-verify-mypy-$$"')
            else:
                words.append(shlex.quote(rewrite_snapshot_paths(value, snapshot, root)))
    command = ' '.join(words)
    relative = cwd.relative_to(snapshot)
    return command if relative == Path('.') else '(cd ' + shlex.quote(str(relative)) + ' && ' + command + ')'


def sanitize_environment(environment: "Mapping[str, str]", *, keep_git: bool = False) -> dict[str, str]:
    # Source Git needs complete env-backed config; dropping a value breaks GIT_CONFIG_COUNT.
    return {key: value for key, value in environment.items()
            if (keep_git or not key.upper().startswith('GIT_'))
            and (key in PACKAGE_INDEX_VARIABLES
                 or not re.search(r'^(BWS_|PG)|DATABASE|POSTGRES|PGPASS|TOKEN|SECRET|PASSWORD|(_URL|_DSN|KEY)$',
                                  key, re.IGNORECASE))
            and ((keep_git and key.upper().startswith('GIT_'))
                 or not re.search(r'[A-Za-z][A-Za-z0-9+.-]*://[^/\s@]*@', value))}


def is_expired_snapshot(name: str, modified: float, now: float, owner_alive: bool | None = None) -> bool:
    return (bool(re.fullmatch(r'(?:snapshot-|cvr-v-)[a-zA-Z0-9_]{8}', name))
            and now - modified > 3600 and owner_alive is not True)


def snapshot_owner_alive(directory: Path) -> bool | None:
    try:
        pid = int((directory / 'owner.pid').read_text())
        if pid <= 0 or pid > 2**31 - 1:
            return None
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # EPERM (or any uncertain result) is no proof the owner is gone.
        return True
    return True


@contextmanager
def snapshot_directory(cache: Path) -> "Generator[Path, None, None]":
    with (tempfile.TemporaryDirectory(prefix='snapshot-', dir=cache) as snapshot,
          tempfile.TemporaryDirectory(prefix='cvr-v-', dir=SHARED_TEMPORARY) as temporary):
        directory = Path(snapshot)
        for owned in (directory, Path(temporary)):
            _ = (owned / 'owner.pid').write_text(str(os.getpid()))
        (directory / 'tmp').symlink_to(temporary, target_is_directory=True)
        yield directory


def prepare_cache(root: Path) -> Path:
    cache = (Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'cvr-alert/verify').resolve()
    if cache.is_relative_to(root.resolve()):
        raise ValueError('Verification cache must be outside the repository')
    cache.mkdir(parents=True, exist_ok=True)
    for parent, pattern in ((cache, 'snapshot-*'), (SHARED_TEMPORARY, 'cvr-v-*')):
        for entry in parent.glob(pattern):
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                alive = snapshot_owner_alive(entry)
                if ((parent == cache or alive is False)
                        and is_expired_snapshot(entry.name, entry.stat().st_mtime, time.time(), alive)):
                    shutil.rmtree(entry)
            except FileNotFoundError:
                pass  # Another verifier can sweep the same stale directory.
            except PermissionError:
                if parent == cache:
                    raise
    return cache


@dataclass(frozen=True)
class Result:
    code: int
    output: str


class Commands:
    """Own child process groups so interruption stops descendants before cleanup."""

    def __init__(self) -> None:
        self.environment: dict[str, str] = {**sanitize_environment(os.environ), 'NO_COLOR': '1',
                                           'FORCE_COLOR': '0', 'TERM': 'dumb', 'PYTHONDONTWRITEBYTECODE': '1'}
        self.source_environment: dict[str, str] = {**sanitize_environment(os.environ, keep_git=True),
                                                  'NO_COLOR': '1', 'TERM': 'dumb'}
        # Fetch is the user's own Git operation, including env-backed credentials.
        self.fetch_environment: dict[str, str] = {key: value for key, value in os.environ.items()
                                                  if key not in GIT_REPOSITORY_VARIABLES}
        self.lock: threading.RLock = threading.RLock()
        self.print_lock: threading.Lock = threading.Lock()
        self.children: set[subprocess.Popen[str]] = set()
        self.interrupted: int = 0
        self.reproduction: str | None = None
        self.snapshot: tuple[Path, Path] | None = None

    def interrupt(self, number: int, _frame: "FrameType | None") -> None:
        self.interrupted = number
        with self.lock:
            for child in self.children:
                self.kill(child)

    @staticmethod
    def kill(child: subprocess.Popen[str]) -> None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def run(self, args: list[str], cwd: Path, *, env: dict[str, str] | None = None,
            input_text: str | None = None, timeout: float | None = None) -> Result:
        with self.lock:
            if self.interrupted:
                raise InterruptedError('Verification interrupted')
            try:
                child = subprocess.Popen(args, cwd=cwd, env=self.environment if env is None else env,
                                         stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         start_new_session=True)
            except OSError as error:
                return Result(1, str(error))
            self.children.add(child)
            # A signal can arrive between Popen and registration on the main thread.
            if self.interrupted:
                self.kill(child)
        try:
            try:
                output, _ = child.communicate(input_text, timeout=timeout)
            except subprocess.TimeoutExpired:
                self.kill(child)
                try:
                    output, _ = child.communicate(timeout=3)
                except subprocess.TimeoutExpired as error:
                    # A descendant can leave the group and keep the pipe open.
                    output = (error.stdout or b'').decode(errors='replace')
                    for stream in (child.stdin, child.stdout):
                        if stream is not None:
                            stream.close()
                    _ = child.poll()
                if self.interrupted:
                    raise InterruptedError('Verification interrupted')
                return Result(1, output + f'\nCommand timed out after {timeout} seconds\n')
            if self.interrupted:
                raise InterruptedError('Verification interrupted')
            return Result(child.returncode, output)
        finally:
            with self.lock:
                self.children.discard(child)

    def git(self, root: Path, *args: str, env: dict[str, str] | None = None) -> str:
        result = self.run(['git', *args], root, env=self.source_environment if env is None else env)
        if result.code:
            raise ValueError(result.output.strip() or shlex.join(['git', *args]) + ' failed')
        return result.output.strip()

    def report(self, name: str, args: list[str], cwd: Path, root: Path, *,
               note: bool = False, clean: bool = False, hint: str = '',
               env: dict[str, str] | None = None) -> bool:
        started = time.monotonic()
        result = self.run(args, cwd, env=env)
        passed = result.code == 0 and (not clean or not result.output.strip())
        label = 'PASS' if passed else 'FAIL'
        with self.print_lock:
            if name == 'mypy':
                count = len(re.findall(r': error:', result.output))
                summary = re.search(r'Found (\d+) errors?', result.output)
                if summary:
                    count = int(summary[1])
                print(f'NOTE mypy: {count} errors ({time.monotonic() - started:.2f}s)', flush=True)
                if result.code and not count:
                    print('NOTE mypy did not complete successfully', flush=True)
            else:
                print(f'{"NOTE " if note else ""}{label} {name} ({time.monotonic() - started:.2f}s)', flush=True)
            if not passed:
                checkout, repository = self.snapshot or (cwd, root)
                print(rewrite_snapshot_paths(result.output.rstrip(), checkout, repository), flush=True)
                reproduce = reproduction_command(args, cwd, repository, checkout)
                print('Reproduce in the repo: ' + reproduce, flush=True)
                if self.reproduction:
                    print('Or re-run this tree: ' + self.reproduction, flush=True)
                if hint:
                    print(hint, flush=True)
        return passed or note


def working_tree(commands: Commands, root: Path, directory: Path) -> str:
    index = Path(commands.git(root, 'rev-parse', '--git-path', 'index'))
    if not index.is_absolute():
        index = root / index
    temporary = directory / 'index'
    environment = {**commands.source_environment, 'GIT_INDEX_FILE': str(temporary)}
    if index.exists():
        _ = shutil.copyfile(index, temporary)
    else:
        _ = commands.git(root, 'read-tree', '--empty', env=environment)
    _ = commands.git(root, 'add', '-A', env=environment)
    return commands.git(root, 'write-tree', env=environment)


def default_branch(commands: Commands, root: Path, remote: str) -> str:
    prefix = f'refs/remotes/{remote}/'
    result = commands.run(['git', 'symbolic-ref', prefix + 'HEAD'], root, env=commands.source_environment)
    value = result.output.strip()
    return value[len(prefix):] if result.code == 0 and value.startswith(prefix) else 'main'


@dataclass(frozen=True)
class Base:
    sha: str
    source: str


def base_request(commit: str, default: str, override: str | None,
                 merged_with: str | None = None) -> tuple[tuple[str, ...], str]:
    if override:
        return (('rev-parse', '--verify', '--end-of-options', override + '^{commit}'),
                'CVR_VERIFY_BASE=' + override)
    if merged_with:
        return (('rev-parse', '--verify', '--end-of-options', merged_with + '^{commit}'),
                '--merged-with ' + merged_with)
    return (('merge-base', 'origin/' + default, commit), 'merge-base origin/' + default + ' ' + commit)


def select_base(commands: Commands, root: Path, commit: str, default: str, override: str | None,
                merged_with: str | None = None) -> Base:
    arguments, source = base_request(commit, default, override, merged_with)
    return Base(commands.git(root, *arguments), source)


def merge_tree(commands: Commands, root: Path, ref: str) -> str:
    result = commands.run(['git', 'merge-tree', '--write-tree', ref, 'HEAD'], root,
                          env=commands.source_environment)
    if result.code:
        raise ValueError(f'Merge conflicts with {ref}:\n{result.output.rstrip()}')
    tree = result.output.splitlines()[0]
    if not SHA.fullmatch(tree):
        raise ValueError('git merge-tree returned no tree')
    return tree


def install_hooks(commands: Commands, root: Path) -> int:
    result = commands.run(['git', 'rev-parse', '--show-toplevel'], Path.cwd())
    if Path.cwd().resolve() != root or result.code or Path(result.output.strip()).resolve() != root:
        print(f'FAIL install-hooks: run from this repository top level: {root}')
        return 1
    result = commands.run(['git', 'config', '--local', 'core.hooksPath', '.githooks'], root)
    print('PASS install-hooks' if result.code == 0 else 'FAIL install-hooks\n' + result.output)
    return int(result.code != 0)


def commit_message(commands: Commands, root: Path, file: str) -> int:
    contents = Path(file).read_text()
    configured = commands.run(['git', 'config', '--get', 'core.commentString'], root,
                              env=commands.source_environment)
    if configured.code:
        configured = commands.run(['git', 'config', '--get', 'core.commentChar'], root,
                                  env=commands.source_environment)
    comment = configured.output.strip() if configured.code == 0 else '#'
    result = commands.run(['git', 'stripspace', '--strip-comments'], root,
                          env=commands.source_environment, input_text=cut_at_scissors(contents, comment))
    errors = validate_commit_message(result.output) if not result.code else [result.output]
    print(('FAIL' if errors else 'PASS') + ' commit-msg')
    for error in errors:
        print(error)
    return int(bool(errors))


def ruff_command(checkout: Path) -> list[str]:
    pins = [match[1] for line in (checkout / 'requirements-dev.txt').read_bytes().decode().split('\n')
            if (match := re.fullmatch(r'ruff==([0-9]+\.[0-9]+\.[0-9]+)', line))]
    if len(pins) != 1:
        raise ValueError('requirements-dev.txt must contain exactly one literal ruff==X.Y.Z line '
                         + '(no whitespace or trailing comments; LF line endings only)')
    return ['uvx', 'ruff@' + pins[0], 'check', '--ignore-noqa', '--no-cache']


def check_snapshot(commands: Commands, root: Path, checkout: Path, directory: Path,
                   base: str, full: bool) -> bool:
    ruff = ruff_command(checkout)
    temporary = (directory / 'tmp').readlink()
    environment = {**commands.environment, **dict.fromkeys(('TMPDIR', 'TMP', 'TEMP'), str(temporary))}
    rt, tc = directory / 'runtime', directory / 'checkers'
    installations = [(rt, 'requirements.txt'), (tc, 'requirements-dev.txt')] if full else []
    for venv, requirements in installations:
        if not commands.report('venv ' + venv.name, ['uv', 'venv', str(venv), '--python', '3.12'], checkout, root,
                               env=environment):
            return False
        if not commands.report('install ' + venv.name,
                               ['uv', 'pip', 'install', '--upgrade', '--python', str(venv / 'bin/python'),
                                '-r', requirements], checkout, root, env=environment):
            return False
    python = str(rt / 'bin/python')

    def check(name: str, args: list[str], *, note: bool = False, clean: bool = False,
              env: dict[str, str] | None = None) -> bool:
        return commands.report(name, args, checkout, root, note=note, clean=clean,
                               env=environment if env is None else env)

    def clean(name: str) -> bool:
        return check(name, ['git', 'status', '--porcelain', '--untracked-files=all'], clean=True)

    def service() -> bool:
        results = [check('unit tests', [python, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
                         env={**environment, 'CVR_REQUIRE_POSTGRES': '1'}),
                   clean('clean after unit tests')]
        results.extend([check('dry-run', [python, '-m', 'monitor', 'dry-run', '--all']), clean('clean after dry-run'),
                        check('replay', [python, 'replay/replay.py']),
                        check('replay parity', ['git', 'diff', '--exit-code', '--', 'replay', 'evidence']),
                        clean('clean after replay')])
        return all(results)

    def checkers() -> bool:
        results = [check('ruff', ruff)]
        if full:
            results.append(check('basedpyright', [str(tc / 'bin/basedpyright'), '--pythonpath', str(tc / 'bin/python')]))
        results.append(check('ignore_check', ['python3', 'devtools/ignore_check.py', '--base', base]))
        if full:
            _ = check('typing_noop', ['python3', 'devtools/typing_noop.py', '--base', base], note=True)
            _ = check('mypy', [str(tc / 'bin/mypy'), '--python-executable', str(tc / 'bin/python'),
                               '--cache-dir', str(directory / 'mypy-cache')], note=True)
        return all(results)

    def watchdog() -> bool:
        cwd = checkout / 'watchdog'
        installed = commands.report('watchdog install', ['pnpm', 'install', '--frozen-lockfile', '--offline'], cwd,
                                    root / 'watchdog', env=environment,
                                    hint='Run (cd watchdog && pnpm install --frozen-lockfile) in the repo first.')
        if not installed:
            return False
        return commands.report('watchdog tests', ['node', '--test'], cwd, root / 'watchdog', env=environment)

    # Only the service group writes tracked outputs (replay). Checkers write no
    # checkout caches; pnpm writes ignored node_modules. Clean checks stay meaningful.
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        groups = (service, checkers, watchdog) if full else (checkers, watchdog)
        futures = [pool.submit(group) for group in groups]
        results = [future.result() for future in futures]
    results.append(clean('final clean'))
    return all(results)


def verify_tree(commands: Commands, root: Path, cache: Path, tree: str, mode: str,
                full: bool, base: str, prior_passed: bool = True, *, parent: str = 'HEAD') -> bool:
    started = time.monotonic()
    passed = False
    commands.reproduction = shlex.join(['python3', 'devtools/verify.py', '--tree', tree])
    try:
        with snapshot_directory(cache) as directory:
            checkout = directory / 'checkout'
            commands.snapshot = (checkout, root)
            # A shared clone has a real index and history, without registering a
            # worktree in the source. Its synthetic commit lives only in the clone;
            # checkout (unlike archive) preserves export-ignored tracked files too.
            environment = commands.environment
            _ = commands.git(root, '-c', 'core.hooksPath=/dev/null', 'clone', '--shared', '--no-checkout',
                             '--', str(root), str(checkout), env=environment)
            head = commands.git(root, 'rev-parse', '--verify', parent + '^{commit}')
            commit = commands.run(['git', '-c', 'user.name=CVR verifier', '-c', 'user.email=verify@localhost',
                                   '-c', 'commit.gpgsign=false', 'commit-tree', tree, '-p', head], checkout,
                                  input_text='Verification snapshot\n')
            if commit.code:
                raise ValueError(commit.output)
            _ = commands.git(checkout, '-c', 'core.hooksPath=/dev/null', 'checkout', '--detach', commit.output.strip(),
                             env=environment)
            passed = check_snapshot(commands, root, checkout, directory, base, full) and prior_passed
    except (OSError, ValueError) as error:
        print(f'FAIL snapshot: {error}', flush=True)
    finally:
        commands.reproduction = None
        commands.snapshot = None
        print(f'{"PASS" if passed else "FAIL"} Verified {mode} {tree[:12]} '
              + f'({time.monotonic() - started:.2f}s total)', flush=True)
    return passed


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    commands = Commands()
    previous: "dict[int, int | Callable[[int, FrameType | None], object] | None]" = {}
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        previous[number] = signal.signal(number, commands.interrupt)
    try:
        options = parse_arguments(sys.argv[1:] if argv is None else argv)
        mode = options.mode
        if mode == 'install-hooks':
            return install_hooks(commands, root)
        if mode == 'commit-msg':
            return commit_message(commands, root, options.arguments[0])
        # Pre-push refuses protected updates before doing any expensive work.
        trees: list[tuple[str, str]] = []
        if mode == 'pre-push':
            remote = options.arguments[0]
            updates = parse_push_updates(sys.stdin.read())
            push_default = default_branch(commands, root, remote)
            decisions = [(update, push_decision(update, push_default, os.environ.get('ALLOW_PUSH_TO_MAIN') == '1'))
                         for update in updates]
            for update, decision in decisions:
                if decision == 'refuse':
                    raise ValueError(f'Direct update or deletion of {update.remote_ref} refused: '
                                     + 'changes go through merge requests. '
                                     + 'Only an explicit ALLOW_PUSH_TO_MAIN=1 permits a direct push.')
            for update, decision in decisions:
                if decision == 'verify':
                    commit = commands.git(root, 'rev-parse', '--verify', update.local_sha + '^{commit}')
                    tree = commands.git(root, 'rev-parse', '--verify', commit + '^{tree}')
                    trees.append((tree, commit))
            if not trees:
                print('PASS Verified pre-push (no changed trees)')
                return 0
        base_default = default_branch(commands, root, 'origin')
        full = mode not in ('pre-commit', 'pre-merge-commit')
        if full:
            fetched = commands.run(['git', 'fetch', 'origin', base_default], root,
                                   env=commands.fetch_environment, timeout=60)
            if fetched.code:
                print(f'NOTE fetch failed; using local origin/{base_default}', flush=True)
        head = commands.git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
        cache = prepare_cache(root)
        prior_passed = True
        if mode in ('pre-commit', 'pre-merge-commit'):
            prior_passed = commands.report('diff-check', ['git', 'diff', '--cached', '--check'], root, root,
                                           env=commands.source_environment)
            trees = [(commands.git(root, 'write-tree'), head)]
        elif mode == '--tree':
            ref = options.arguments[0]
            tree = commands.git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{tree}')
            commit = commands.run(['git', 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}'], root,
                                  env=commands.source_environment)
            # Raw tree IDs (including reproduction hints) have no ancestry;
            # use HEAD unless CVR_VERIFY_BASE supplies an explicit comparison.
            trees = [(tree, commit.output.strip() if commit.code == 0 else head)]
        elif mode == '--merged-with':
            trees = [(merge_tree(commands, root, options.arguments[0]), head)]
        elif mode == 'working-tree':
            with snapshot_directory(cache) as directory:
                trees = [(working_tree(commands, root, directory), head)]
        jobs: dict[tuple[str, str], tuple[str, Base]] = {}
        for tree, commit in trees:
            base = select_base(commands, root, commit, base_default, os.environ.get('CVR_VERIFY_BASE'),
                               options.arguments[0] if mode == '--merged-with' else None)
            # The same tree against a different base has a different ignore cap.
            _ = jobs.setdefault((tree, base.sha), (commit, base))
        notes = dict.fromkeys(f'{base.sha[:12]} ({base.source})' for _, base in jobs.values())
        print('NOTE base ' + ', '.join(notes), flush=True)
        results = [verify_tree(commands, root, cache, tree, mode, full,
                               base.sha, prior_passed, parent=commit)
                   for (tree, _), (commit, base) in jobs.items()]
        return 128 + commands.interrupted if commands.interrupted else int(not all(results))
    except (OSError, ValueError, InterruptedError) as error:
        print(f'FAIL verify: {error}', file=sys.stderr, flush=True)
        return 128 + commands.interrupted if commands.interrupted else 1
    finally:
        for number, handler in previous.items():
            _ = signal.signal(number, handler)


if __name__ == '__main__':
    raise SystemExit(main())
