"""Sandbox file client; only the parent owns tools, budgets and audit entries."""
from types import TracebackType
from typing import TYPE_CHECKING, Self
import json
import os
from pathlib import Path
import re
import stat
from threading import Event, Thread
import time
from uuid import uuid4

from monitor.decode import loads
from monitor.narrowing import is_object
from .tools import BudgetExceeded

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from .tools import Toolbox


def client_call(session_path: str | Path, name: object, args: object,
                timeout: float = 120) -> "JSON":
    session = Path(session_path)
    identity = uuid4().hex
    request = session / 'requests' / (identity + '.json')
    pending = request.with_suffix('.tmp')
    _ = pending.write_text(json.dumps({'name': name, 'args': args}, allow_nan=False))
    _ = pending.replace(request)
    response = session / 'responses' / request.name
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return loads(response.read_text())
        except FileNotFoundError:
            time.sleep(0.05)
    raise TimeoutError('Fixture tool bridge timed out')


class ToolBridge:
    """One serial worker; files are transport only, never accounting state.

    Directory descriptors anchor parent writes even if the child renames or
    replaces a bridge directory. Atomic responses do not follow file symlinks.
    """
    toolbox: "Toolbox"
    stop: Event
    thread: Thread

    def __init__(self, session: str | Path, toolbox: "Toolbox") -> None:
        self.toolbox = toolbox
        self.stop = Event()
        self.error: bool | None = None
        self.seen: set[str] = set()
        self.directories: list[int] = []
        for name in ('requests', 'responses', 'requests/done'):
            path = Path(session) / name
            path.mkdir()
            self.directories.append(os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        self.thread = Thread(target=self._serve, name='fixture-tool-bridge', daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.stop.set()
        self.thread.join()
        for fd in self.directories:
            os.close(fd)
        if self.error and kind is None:
            raise RuntimeError('Fixture tool bridge failed') from None

    def _serve(self) -> None:
        requests, responses, done = self.directories
        try:
            while not self.stop.is_set():
                for filename in sorted(os.listdir(requests)):
                    if not re.fullmatch(r'[0-9a-f]{32}\.json', filename) or filename in self.seen:
                        continue
                    try:
                        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=requests)
                    except (FileNotFoundError, OSError):
                        continue
                    with os.fdopen(fd) as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            continue
                        try:
                            request = loads(stream.read(65537))
                        except (ValueError, UnicodeError):
                            request = None
                    self.seen.add(filename)
                    if not is_object(request):
                        request = {}
                    try:
                        result = self.toolbox.call(request.get('name'), request.get('args'))
                    except BudgetExceeded:
                        result = {'status': 'budget_exhausted', 'instruction': 'Finalise now.'}
                    pending = uuid4().hex + '.tmp'
                    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=responses)
                    with os.fdopen(fd, 'w') as stream:
                        json.dump(result, stream, allow_nan=False)
                    os.replace(pending, filename, src_dir_fd=responses, dst_dir_fd=responses)
                    try:
                        os.replace(filename, filename, src_dir_fd=requests, dst_dir_fd=done)
                    except FileNotFoundError:
                        pass  # The child deleting transport files cannot erase the audit entry.
                _ = self.stop.wait(0.05)
        except Exception:
            self.error = True  # Never expose request contents or exception text.
