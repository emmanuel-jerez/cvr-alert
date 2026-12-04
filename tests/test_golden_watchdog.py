"""The Python formatter owns the shared off-platform watchdog copy contract."""
from typing import TYPE_CHECKING
import unittest

from monitor.formatting import format_blocks, format_message
from golden_support import assert_golden, golden_json

if TYPE_CHECKING:
    from monitor.formatting import FormattingIntent


def capture_watchdog() -> list[dict[str, object]]:
    # Fixed UTC epochs exercise PST/PDT and the formatter's optional :minutes.
    cases: list[tuple[str, "FormattingIntent"]] = [
        ('stopped-pst-hour', {'detector': 'watchdog', 'action': 'initial',
         'severity': 'P1', 'time': 1768500000,
         'values': {'reasons': ['evaluation_stopped'], 'seconds_since_evaluation': 3661}}),
        ('delivery-pdt-minute', {'detector': 'watchdog', 'action': 'initial',
         'severity': 'P1', 'time': 1784138700,
         'values': {'reasons': ['persistent_delivery_failure']}}),
        ('both-pdt-hour', {'detector': 'watchdog', 'action': 'initial',
         'severity': 'P1', 'time': 1784138400,
         'values': {'reasons': ['evaluation_stopped', 'persistent_delivery_failure'],
                    'seconds_since_evaluation': 901}}),
        ('stopped-unknown', {'detector': 'watchdog', 'action': 'initial',
         'severity': 'P1', 'time': 1768500300,
         'values': {'reasons': ['evaluation_stopped'], 'seconds_since_evaluation': None}}),
        ('recovery-pst', {'detector': 'watchdog', 'action': 'recovery',
         'severity': 'P1', 'time': 1768500300, 'incident_start': 1768496700,
         'values': {}}),
        ('recovery-pdt', {'detector': 'watchdog', 'action': 'recovery',
         'severity': 'P1', 'time': 1784138400, 'incident_start': 1784138400,
         'values': {}}),
    ]
    for name,intent in list(cases[:2]):
        cases.append((name+'-late',{**intent,'late':True}))
    for action in ('update','recovery'):
        for seconds in (59,60):
            cases.append((f'{action}-elapsed-{seconds}', {'detector':'watchdog','action':action,
                'time':1784138400,'incident_start':1784138400-seconds,'values':{}}))
    for action in ('initial','update','attach','thread_update','escalation','recovery'):
        for late in (False,True):
            cases.append((f'{action}-late-{late}', {'detector':'watchdog','action':action,
                'time':1784138400,'values':{},'late':late}))
    return [{'name': name, 'intent': intent, 'text': format_message(intent),
             'blocks': format_blocks(intent)} for name, intent in cases]


class WatchdogGoldenTests(unittest.TestCase):
    def test_monitor_formatter_matches_shared_worker_fixture(self) -> None:
        assert_golden(self, capture_watchdog(), golden_json('watchdog.json'))
