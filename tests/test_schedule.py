"""Schedule and history-slot parity captured before the Phase 4.3 move."""
from datetime import datetime
import hashlib
import json
import subprocess
import sys
import unittest

from monitor.core.timegrid import PT
from monitor.runner import history_slots, schedule
from monitor.schedule import history_slots as shared_history_slots, schedule as shared_schedule


def parity_digest(start: str, end: str) -> str:
    first = int(datetime.fromisoformat(start).replace(tzinfo=PT).timestamp())
    last = int(datetime.fromisoformat(end).replace(tzinfo=PT).timestamp())
    digest = hashlib.sha256()
    for tick in range(first, last, 300):
        slots = [list(history_slots(tick, count)) for count in (0, 1, 7, 14)]
        due = [schedule(after, through) for after, through in (
            (tick - 300, tick), (tick - 21600, tick),
            (tick, tick + 86400), (tick - 0.000001, tick),
        )]
        payload: list[object] = [tick, slots, due]
        digest.update(json.dumps(payload, separators=(',', ':')).encode())
    return digest.hexdigest()


class ScheduleTests(unittest.TestCase):
    def test_runner_keeps_the_public_helpers_importable(self) -> None:
        self.assertIs(history_slots, shared_history_slots)
        self.assertIs(schedule, shared_schedule)

    def test_outputs_match_pre_move_capture_across_five_minute_ticks(self) -> None:
        # Includes both 2026 DST transitions and fourteen subsequent baseline days.
        # Frozen from the original runner helpers, rather than recomputed expectations.
        for start, end, expected in (
            ('2026-03-07', '2026-03-24',
             '6300f8577df7f9da77768f252475ae5b6989eec36c604dfcdaf0bd75b2a3fbb2'),
            ('2026-10-01', '2026-10-04',
             'aef18777ad130b325fdf6b569e7fb59a38ae7167c23a07476445bf2d6d4a9f77'),
            ('2026-10-31', '2026-11-17',
             '0752ce23f40dbbb5f255954d64d6aaf3e93451a99be5d58ee021aedde9ad111f'),
        ):
            with self.subTest(start=start, end=end):
                self.assertEqual(parity_digest(start, end), expected)

    def test_import_boundaries_in_fresh_interpreters(self) -> None:
        for module, absent in (
            ('monitor.runner', ('monitor.warmup', 'monitor.sources', 'monitor.shopify')),
            ('monitor.warmup', ('monitor.runner',)),
            ('monitor.schedule', ('monitor.runner', 'monitor.warmup', 'monitor.sources')),
        ):
            with self.subTest(module=module):
                script = (f'import sys; import {module}; '
                          f'print(any(name in sys.modules for name in {absent!r}))')
                result = subprocess.run([sys.executable, '-c', script],
                                        capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.strip(), 'False')
