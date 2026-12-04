"""Disposable Unix-socket PostgreSQL; local 16 does not cover Neon's 18.6 pooler."""
import os
import importlib
from functools import cache
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING, ClassVar, Never, override
import unittest
import uuid

if TYPE_CHECKING:
    import psycopg
    from psycopg.rows import DictRow


def find_binaries(*, path: str | None = None,
                  packages: Path | None = None) -> Path | None:
    """Prefer PATH, pg_config, then the newest complete packaged installation."""
    candidates: list[Path] = []
    for name in ('initdb', 'pg_ctl'):
        binary = shutil.which(name, path=path)
        if binary:
            candidates.append(Path(binary).resolve().parent)
    config = shutil.which('pg_config', path=path)
    if config:
        try:
            result = subprocess.run([config, '--bindir'], capture_output=True, text=True,
                                    check=True, timeout=5)
            candidates.append(Path(result.stdout.strip()))
        except (OSError, subprocess.SubprocessError):
            pass
    package_root = Path('/usr/lib/postgresql') if packages is None else packages
    candidates.extend(sorted((p / 'bin' for p in package_root.glob('*') if p.name.isdigit()),
                             key=lambda p: int(p.parent.name), reverse=True))
    return next((p for p in candidates if all(os.access(p / name, os.X_OK)
                                             for name in ('initdb', 'pg_ctl', 'postgres'))), None)


def unavailable(reason: str) -> Never:
    message = f'local PostgreSQL unavailable: {reason}; Production is Neon 18.6 with transaction pooling'
    if os.environ.get('CVR_REQUIRE_POSTGRES') == '1':
        raise RuntimeError('CVR_REQUIRE_POSTGRES=1: ' + message)
    raise unittest.SkipTest(message)


@cache
def report_version(major: int) -> None:
    print(f'\nPostgreSQL {major} via disposable Unix socket (Production: Neon 18.6, pooled; not covered)',
          file=sys.stderr, flush=True)


class PostgresCluster:
    """Register cleanup before initdb/start, including a partially successful start."""
    def __init__(self, owner: type[unittest.TestCase]) -> None:
        try:
            _ = importlib.import_module('psycopg')
        except ImportError:
            unavailable('psycopg is not installed')
        binaries = find_binaries()
        if binaries is None:
            unavailable('initdb/pg_ctl/postgres binaries not found (PATH, pg_config, /usr/lib/postgresql)')
        self.binaries: Path = binaries
        self.root: Path = Path(tempfile.mkdtemp(prefix='cvr-pg-'))
        self.data: Path = self.root / 'data'
        self.process: subprocess.Popen[bytes] | None = None
        owner.addClassCleanup(self.stop)
        socket = self.root / '.s.PGSQL.5432'
        length, limit = len(str(socket).encode('utf-8')), 103 if sys.platform == 'darwin' else 107
        if length > limit:
            raise RuntimeError(f'PostgreSQL Unix socket path {socket} is {length} bytes (limit {limit}); '
                               + 'use a shorter TMPDIR')
        self.run('initdb', '-D', str(self.data), '-U', 'cvr_test', '-A', 'trust', '--no-locale', '-E', 'UTF8')
        self.start()
        with self.connect() as connection:
            major = connection.info.server_version // 10000
        report_version(major)

    def start(self) -> None:
        # Inherit the test command's process group so verify can kill the whole tree.
        with (self.root / 'server.log').open('wb') as log:
            self.process = subprocess.Popen([str(self.binaries / 'postgres'), '-D', str(self.data),
                                             '-c', 'listen_addresses=', '-c', f'unix_socket_directories={self.root}',
                                             '-c', 'fsync=off', '-c', 'synchronous_commit=off',
                                             '-c', 'full_page_writes=off'],
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 10
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                lines = (self.data / 'postmaster.pid').read_text().splitlines()
            except FileNotFoundError:
                lines = []
            if lines and lines[-1].strip() == 'ready' and (self.root / '.s.PGSQL.5432').exists():
                return
            time.sleep(.01)
        raise RuntimeError('postgres did not become ready: ' + (self.root / 'server.log').read_text())

    def run(self, binary: str, *args: str) -> None:
        result = subprocess.run([str(self.binaries / binary), *args], capture_output=True,
                                text=True, timeout=20)
        if result.returncode:
            log = self.root / 'server.log'
            raise RuntimeError(f'{binary} failed: {result.stdout}{result.stderr}' +
                               (log.read_text() if log.exists() else ''))

    def dsn(self, database: str = 'postgres') -> str:
        from psycopg.conninfo import make_conninfo
        return make_conninfo(host=str(self.root), port=5432, user='cvr_test', dbname=database,
                             connect_timeout=5, sslmode='disable')

    def connect(self) -> "psycopg.Connection[DictRow]":
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.Connection[dict[str, object]].connect(self.dsn(), autocommit=True, row_factory=dict_row)

    def database(self, owner: unittest.TestCase) -> str:
        from psycopg import sql
        name = 'test_' + uuid.uuid4().hex
        owner.addCleanup(self.drop_database, name)
        with self.connect() as connection:
            _ = connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        return self.dsn(name)

    def drop_database(self, name: str) -> None:
        from psycopg import sql
        with self.connect() as connection:
            _ = connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))

    def stop(self) -> None:
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.send_signal(signal.SIGQUIT)
                try:
                    _ = self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    _ = self.process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError) as error:
            # No TemporaryDirectory finalizer may remove files under a live server.
            raise RuntimeError(f'postgres shutdown failed; cluster retained at {self.root}') from error
        shutil.rmtree(self.root)


class PostgresCase(unittest.TestCase):
    cluster: ClassVar[PostgresCluster]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.cluster = PostgresCluster(cls)
