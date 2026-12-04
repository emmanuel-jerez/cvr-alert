"""Outbox native-operation parity, captured before the adapter typing change."""
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
import json
from operator import setitem
from typing import TYPE_CHECKING, Protocol, override
import unittest
from unittest.mock import patch

from monitor import outbox
from monitor.http import DeliveryFailure
from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from monitor.ports import Notifier, Store, Watchdog
    from monitor.store import NotificationRow


class OutboxSeam(Protocol):
    def drain(self, store: "Store", notifier: "Notifier", watchdog: "Watchdog", now: int,
              live: bool = False, deadline: float | None = None,
              clock: Callable[[], int] | None = None) -> None: ...
    def prior_update(self, rows: Sequence["NotificationRow"], row: "NotificationRow",
                     entry: object) -> bool: ...


seam: OutboxSeam = outbox
write: Callable[..., None] = setitem
type Trace = list[tuple[str, tuple[object, ...]]]


def notification(seq: int = 1, action: str = 'initial', payload: object = None,
                 status: str = 'pending', incident: str = 'incident') -> "NotificationRow":
    if payload is None:
        payload = {'time': 1000, 'detector': 'measurement', 'action': action,
                   'values': {}, 'extra': {'preserved': True}}
    return {'dedupe_key': f'{incident}:{seq}', 'incident_id': incident, 'action': action,
            'seq': seq, 'payload': json.dumps(payload), 'status': status, 'attempts': 0,
            'first_failed': None, 'last_failed': None, 'next_attempt': 0,
            'parent_ts': None, 'message_ts': None, 'claim': None, 'claim_until': 0,
            'claimed_at': 123.5, 'ambiguous': 0}


class TraceStore(SQLiteStore):
    @override
    def __init__(self, rows: Sequence["NotificationRow"], trace: Trace) -> None:
        super().__init__()
        # The inherited Store port uses an in-memory SQLite database; outbox
        # operations below record calls without validating unchecked timestamps.
        self.saved: list["NotificationRow"] = list(rows)
        self.trace: Trace = trace
        self.claimed: bool = True
        self.delivery_error: Exception | None = None

    @override
    def rows(self, live: bool = False) -> list["NotificationRow"]:
        self.trace.append(('rows', (live,)))
        return [r.copy() for r in self.saved]

    @override
    def claim(self, key: str, holder: str, now: float, live: bool = False, slack: float = 0) -> bool:
        self.trace.append(('claim', (key, bool(holder), now, live, slack)))
        return self.claimed

    @override
    def expire(self, key: str, live: bool = False) -> None:
        self.trace.append(('expire', (key, live)))
        for row in self.saved:
            if row['dedupe_key'] == key:
                row['status'] = 'expired'

    @override
    def delivered(self, key: str, holder: str, now: float, ts: object = None, status: str = 'sent',
                  live: bool = False, parent: object = None) -> None:
        self.trace.append(('delivered', (key, bool(holder), now, ts, status, live, parent)))
        if self.delivery_error is not None:
            raise self.delivery_error
        for row in self.saved:
            if row['dedupe_key'] == key:
                row['status'] = status
                write(row, 'message_ts', ts)
                write(row, 'parent_ts', parent)

    @override
    def failed(self, row: "NotificationRow", holder: str, now: float, ambiguous: bool | int = False,
               live: bool = False, retry_after: float = 0) -> None:
        self.trace.append(('failed', (row['dedupe_key'], bool(holder), now,
                                     ambiguous, live, retry_after)))


class TraceNotifier:
    def __init__(self, trace: Trace, ts: object = '1.0') -> None:
        self.trace: Trace = trace
        self.ts: object = ts
        self.found: object = None
        self.ack: bool = False
        self.error: Exception | None = None
        self.deadline: float = 999

    def send(self, key: str, text: str, parent: object = None,
             blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> object:
        self.trace.append(('send', (key, text, parent, blocks)+((broadcast,) if broadcast else ())))
        if self.error is not None:
            raise self.error
        return self.ts

    def lookup(self, key: str, parent: object = None, oldest: float | None = None) -> object:
        self.trace.append(('lookup', (key, parent, oldest)))
        if self.error is not None:
            raise self.error
        return self.found

    def acknowledged(self, ts: object) -> bool:
        self.trace.append(('acknowledged', (ts,)))
        return self.ack


class TraceWatchdog:
    def __init__(self, trace: Trace) -> None:
        self.trace: Trace = trace
        self.error: Exception | None = None

    def ping(self, now: int) -> None:
        self.trace.append(('ping', (now,)))

    def fail(self, now: int) -> None:
        self.trace.append(('fail', (now,)))
        if self.error is not None:
            raise self.error


class OutboxTypingParityTests(unittest.TestCase):
    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.trace: Trace = []
        self.notifier: TraceNotifier = TraceNotifier(self.trace)
        self.watchdog: TraceWatchdog = TraceWatchdog(self.trace)

    @override
    def setUp(self) -> None:
        _ = self.enterContext(patch('monitor.outbox.time.monotonic', return_value=0))
        _ = self.enterContext(patch('monitor.outbox.format_message', return_value='complete text'))
        _ = self.enterContext(patch('monitor.outbox.format_blocks', return_value=[{'type': 'fixture'}]))

    def drain(self, rows: Sequence["NotificationRow"], now: int = 1000,
              clock: Callable[[], int] | None = None) -> TraceStore:
        store = TraceStore(rows, self.trace)
        self.addCleanup(store.close)
        seam.drain(store, self.notifier, self.watchdog, now, live=True, deadline=45, clock=clock)
        self.assertEqual(self.notifier.deadline, 45)
        return store

    def calls(self, name: str) -> list[tuple[object, ...]]:
        return [args for method, args in self.trace if method == name]

    def test_unchecked_send_timestamps_and_parent_identity(self) -> None:
        for ts in ('1.0', 1, True, 1.5, None, False, 0, '', [], [1], {}, {'x': 1}):
            with self.subTest(ts=ts):
                self.trace.clear()
                self.notifier.ts = ts
                _ = self.drain([notification(), notification(2, 'attach')])
                sends = self.calls('send')
                self.assertEqual(len(sends), 2 if ts else 1)
                self.assertIs(self.calls('delivered')[0][3], ts)
                if ts:
                    self.assertIs(sends[1][2], ts)
                    self.assertIs(self.calls('delivered')[1][6], ts)

    def test_lookup_returns_are_only_compared_with_none(self) -> None:
        timestamps: list[object] = ['found', False, 0, '', [], {}, None]
        for ts in timestamps:
            with self.subTest(ts=ts):
                self.trace.clear()
                self.notifier.found = ts
                row = notification()
                row['ambiguous'] = 1
                _ = self.drain([row])
                self.assertEqual(self.calls('lookup'), [('incident:1', None, 123.5)])
                self.assertEqual(len(self.calls('send')), int(ts is None))
                self.assertIs(self.calls('delivered')[0][3], self.notifier.ts if ts is None else ts)

    def test_ack_cache_suppresses_repeated_updates_without_lookup_or_send(self) -> None:
        parent = notification(status='sent')
        parent['message_ts'] = 'parent'
        prior = notification(2, 'thread_update', status='sent')
        self.notifier.ack = True
        _ = self.drain([parent, prior, notification(3, 'thread_update'), notification(4, 'thread_update')])
        self.assertEqual(self.calls('acknowledged'), [('parent',)])
        self.assertEqual(self.calls('send'), [])
        self.assertEqual(self.calls('lookup'), [])
        self.assertEqual([args[4] for args in self.calls('delivered')], ['suppressed', 'suppressed'])

    def test_unhashable_parent_fails_at_ack_cache_before_acknowledgement(self) -> None:
        self.notifier.ts = [1]
        rows = [notification(), notification(2, 'thread_update', status='sent'), notification(3, 'thread_update')]
        with self.assertLogs('monitor.outbox', level='ERROR') as logs:
            _ = self.drain(rows)
        self.assertEqual(logs.output, ['ERROR:monitor.outbox:Notification delivery failed: TypeError'])
        self.assertEqual(self.calls('acknowledged'), [])
        self.assertEqual(self.calls('failed'), [('incident:3', True, 1000, False, True, 0)])

    def test_delivery_failure_preserves_integer_ambiguity_and_retry_after(self) -> None:
        for ambiguity in (0, 2):
            for failure in (DeliveryFailure(False, retry_after=777), DeliveryFailure(True, retry_after=777)):
                with self.subTest(ambiguity=ambiguity, failure=failure.ambiguous):
                    self.trace.clear()
                    self.notifier.error = failure
                    row = notification()
                    row['ambiguous'] = ambiguity
                    _ = self.drain([row], clock=iter([1000, 1040]).__next__)
                    expected = ambiguity or failure.ambiguous
                    actual = self.calls('failed')[0]
                    self.assertEqual(actual, ('incident:1', True, 1040, expected, True, 777))
                    self.assertIs(type(actual[3]), type(expected))
                    self.assertEqual(self.calls('delivered'), [])

    def test_generic_delivery_failure_uses_boolean_ambiguity(self) -> None:
        self.notifier.error = ValueError('private response')
        row = notification()
        row['ambiguous'] = 2
        with self.assertLogs('monitor.outbox', level='ERROR') as logs:
            _ = self.drain([row])
        self.assertEqual(logs.output, ['ERROR:monitor.outbox:Notification delivery failed: ValueError'])
        self.assertIs(self.calls('failed')[0][3], True)

    def test_payload_read_errors_keep_exact_exceptions_before_claim_and_run_finally(self) -> None:
        cases: list[tuple[str, type[Exception], str]] = [
            ('null', AttributeError, "'NoneType' object has no attribute 'get'"),
            ('[]', AttributeError, "'list' object has no attribute 'get'"),
            ('1', AttributeError, "'int' object has no attribute 'get'"),
            ('"value"', AttributeError, "'str' object has no attribute 'get'"),
            ('{}', KeyError, "'time'"),
            ('{"time":"x"}', TypeError, "unsupported operand type(s) for -: 'int' and 'str'"),
            ('{"time":null}', TypeError, "unsupported operand type(s) for -: 'int' and 'NoneType'"),
            ('bad json', json.JSONDecodeError, 'Expecting value: line 1 column 1 (char 0)'),
        ]
        for raw, kind, message in cases:
            with self.subTest(raw=raw):
                self.trace.clear()
                row = notification()
                row['payload'] = raw
                with self.assertRaises(kind) as caught:
                    _ = self.drain([row])
                self.assertIs(type(caught.exception), kind)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(self.calls('claim'), [])
                self.assertEqual(self.calls('rows'), [(True,), (True,)])

    def test_late_short_circuit_and_nonfinite_times_are_unchanged(self) -> None:
        for payload in ({'late': True}, {'time': float('nan')}, {'time': float('inf')},
                        {'time': False}, {'time': -float('inf')}):
            with self.subTest(payload=payload):
                self.trace.clear()
                if 'time' not in payload:
                    with self.assertRaises(KeyError) as caught:
                        _ = self.drain([notification(payload=payload)])
                    self.assertEqual(str(caught.exception), "'time'")
                else:
                    _ = self.drain([notification(payload=payload)])
                    self.assertEqual(len(self.calls('send')), int(payload['time'] != -float('inf')))

    def test_prior_update_short_circuits_and_keeps_exact_detector_errors(self) -> None:
        current = notification(4, 'thread_update')
        unread = notification(1, 'thread_update')
        unread['payload'] = 'bad json'
        self.assertFalse(seam.prior_update([unread], current, {}))
        unread['status'] = 'sent'
        with self.assertRaises(json.JSONDecodeError) as caught:
            _ = seam.prior_update([unread], current, {})
        self.assertEqual(str(caught.exception), 'Expecting value: line 1 column 1 (char 0)')
        for raw, kind, message in (('[]', TypeError, 'list indices must be integers or slices, not str'),
                                    ('{}', KeyError, "'detector'")):
            unread['payload'] = raw
            with self.assertRaises(kind) as caught_read:
                _ = seam.prior_update([unread], current, {'detector': 'measurement'})
            self.assertIs(type(caught_read.exception), kind)
            self.assertEqual(str(caught_read.exception), message)
        unread['payload'] = '{"detector":"measurement"}'
        with self.assertRaises(KeyError) as caught_entry:
            _ = seam.prior_update([unread], current, {})
        self.assertEqual(str(caught_entry.exception), "'detector'")
        self.assertTrue(seam.prior_update([unread, notification(payload=[])], current,
                                         {'detector': 'measurement'}))

    def test_last_failed_none_keeps_native_error_and_watchdog_threshold(self) -> None:
        for last, expected in ((None, None), (1899.0, False), (1900.0, True)):
            with self.subTest(last=last):
                self.trace.clear()
                row = notification()
                row['attempts'] = 3
                row['first_failed'] = 1000
                row['last_failed'] = last
                row['next_attempt'] = 9999
                if expected is None:
                    with self.assertRaises(TypeError) as caught:
                        _ = self.drain([row])
                    self.assertEqual(str(caught.exception), "unsupported operand type(s) for -: 'NoneType' and 'int'")
                else:
                    _ = self.drain([row])
                    self.assertEqual(self.calls('fail'), [(1000,)] if expected else [])

    def test_lazy_prior_update_resolves_decoder_on_each_read(self) -> None:
        reads: list[str] = []
        swaps = ExitStack()

        def second(raw: str) -> object:
            reads.append(raw)
            return {'detector': 'measurement'}

        def first(raw: str) -> object:
            reads.append(raw)
            # Change the decoder during iteration; the next matching row must
            # resolve the module attribute again, rather than use a cached alias.
            _ = swaps.enter_context(patch('monitor.outbox.json.loads', new=second))
            return {'detector': 'other'}

        rows = [notification(1, 'thread_update', status='sent'),
                notification(2, 'thread_update', status='sent')]
        with patch('monitor.outbox.json.loads', new=first), swaps:
            self.assertTrue(seam.prior_update(rows, notification(3, 'thread_update'),
                                             {'detector': 'measurement'}))
        self.assertEqual(reads, [r['payload'] for r in rows])

    def test_first_failed_none_short_circuits_watchdog_arithmetic(self) -> None:
        row = notification()
        row['attempts'] = 3
        row['next_attempt'] = 9999
        _ = self.drain([row])
        self.assertEqual(self.calls('fail'), [])

    def test_formatter_preserves_original_payload_and_block_failure_falls_back(self) -> None:
        seen: list[object] = []

        def message(value: object) -> str:
            seen.append(value)
            return 'all text'

        def blocks(value: object) -> Sequence[Mapping[str, object]]:
            self.assertIs(value, seen[0])
            raise RuntimeError('private block failure')

        row = notification()
        with patch('monitor.outbox.format_message', side_effect=message), \
                patch('monitor.outbox.format_blocks', side_effect=blocks), \
                self.assertLogs('monitor.outbox', level='ERROR') as logs:
            _ = self.drain([row])
        self.assertEqual(seen, [json.loads(row['payload'])])
        self.assertEqual(self.calls('send'), [('incident:1', 'all text', None, None)])
        self.assertEqual(logs.output, ['ERROR:monitor.outbox:Notification blocks failed: RuntimeError'])

    def test_expired_initial_unblocks_update_without_reading_time(self) -> None:
        _ = self.drain([notification(status='expired'), notification(2, 'thread_update', payload={})])
        self.assertEqual(self.calls('expire'), [('incident:2', True)])
        self.assertEqual(self.calls('claim'), [])
        self.assertEqual(self.calls('send'), [])


if __name__ == '__main__':
    _ = unittest.main()
