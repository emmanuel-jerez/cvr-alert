"""Exact packet JSON captured before the 5.5 packet logic migration."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import MappingProxyType
from typing import TYPE_CHECKING, TypedDict
import unittest
from unittest.mock import patch

from investigator import packet
from monitor.decode import loads
from monitor.narrowing import is_object

if TYPE_CHECKING:
    from investigator.packet import Intent
    from monitor.formatting import FormattingSource, FormattingValues

    RedactionEmails = TypedDict('RedactionEmails', {'a@example.test': str, 'b@example.test': str})

    class RedactionCustomer(TypedDict):
        customer_id: int
        detail: str

    class RedactionSource(FormattingSource, RedactionEmails):
        email: str
        ip: str
        token: str
        note: str
        url: str
        nested: list[RedactionCustomer | list[str]]

    class RedactionValues(FormattingValues, total=False):
        note: str
        nested: dict[int, str]


SNAPSHOT = Path(__file__).parent / 'fixtures' / 'investigator-packets.json'
TICK = int(datetime.fromisoformat('2026-09-29T13:05:00-07:00').timestamp())
CASE_NAMES = ('sep22-meta-surge', 'sep10-11-diversion', 'sep15-invalid-order-ids')


def intent(detector: str, action: str = 'initial') -> "Intent":
    return {
        'detector': detector, 'action': action, 'severity': 'P2', 'time': TICK,
        'incident_id': 'strict-007', 'mode': 'strict',
        'values': {'state': 'alert', 'direction': 'collapse' if detector == 'traffic' else 'low',
                   'cohort': 500, 'converted': 10, 'p0': 0.05, 'visitors': 50,
                   'expected': 200, 'ratio': 0.25, 'cart_people_60m': 25, 'orders_60m': 0,
                   'capture': 0.5, 'orders_3h': 20, 'matched_orders_3h': 10,
                   'reasons': ['capture_below_floor']},
        'incident_start': TICK - 3600,
        'previous': {'reasons': ['capture_below_floor', 'source_unavailable']},
    }


def live_inputs() -> list[tuple[str, "Intent"]]:
    entries = [(detector + '/' + action, intent(detector, action))
               for detector in ('cvr', 'traffic', 'order_outage', 'measurement')
               for action in ('initial', 'thread_update', 'attach', 'escalation', 'recovery')]
    previous = intent('traffic')
    previous['context'] = {'traffic_previous': {'time': TICK - 3600, 'visitors': 60,
                                               'expected': 200, 'direction': 'collapse', 'ratio': 0.3}}
    entries.append(('traffic/previous', previous))
    nullable = intent('traffic')
    nullable['context'] = {'traffic_previous': {'time': None}}
    entries.append(('traffic/previous-null-time', nullable))
    for reason in ('source_unavailable', 'degraded_linkage', 'pageview_loss_availability_check'):
        measurement = intent('measurement')
        measurement['values']['reasons'] = [reason]
        measurement['context'] = {'health': {'buyers_3h': 20, 'linked_buyers_3h': 10,
                                           'pageviews_30m': 10}, 'measurement': {'state': 'held'}}
        entries.append(('measurement/' + reason, measurement))
    for detector in ('cvr', 'traffic', 'order_outage', 'measurement'):
        sensitive = intent(detector)
        sensitive['incident_id'] = 'incident a@example.test'
        source: "RedactionSource" = {
            'email': 'a@example.test', 'ip': '192.0.2.1', 'token': 'synthetic',
            'note': 'a@example.test 192.0.2.1 2001:db8::1 token=synthetic sk-synthetic',
            'url': 'https://name:pass@example.test/path?q=private#fragment',
            'a@example.test': 'first', 'b@example.test': 'second',
            'nested': [{'customer_id': 123, 'detail': 'phx_synthetic'}, ['192.0.2.2']],
        }
        sensitive['context'] = {
            'health': None,
            'source': source,
            'diagnostics': {'note': 'authorization=Bearer synthetic', 'events': ['private']},
        }
        values: "RedactionValues" = {**sensitive['values'],
                                     'note': 'email=a@example.test ip=192.0.2.3 token=synthetic'}
        sensitive['values'] = values
        entries.append((detector + '/redaction', sensitive))
    return entries


def packet_json() -> str:
    outputs: dict[str, object] = {'live/' + name: packet.live(entry) for name, entry in live_inputs()}
    outputs.update(('build/' + name, packet.build(name)) for name in CASE_NAMES)
    return json.dumps(outputs, ensure_ascii=False, indent=2) + '\n'


class PacketParityTests(unittest.TestCase):
    def test_offline_history_limitation_does_not_require_fixture_access(self) -> None:
        limitations = ' '.join(packet.live(intent('cvr'))['limitations'])
        self.assertIn('offline cases use reconstructed monitor history or a production run_log export', limitations)
        self.assertNotIn('inspect fixture', limitations)

    def test_exact_json_preserves_values_redaction_and_every_nested_key_order(self) -> None:
        self.assertEqual(packet_json(), SNAPSHOT.read_text())

    def test_snapshot_covers_every_replay_case(self) -> None:
        data = loads((packet.PACKAGE / 'cases.json').read_text())
        if not is_object(data):
            self.fail('cases.json must be an object')
        replay_cases = tuple(name for name, config in data.items()
                             if is_object(config) and 'intent_file' not in config)
        self.assertEqual(replay_cases, CASE_NAMES)

    def test_live_rejects_previously_successful_malformed_packet_fields(self) -> None:
        entry = intent('measurement')
        malformed: list[tuple[str, object]] = [
            ('action', False), ('severity', 7), ('incident_id', None), ('mode', False),
            ('values', MappingProxyType(entry['values'])), ('context', MappingProxyType({})),
        ]
        for field, value in malformed:
            with self.subTest(field=field), patch.dict(entry, {field: value}):
                with self.assertRaises(ValueError) as caught:
                    _ = packet.live(entry)
                self.assertIs(type(caught.exception), ValueError)
                self.assertEqual(str(caught.exception), 'malformed investigator packet: ' + field)

    def test_build_rejects_previously_successful_malformed_case_fields(self) -> None:
        data = loads((packet.PACKAGE / 'cases.json').read_text())
        if not is_object(data):
            self.fail('cases.json must be an object')
        config = data[CASE_NAMES[0]]
        if not is_object(config):
            self.fail('case config must be an object')
        valid_window = {'start': 'a', 'end': 'b'}
        malformed: list[tuple[dict[str, object], str]] = [
            ({'windows': None, 'limitations': None}, 'windows'),
            ({'limitations': None}, 'limitations'),
            ({'limitations': ['valid', 7]}, 'limitations'),
            ({'limitations': ('valid',)}, 'limitations'),
            ({'mode': False}, 'mode'),
            ({'windows': {}}, 'windows.default'),
            ({'windows': {'default': {'end': 'b'}}}, 'windows.default.start'),
            ({'windows': {'default': {'start': 'a', 'end': False}}}, 'windows.default.end'),
        ]
        for name in ('previous', 'capture_linkage', 'pageviews', 'ingestion', 'series', 'monitor'):
            malformed.append(({'windows': {'default': valid_window, name: None}}, 'windows.' + name))
            malformed.append(({'windows': {'default': valid_window, name: {'start': 7, 'end': 'b'}}},
                              'windows.' + name + '.start'))
        for changes, field in malformed:
            with self.subTest(changes=changes), patch.object(packet, 'cases', return_value={
                    CASE_NAMES[0]: {**config, **changes}}):
                with self.assertRaises(ValueError) as caught:
                    _ = packet.build(CASE_NAMES[0])
                self.assertIs(type(caught.exception), ValueError)
                self.assertEqual(str(caught.exception), 'malformed investigator packet: ' + field)

    def test_packet_guard_checks_required_fields_and_dictionary_keys(self) -> None:
        original: dict[str, object] = dict(packet.live(intent('measurement')))
        for field in ('detector', 'action', 'severity', 'time', 'incident_id', 'mode', 'alert_text',
                      'values', 'context', 'windows', 'limitations'):
            missing = dict(original)
            del missing[field]
            malformed = dict(original)
            malformed[field] = None
            with self.subTest(field=field):
                self.assertFalse(packet.is_packet(missing))
                self.assertFalse(packet.is_packet(malformed))
        malformed_packets: list[object] = [None, [], MappingProxyType(original), {**original, 7: 'non-string key'}]
        for value in malformed_packets:
            with self.subTest(value=value):
                self.assertFalse(packet.is_packet(value))
        for field in ('values', 'context'):
            with self.subTest(field=field):
                self.assertFalse(packet.is_packet({**original, field: {7: 'non-string key'}}))

    def test_packet_guard_checks_optional_fields_without_restricting_extra_data(self) -> None:
        original: dict[str, object] = dict(packet.live(intent('measurement')))
        malformed: list[dict[str, object]] = [
            {'case': None}, {'replay_source': 7}, {'preflight_evidence': None},
            {'preflight_evidence': [{}, None]}, {'preflight_evidence': [{7: 'non-string key'}]},
        ]
        for changes in malformed:
            with self.subTest(changes=changes):
                self.assertFalse(packet.is_packet({**original, **changes}))
        extras: dict[str, object] = {
            **original, 'case': '', 'replay_source': '', 'preflight_evidence': [{}, {'extra': object()}],
            'values': {'arbitrary': object()}, 'context': {'arbitrary': object()},
            'windows': {'default': {'end': '', 'start': '', 'extra': object()}, 'extra': object()},
            'limitations': [], 'extra': object(),
        }
        before = dict(extras)
        self.assertTrue(packet.is_packet(extras))
        self.assertEqual(extras, before)

    def test_live_existing_errors_keep_exact_class_and_message(self) -> None:
        unsupported = intent('watchdog')
        invalid_time = intent('measurement')
        invalid_time['time'] = float('nan')
        invalid_previous = intent('traffic')
        invalid_previous['context'] = {'traffic_previous': {'time': float('inf')}}
        invalid_key = intent('measurement')
        invalid_key_values: "RedactionValues" = {**invalid_key['values'], 'nested': {1: 'non-string key'}}
        invalid_key['values'] = invalid_key_values
        invalid_url = intent('measurement')
        invalid_url_values: "RedactionValues" = {**invalid_url['values'], 'note': 'https://[broken/path'}
        invalid_url['values'] = invalid_url_values
        cases: list[tuple["Intent", type[Exception], str]] = [
            (unsupported, ValueError, 'unsupported investigator detector'),
            (invalid_time, ValueError, 'Invalid value NaN (not a number)'),
            (invalid_previous, OverflowError, 'timestamp out of range for platform time_t'),
            (invalid_key, AttributeError, "'int' object has no attribute 'lower'"),
            (invalid_url, ValueError, 'Invalid IPv6 URL'),
        ]
        for entry, error, message in cases:
            with self.subTest(error=message), self.assertRaises(error) as caught:
                _ = packet.live(entry)
            self.assertIs(type(caught.exception), error)
            self.assertEqual(str(caught.exception), message)

    def test_build_existing_config_errors_keep_exact_class_and_message(self) -> None:
        cases: list[tuple[str, type[Exception], str]] = [
            ('{', json.JSONDecodeError, 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'),
            ('null', TypeError, "'NoneType' object is not subscriptable"),
            ('[]', TypeError, 'list indices must be integers or slices, not str'),
            ('{}', KeyError, "'synthetic'"),
            ('{"synthetic":{}}', KeyError, "'replay_file'"),
            ('{"synthetic":{"replay_file":"missing.tsv"}}', FileNotFoundError,
             'replay file missing.tsv does not exist and the case has no fallback_replay_file'),
        ]
        for raw, error, message in cases:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _ = (root / 'cases.json').write_text(raw)
                with patch.object(packet, 'PACKAGE', root), patch.object(packet, 'ROOT', root):
                    with self.assertRaises(error) as caught:
                        _ = packet.build('synthetic')
                self.assertIs(type(caught.exception), error)
                self.assertEqual(str(caught.exception), message)
