"""Malformed bridge requests preserve parent-owned audit and fallback results."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from investigator.bridge import ToolBridge
from investigator.tools import Toolbox, ToolArguments
from monitor.decode import loads
from typing import override


class Box(Toolbox):
    @override
    def _call(self, name: str, args: ToolArguments) -> object:
        return {'status': 'not_recorded'}


class BridgeParityTests(unittest.TestCase):
    def test_invalid_json_and_nondicts_still_consume_exactly_one_read(self) -> None:
        for raw in ['bad', 'null', '[]', '7', '{"name":7,"args":null}', '{}']:
            with self.subTest(raw=raw), TemporaryDirectory() as tmp:
                session = Path(tmp)
                box = Box(budget=1)
                with ToolBridge(session, box):
                    for index in range(2):
                        filename = f'{index:032x}.json'
                        pending = session / 'requests' / (filename + '.tmp')
                        _ = pending.write_text(raw)
                        _ = pending.replace(session / 'requests' / filename)
                        output = session / 'responses' / filename
                        deadline = time.monotonic() + 2
                        while not output.exists() and time.monotonic() < deadline:
                            time.sleep(0.005)
                        value = loads(output.read_text())
                        expected: dict[str, object] = (
                            {'status': 'error', 'reason': 'read failed or invalid arguments', 'error_code': 'invalid_arguments', 'tool_call_id': 't1'}
                            if index == 0 else {'status': 'budget_exhausted', 'instruction': 'Finalise now.'})
                        self.assertEqual(value, expected)
                self.assertEqual(len(box.execution_log), 1)
                self.assertEqual(box.execution_log[0]['name'], 'unknown_tool')
                self.assertEqual(box.execution_log[0]['args'], {})
                self.assertEqual(box.execution_log[0]['status'], 'error')
