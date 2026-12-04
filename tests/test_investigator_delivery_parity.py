"""Delivery behavior captured on unchanged code before the NULL fallback guard."""
from collections.abc import Mapping, Sequence
import hashlib
import json
import os
from math import inf
from typing import TYPE_CHECKING, LiteralString, override
import unittest
from unittest.mock import patch

from investigator.runtime import deliver
from investigator.store import Investigations, stored_answer
from monitor.http import DeliveryFailure
from monitor.offline import no_network
from test_investigator_runtime import ClockStore, ENV, answer, required, seed

if TYPE_CHECKING:
    from investigator.agent import RunResult
    from investigator.store import InvestigationRow
    from monitor.store import Cursor

IDENT = 'live:strict:strict-001'


class DeliveryNotifier:
    deadline: float = float('inf')
    lookup_result: object = None
    send_result: object = '123.1'
    lookup_error: BaseException | None = None
    send_error: BaseException | None = None

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]]

    def send(self, key: str, text: str, parent: str | None = None,
             blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> object:
        if broadcast:raise AssertionError('Investigator replies must not broadcast')
        self.calls.append(('send', key, text, parent, blocks))
        if self.send_error is not None:
            raise self.send_error
        return self.send_result

    def lookup(self, key: str, parent: str | None = None,
               oldest: float | None = None) -> object:
        self.calls.append(('lookup', key, parent, oldest))
        if self.lookup_error is not None:
            raise self.lookup_error
        return self.lookup_result

    def acknowledged(self, ts: str) -> bool:
        _ = ts
        raise AssertionError('investigator delivery must not check acknowledgements')


class InvestigatorDeliveryParityTests(unittest.TestCase):
    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.store: ClockStore
        self.repo: Investigations
        self.notifier: DeliveryNotifier

    @override
    def setUp(self) -> None:
        guard = no_network()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)
        env = patch.dict(os.environ, ENV, clear=True)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.store = ClockStore()
        self.addCleanup(self.store.close)
        self.repo = Investigations(self.store)
        self.repo.migrate()
        self.repo.activate_and_admit()
        self.store.now += 2
        seed(self.store)
        self.repo.activate_and_admit()
        _ = required(self.repo.claim('analysis'))
        result: 'RunResult' = {
            'answer': answer(), 'execution_log': [], 'transport_meta': {},
            'validation_problems': [],
        }
        self.assertTrue(self.repo.ready(IDENT, 'analysis', result, 'Stored fallback reply.'))
        self.notifier = DeliveryNotifier()
        self.notifier.calls = []

    def reset(self, *, ambiguous: bool = False, age: float = 1,
              reply: str | None = 'Stored fallback reply.',
              malformed: bool = False) -> 'InvestigationRow':
        self.store.now = float(required(self.repo.get(IDENT))['parent_ts']) + age
        _ = self.store.sql(
            'UPDATE investigations SET status=?,ambiguous=?,claim=NULL,claim_until=0,' +
            'next_attempt=0,delivery_attempts=0,error_code=NULL,reply_ts=NULL,reply=?,answer=?',
            ('delivering' if ambiguous else 'ready', int(ambiguous), reply,
             '{' if malformed else json.dumps(answer())))
        self.notifier.calls = []
        self.notifier.lookup_result = None
        self.notifier.send_result = '123.1'
        self.notifier.lookup_error = self.notifier.send_error = None
        return required(self.repo.claim('delivery', delivery=True))

    def observe(self, row: 'InvestigationRow', *, deadline: float = inf,
                holder: str = 'delivery') -> str:
        """Hash observable SQL order, notifier calls, logs, exceptions and saved row."""
        calls: list[tuple[LiteralString, tuple[object, ...]]] = []
        sql = self.store.sql

        def record(statement: LiteralString, args: Sequence[object] = ()) -> 'Cursor':
            calls.append((statement, tuple(args)))
            return sql(statement, args)

        escaped: tuple[str, str] | None = None
        logs: list[tuple[str, tuple[object, ...]]] = []

        def record_error(message: str, *args: object) -> None:
            logs.append((message, args))

        with patch.object(self.store, 'sql', side_effect=record), \
                patch('investigator.runtime.log.error', side_effect=record_error):
            try:
                deliver(self.repo, row, holder, self.notifier, deadline)
            except BaseException as error:
                escaped = (type(error).__name__, str(error))
        saved = required(self.repo.get(IDENT))
        # Logged messages contain only an exception class, never provider text.
        observed = (calls, self.notifier.calls, saved, logs, escaped, self.notifier.deadline)
        return hashlib.sha256(json.dumps(observed, sort_keys=True).encode()).hexdigest()

    def test_non_null_delivery_paths_keep_bytes_state_order_and_exceptions(self) -> None:
        # Digests are captured before changing runtime.py; do not regenerate after it.
        cases: tuple[tuple[str, bool, float, object, object, BaseException | None,
                           BaseException | None, str | None, bool, str], ...] = (
            ('null fallback unused', False, 1, None, '123.1', None, None, None, False, 'b6505f8001d5f42f3a5689828238252ceac0b6b23c1babb9cc56e7191f30d856'),
            ('rendered', False, 1, None, '123.1', None, None, 'Stored fallback reply.', False, '2746f7ff20eed7a7d8d0ba9f8e56abf839cc95b2f7e60c5fe8a919fa8834c3ee'),
            ('fallback', False, 1, None, '123.1', None, None, 'Stored fallback reply.', True, 'a1b2e0226b9544d0f903291a89890fc48e0968d458abfbe0c8635a465e3a4690'),
            ('empty fallback', False, 1, None, '123.1', None, None, '', True, '4b05ea15fe0ef2b1888bee2fd8c7263d8051f5bba0e9e9a35328de594e357451'),
            ('literal null text', False, 1, None, '123.1', None, None, 'null', True, '49710270eda7881e81ef245fc831f9b31c97cc7f91976f943b67a642bfdcaae4'),
            ('definite rejection', False, 1, None, '123.1', None, DeliveryFailure(False, 1200.5), 'Stored fallback reply.', False, 'dada17562ef0a0394a56fc82de743edc2a8610f94d17dc40506f84b201893688'),
            ('uncertain rejection', False, 1, None, '123.1', None, DeliveryFailure(True), 'Stored fallback reply.', False, '436b889c6dba4341e31a16beae8ce530f39f305f2f5c874abc037d9ceee5818e'),
            ('native send exception', False, 1, None, '123.1', None, ValueError('private provider body'), 'Stored fallback reply.', False, '436b889c6dba4341e31a16beae8ce530f39f305f2f5c874abc037d9ceee5818e'),
            ('send none', False, 1, None, None, None, None, 'Stored fallback reply.', False, '436b889c6dba4341e31a16beae8ce530f39f305f2f5c874abc037d9ceee5818e'),
            ('send empty', False, 1, None, '', None, None, 'Stored fallback reply.', False, '436b889c6dba4341e31a16beae8ce530f39f305f2f5c874abc037d9ceee5818e'),
            ('send number', False, 1, None, 7, None, None, 'Stored fallback reply.', False, '436b889c6dba4341e31a16beae8ce530f39f305f2f5c874abc037d9ceee5818e'),
            ('process interrupted', False, 1, None, '123.1', None, KeyboardInterrupt('interrupted'), 'Stored fallback reply.', False, '88aeee1d50164cf64078b4a91bbd555b86088ec6a9e0fed2c785fd565b8664d9'),
            ('reconciled hit', True, 1, '123.2', '123.1', None, None, 'Stored fallback reply.', True, 'cacfc280e26666477e92a74588f9741f987893eba4fb35172e529d0cf1d85951'),
            ('reconciled miss', True, 1, None, '123.1', None, None, 'Stored fallback reply.', False, 'c67bd7288fc88cb2e0cff1b08eaa7c0fa0b302e0c344c9a3f91c41925d7ebf8b'),
            ('reconciled fallback', True, 1, None, '123.1', None, None, 'Stored fallback reply.', True, '503e221ac7e375e5c3f5a108b9ac4d74286e6cb8bae986a6c8af421a55793edf'),
            ('failed lookup', True, 1, None, '123.1', DeliveryFailure(False, 900), None, 'Stored fallback reply.', False, '518c34e0df8dc6b078504b0ce21e552da8edc07cf0123acd7c84866ed01dbff6'),
            ('native lookup exception', True, 1, None, '123.1', TypeError('private lookup body'), None, 'Stored fallback reply.', False, '8ff6cecdd42be21b601c524b05b0e7884b6e5b9a50d5bbfc0559fc586ecb80cd'),
            ('invalid lookup', True, 1, 7, '123.1', None, None, 'Stored fallback reply.', True, 'b4caed8687cc8b4cb25d2bac06715f0dbe15eec60bb8a2e8bd8108a3f8ec6c8d'),
            ('empty lookup', True, 1, '', '123.1', None, None, 'Stored fallback reply.', True, 'b4caed8687cc8b4cb25d2bac06715f0dbe15eec60bb8a2e8bd8108a3f8ec6c8d'),
            ('six hours', False, 21600, None, '123.1', None, None, 'Stored fallback reply.', False, '81f624456d2c81f19d486da7d1b8561806f26c2bee07cfc6e5d35330b2429027'),
            ('stale', False, 21600.000001, None, '123.1', None, None, 'Stored fallback reply.', False, '47b6089eaf03f0053a76c93e360c885018a7e99cb178241689cd39d36d2756c1'),
            ('stale reconciled miss', True, 21600.000001, None, '123.1', None, None, 'Stored fallback reply.', False, '8b4ae621e72bbb2c5ecf7c2c0211828b1cff4f67196c4040b38bb5fd3742595d'),
            ('old reconciled hit', True, 86401, '123.2', '123.1', None, None, 'Stored fallback reply.', True, '2debbf2b88f45046db4f9dcb1729da5bd5b7903263fe83c4048211564e3355e8'),
            ('unreconciled miss', True, 86401, None, '123.1', None, None, 'Stored fallback reply.', False, '1cbd5f66756254bbb65afa44393fabaf1c04369b62ea01b3c7f6a36a429588a9'),
            ('unreconciled failure', True, 86401, None, '123.1', DeliveryFailure(False), None, 'Stored fallback reply.', False, '1cbd5f66756254bbb65afa44393fabaf1c04369b62ea01b3c7f6a36a429588a9'),
        )
        for name, ambiguous, age, lookup, send, lookup_error, send_error, reply, malformed, expected in cases:
            with self.subTest(path=name):
                row = self.reset(ambiguous=ambiguous, age=age, reply=reply, malformed=malformed)
                self.notifier.lookup_result, self.notifier.send_result = lookup, send
                self.notifier.lookup_error, self.notifier.send_error = lookup_error, send_error
                self.assertEqual(self.observe(row), expected)

    def test_gate_owner_and_deadline_paths_keep_order(self) -> None:
        for name, expected in (
                ('gate', 'f539c5f634f79e71e8f0e8e9b7b7be764bac0b637a25f8100dc1ec08aa3b4fcf'), ('owner', 'f7f79dddffe0675402507b31333e2ff375c9b2d2560b9e8918c9b40f06dab7be'), ('deadline', '8307c7fad42dd3539c86d152a8754fb0680cc2e3c3574317fb9a255c68708fe0')):
            with self.subTest(path=name):
                row = self.reset()
                with patch.dict(os.environ, {'INVESTIGATOR_POSTING_ENABLED': 'false'} if name == 'gate' else {}):
                    self.assertEqual(self.observe(row, deadline=0 if name == 'deadline' else float('inf'),
                                                  holder='other' if name == 'owner' else 'delivery'), expected)

    def test_malformed_stored_answer_keeps_exception_class_and_message(self) -> None:
        row = self.reset()
        cases: tuple[tuple[str | None, type[Exception], str], ...] = (
            (None, TypeError, 'the JSON object must be str, bytes or bytearray, not NoneType'),
            ('{', json.JSONDecodeError,
             'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'),
        )
        for raw, error_type, message in cases:
            with self.subTest(raw=raw):
                row['answer'] = raw
                with self.assertRaises(error_type) as caught:
                    _ = stored_answer(row)
                self.assertIs(type(caught.exception), error_type)
                self.assertEqual(str(caught.exception), message)
