"""Native JSON/redaction contracts captured before the remaining investigator edits."""
from collections.abc import Callable
import csv
from datetime import datetime
import json
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from investigator import packet
from investigator.privacy import redact
from investigator.store import stored_answer, stored_execution_log, stored_transport_meta
from test_investigator_runtime_parity import FixedStore
from investigator.store import Investigations

if TYPE_CHECKING:
    from investigator.store import InvestigationRow


class InvestigatorRestParityTests(unittest.TestCase):
    def test_replay_json_failures_and_lenient_dictionary_update(self) -> None:
        stamp = '2026-09-22T13:05:00-07:00'
        values = '{"state":"alert","direction":"low","cohort":500,"converted":10,"p0":0.05}'
        cases: tuple[tuple[str, str, str, type[Exception] | None, str], ...] = (
            ('cvr', 'current', '{', json.JSONDecodeError,
             'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'),
            ('cvr', 'current', 'null', AttributeError, "'NoneType' object has no attribute 'get'"),
            ('cvr', 'current', '[]', AttributeError, "'list' object has no attribute 'get'"),
            ('cvr', 'current', '7', AttributeError, "'int' object has no attribute 'get'"),
            ('cvr', 'current', '"text"', AttributeError, "'str' object has no attribute 'get'"),
            ('cvr', 'full', 'null', TypeError, "'NoneType' object is not iterable"),
            ('cvr', 'full', '7', TypeError, "'int' object is not iterable"),
            ('cvr', 'full', '[["broken"]]', ValueError,
             'dictionary update sequence element #0 has length 1; 2 is required'),
            ('cvr', 'full', '[["cohort",600],["extra",true]]', None, ''),
            ('traffic', 'previous', 'null', TypeError, "'NoneType' object is not a mapping"),
            ('traffic', 'previous', '[]', TypeError, "'list' object is not a mapping"),
            ('traffic', 'previous', '7', TypeError, "'int' object is not a mapping"),
        )
        with tempfile.TemporaryDirectory() as directory, patch.object(packet, 'ROOT', Path(directory)):
            root = Path(directory)
            def write_tsv(relative: str, rows: list[dict[str, str]]) -> None:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('w') as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter='\t')
                    writer.writeheader()
                    writer.writerows(rows)
            write_tsv('replay/data/health-2026-09-22-delay0.tsv',
                      [{'tick': str(int(datetime.fromisoformat(stamp).timestamp()))}])
            write_tsv('replay/output/strict-checks.tsv',
                      [{'time': stamp, 'detector': 'measurement', 'values_json': '{}'}])
            for detector, field, raw, error_type, message in cases:
                current = {'time': stamp, 'detector': detector, 'action': 'initial',
                           'incident_id': 'x', 'severity': 'P2',
                           'values_json': raw if field == 'current' else values}
                write_tsv('life.tsv', [current, {**current, 'detector': 'traffic',
                                               'action': 'attach', 'values_json': '{}'}])
                write_tsv('checks.tsv', [
                    {**current, 'values_json': raw if field == 'full' else '{}'},
                    {**current, 'time': '2026-09-22T12:05:00-07:00', 'detector': 'traffic',
                     'values_json': raw if field == 'previous' else '{}'},
                ])
                config: dict[str, object] = {
                    'replay_file': 'life.tsv', 'checks_file': 'checks.tsv', 'time': stamp,
                    'detector': detector, 'action': 'initial', 'incident_id': 'x', 'mode': 'strict',
                    'windows': {'default': {'start': 'a', 'end': 'b'}},
                }
                with self.subTest(detector=detector, field=field, raw=raw), \
                        patch.object(packet, 'cases', return_value={'x': config}):
                    if error_type is None:
                        result = packet.build('x')
                        self.assertEqual(result['values'], {'state': 'alert', 'direction': 'low',
                                         'cohort': 600, 'converted': 10, 'p0': 0.05, 'extra': True})
                    else:
                        with self.assertRaises(error_type) as caught:
                            _ = packet.build('x')
                        self.assertIs(type(caught.exception), error_type)
                        self.assertEqual(str(caught.exception), message)

    def test_redaction_container_order_collisions_and_passthrough(self) -> None:
        value: dict[str, object] = {
            'Name': 'a@example.test',
            'nested': [{'TOKEN': 'synthetic', 'good': 'ok'}, '192.0.2.1'],
            'a@example.test': 'first', 'b@example.test': 'second',
            'url': 'https://name:pass@example.test/path?q=private#fragment',
        }
        self.assertEqual(json.dumps(redact(value)),
                         '{"Name": "[redacted]", "nested": [{"good": "ok"}, "[redacted]"], ' +
                         '"[redacted]": "second", "url": "https://example.test/path"}')
        unchanged = ('a@example.test',)
        self.assertIs(redact(unchanged), unchanged)
        self.assertEqual(value['a@example.test'], 'first')

    def test_nonstring_redaction_keys_keep_native_exceptions(self) -> None:
        cases: tuple[tuple[dict[object, object], type[Exception], str], ...] = (
            ({1: 'a'}, AttributeError, "'int' object has no attribute 'lower'"),
            ({None: 'a'}, AttributeError, "'NoneType' object has no attribute 'lower'"),
            ({b'a': 'b'}, TypeError, 'cannot use a string pattern on a bytes-like object'),
            ({'email': 'skip', 1: 'b'}, AttributeError, "'int' object has no attribute 'lower'"),
        )
        for value, error_type, message in cases:
            with self.subTest(value=value), self.assertRaises(error_type) as caught:
                _ = redact(value)
            self.assertIs(type(caught.exception), error_type)
            self.assertEqual(str(caught.exception), message)

    def test_cases_keep_unchecked_json_and_rubric_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(packet, 'PACKAGE', Path(directory)):
            path = Path(directory) / 'cases.json'
            cases: tuple[tuple[str, object], ...] = (
                ('null', None), ('[]', []), ('7', 7), ('{"x":{"extra":true}}', {'x': {'extra': True}}),
            )
            for raw, expected in cases:
                _ = path.write_text(raw)
                self.assertEqual(packet.cases(), expected)
            _ = path.write_text('{"x":{"rubric":{"must_call":[{"args":null}]}}}')
            with self.assertRaises(ValueError) as caught:
                _ = packet.cases()
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), 'cases.json case \'x\': must_call requirement ' +
                             '{"args": null} has args of type NoneType; args must be a JSON object')
            _ = path.write_text('{')
            with self.assertRaises(json.JSONDecodeError) as malformed:
                _ = packet.cases()
            self.assertEqual(str(malformed.exception),
                             'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)')

    def test_build_keeps_config_read_failures(self) -> None:
        cases: tuple[tuple[object, type[Exception], str], ...] = (
            (None, TypeError, "'NoneType' object is not subscriptable"),
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ({}, KeyError, "'replay_file'"),
            ({'replay_file': None}, TypeError, "unsupported operand type(s) for /: 'PosixPath' and 'NoneType'"),
            ({'replay_file': 7}, TypeError, "unsupported operand type(s) for /: 'PosixPath' and 'int'"),
            ({'replay_file': 'missing'}, FileNotFoundError,
             'replay file missing does not exist and the case has no fallback_replay_file'),
            ({'replay_file': 'missing', 'fallback_replay_file': None}, TypeError,
             "unsupported operand type(s) for /: 'PosixPath' and 'NoneType'"),
        )
        for config, error_type, message in cases:
            with self.subTest(config=config), patch.object(packet, 'cases', return_value={'x': config}):
                with self.assertRaises(error_type) as caught:
                    _ = packet.build('x')
                self.assertIs(type(caught.exception), error_type)
                self.assertEqual(str(caught.exception), message)

    def test_nullable_stored_json_keeps_exact_exceptions_and_scalar_results(self) -> None:
        store = FixedStore()
        self.addCleanup(store.close)
        repo = Investigations(store)
        repo.migrate()
        _ = store.sql('INSERT INTO investigations ' +
                      '(incident_id,parent_ts,detector,payload,status,created_at,updated_at) ' +
                      "VALUES ('x','1.0','measurement','{}','ready',1,1)")
        row = repo.get('x')
        if row is None:
            self.fail('synthetic row disappeared')
        readers: tuple[Callable[["InvestigationRow"], object], ...] = (
            stored_answer, stored_execution_log, stored_transport_meta,
        )
        for raw, expected_type, message in (
                (None, TypeError, 'the JSON object must be str, bytes or bytearray, not NoneType'),
                ('{', json.JSONDecodeError, 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)')):
            row['answer'] = row['execution_log'] = row['transport_meta'] = raw
            for read in readers:
                with self.subTest(read=read.__name__, raw=raw), self.assertRaises(expected_type) as caught:
                    _ = read(row)
                self.assertIs(type(caught.exception), expected_type)
                self.assertEqual(str(caught.exception), message)
        row['answer'] = row['execution_log'] = row['transport_meta'] = '[true, NaN, {"extra": 1}]'
        for read in readers:
            self.assertEqual(json.dumps(read(row)), '[true, NaN, {"extra": 1}]')
