"""Availability policy, discovery order and real failure-path cluster cleanup."""
import contextlib
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import override
import unittest
from unittest.mock import patch

from monitor.store import PostgresStore
from devtools.postgres_support import PostgresCase, PostgresCluster, find_binaries


def postmaster_pid(root: Path) -> int:
    return int((root / 'data/postmaster.pid').read_text().splitlines()[0])


class PostgresSupportTests(unittest.TestCase):
    def test_socket_byte_limits_before_initdb_and_cleanup(self) -> None:
        class Probe(PostgresCase):
            def test_body(self) -> None:
                self.fail('failed setup must never run a test body')

        with tempfile.TemporaryDirectory() as temporary:
            for platform, limit in (('darwin', 103), ('linux', 107)):
                for length in (limit, limit + 1):
                    padding = length - len(str(Path(temporary) / 'éé' / '.s.PGSQL.5432').encode('utf-8'))
                    root = Path(temporary) / ('éé' + 'x' * padding)
                    socket = root / '.s.PGSQL.5432'
                    for required in ('0', '1'):
                        with self.subTest(platform=platform, length=length, required=required):
                            self.assertEqual(len(str(socket).encode('utf-8')), length)
                            self.assertLess(len(str(socket)), limit)
                            root.mkdir()
                            with (patch('devtools.postgres_support.sys.platform', platform),
                                  patch.dict(os.environ, {'CVR_REQUIRE_POSTGRES': required}),
                                  patch('devtools.postgres_support.find_binaries', return_value=Path('/unused')),
                                  patch('devtools.postgres_support.tempfile.mkdtemp', return_value=str(root)),
                                  patch('devtools.postgres_support.subprocess.run', side_effect=RuntimeError('intentional initdb failure')) as run,
                                  patch('devtools.postgres_support.importlib.import_module')):
                                result = unittest.TestResult()
                                _ = unittest.defaultTestLoader.loadTestsFromTestCase(Probe).run(result)
                            self.assertEqual(result.skipped, [])
                            self.assertEqual(len(result.errors), 1)
                            self.assertEqual(result.failures, [])
                            if length == limit:
                                self.assertIn('RuntimeError: intentional initdb failure', result.errors[0][1])
                                run.assert_called_once()
                            else:
                                self.assertIn('RuntimeError: PostgreSQL Unix socket path', result.errors[0][1])
                                self.assertIn(str(socket), result.errors[0][1])
                                self.assertIn(f'{length} bytes', result.errors[0][1])
                                self.assertIn(f'limit {limit}', result.errors[0][1])
                                self.assertIn('shorter TMPDIR', result.errors[0][1])
                                run.assert_not_called()
                            self.assertFalse(root.exists())

    def test_discovery_fallbacks_and_highest_complete_package(self) -> None:
        with tempfile.TemporaryDirectory(prefix='cvr-pg-discovery-') as tmp:
            root = Path(tmp)
            for major in ('16', '18', '99'):
                bindir = root / major / 'bin'
                bindir.mkdir(parents=True)
                for name in ('initdb', 'pg_ctl', 'postgres'):
                    if major == '99' and name == 'postgres':
                        continue
                    binary = bindir / name
                    binary.touch()
                    binary.chmod(0o700)
            self.assertEqual(find_binaries(path='', packages=root), root / '18/bin')
            self.assertIsNone(find_binaries(path='', packages=root / 'absent'))
            def on_path(name: str, path: str | None = None) -> str | None:
                _ = path
                return str(root / '16/bin' / name) if name in ('initdb', 'pg_ctl') else None

            def config_on_path(name: str, path: str | None = None) -> str | None:
                _ = path
                return '/fake/pg_config' if name == 'pg_config' else None

            with patch('devtools.postgres_support.shutil.which', side_effect=on_path):
                self.assertEqual(find_binaries(packages=root), root / '16/bin')
            with (patch('devtools.postgres_support.shutil.which', side_effect=config_on_path),
                  patch('devtools.postgres_support.subprocess.run',
                        return_value=subprocess.CompletedProcess(['/fake/pg_config'], 0, str(root / '16/bin'), ''))):
                self.assertEqual(find_binaries(packages=root), root / '16/bin')

    def test_missing_dependencies_skip_normally_and_fail_when_required(self) -> None:
        class Probe(PostgresCase):
            def test_body(self) -> None:
                self.fail('unavailable backend must never run a test body')

        for missing in ('binaries', 'psycopg'):
            for required in ('0', '1'):
                with self.subTest(missing=missing, required=required):
                    dependency = (patch('devtools.postgres_support.find_binaries', return_value=None) if missing == 'binaries'
                                  else patch('devtools.postgres_support.importlib.import_module', side_effect=ImportError('psycopg')))
                    with dependency, patch.dict(os.environ, {'CVR_REQUIRE_POSTGRES': required}):
                        result = unittest.TestResult()
                        _ = unittest.defaultTestLoader.loadTestsFromTestCase(Probe).run(result)
                    self.assertEqual(len(result.skipped), int(required == '0'))
                    self.assertEqual(len(result.errors), int(required == '1'))
                    self.assertEqual(result.failures, [])
                    message = result.errors[0][1] if required == '1' else result.skipped[0][1]
                    self.assertIn('local PostgreSQL unavailable', message)
                    self.assertIn('binaries not found' if missing == 'binaries' else 'psycopg is not installed', message)
                    if required == '1':
                        self.assertIn('CVR_REQUIRE_POSTGRES=1', message)


class PostgresCleanupTests(PostgresCase):
    def test_killing_test_process_group_does_not_leave_postmaster(self) -> None:
        script = ('import sys, time; from pathlib import Path; '
                  'from devtools.postgres_support import PostgresCase; '
                  'PostgresCase.setUpClass(); cluster = PostgresCase.cluster; '
                  'Path(sys.argv[1]).write_text(str(cluster.root)); time.sleep(60)')
        with (tempfile.TemporaryDirectory(prefix='cvr-pg-kill-') as temporary,
              (Path(temporary) / 'child.stderr').open('wb') as errors):
            ready = Path(temporary) / 'ready'
            child = subprocess.Popen([sys.executable, '-B', '-c', script, str(ready)],
                                     env={**os.environ, 'TMPDIR': temporary},
                                     stdout=subprocess.DEVNULL, stderr=errors,
                                     start_new_session=True)
            pid: int | None = None
            try:
                deadline = time.monotonic() + 15
                while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(ready.exists(), 'child did not start a cluster:\n'
                                + (Path(temporary) / 'child.stderr').read_text())
                root = Path(ready.read_text())
                pid = postmaster_pid(root)
                os.killpg(child.pid, signal.SIGKILL)
                _ = child.wait(timeout=5)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(.01)
                with self.assertRaises(ProcessLookupError, msg='postmaster survived the killed test group'):
                    os.kill(pid, 0)
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                _ = child.wait(timeout=5)
                # Reap a detached server too if the regression returns.
                if pid is not None:
                    try:
                        os.kill(pid, signal.SIGQUIT)
                    except ProcessLookupError:
                        pass
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        time.sleep(.01)
                if ready.exists():
                    # The old harness puts its root outside TMPDIR.
                    import shutil
                    shutil.rmtree(ready.read_text(), ignore_errors=True)

    def test_databases_are_isolated_and_dropped_after_test_failure(self) -> None:
        outer = self
        dsns: list[str] = []

        class Fails(unittest.TestCase):
            def test_body(self) -> None:
                dsn = outer.cluster.database(self)
                dsns.append(dsn)
                store = PostgresStore(dsn)
                self.addCleanup(store.close)
                store.cache_put(1, 'kind', 'rev', {'value': 7})
                self.fail('intentional body failure')

        result = unittest.TestResult()
        _ = unittest.defaultTestLoader.loadTestsFromTestCase(Fails).run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(result.errors, [])
        import psycopg
        with self.assertRaisesRegex(psycopg.OperationalError, 'database .* does not exist'):
            with psycopg.connect(dsns[0]):
                self.fail('failed test database was not dropped')
        first, second = PostgresStore(self.cluster.database(self)), PostgresStore(self.cluster.database(self))
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        first.cache_put(1, 'kind', 'rev', {'value': 9})
        self.assertIsNone(second.cache_get(1, 'kind', 'rev'))

    def test_class_cleanup_stops_server_when_setup_fails_after_start(self) -> None:
        roots: list[Path] = []
        pids: list[int] = []

        class Fails(PostgresCase):
            @classmethod
            @override
            def setUpClass(cls) -> None:
                super().setUpClass()
                roots.append(cls.cluster.root)
                pids.append(postmaster_pid(cls.cluster.root))
                raise RuntimeError('intentional class setup failure')

            def test_body(self) -> None:
                self.fail('failed setup must not reach the test body')

        result = unittest.TestResult()
        with contextlib.redirect_stderr(io.StringIO()):
            _ = unittest.defaultTestLoader.loadTestsFromTestCase(Fails).run(result)
        self.assertEqual(len(result.errors), 1)
        self.assertIn('intentional class setup failure', result.errors[0][1])
        self.assertEqual(len(roots), 1)
        self.assertFalse(roots[0].exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(pids[0], 0)

    def test_cleanup_when_initdb_or_start_raises(self) -> None:
        original_run, original_start = PostgresCluster.run, PostgresCluster.start
        for failure in ('initdb', 'start'):
            with self.subTest(failure=failure):
                roots: list[Path] = []
                pids: list[int] = []

                def run(cluster: PostgresCluster, binary: str, *args: str) -> None:
                    if binary == failure:
                        roots.append(cluster.root)
                        raise RuntimeError('intentional startup failure')
                    original_run(cluster, binary, *args)

                def start(cluster: PostgresCluster) -> None:
                    original_start(cluster)
                    roots.append(cluster.root)
                    pids.append(postmaster_pid(cluster.root))
                    raise RuntimeError('intentional startup failure')

                class Fails(PostgresCase):
                    def test_body(self) -> None:
                        self.fail('failed setup must not reach the test body')

                result = unittest.TestResult()
                failure_patch = (patch.object(PostgresCluster, 'run', new=run) if failure == 'initdb'
                                 else patch.object(PostgresCluster, 'start', new=start))
                with failure_patch:
                    _ = unittest.defaultTestLoader.loadTestsFromTestCase(Fails).run(result)
                self.assertEqual(len(result.errors), 1)
                self.assertIn('intentional startup failure', result.errors[0][1])
                self.assertEqual(len(roots), 1)
                self.assertFalse(roots[0].exists())
                for pid in pids:
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
