"""Byte-preserving storage, Slack rendering and legacy checkpoint compatibility."""
from typing import TYPE_CHECKING, ClassVar, override
from monitor.decode import loads
import unittest

from monitor.core.detectors import Calibration, Measurement
from monitor.core.incidents import Incidents
from monitor.dryrun import NAMES
from golden_support import (GOLDEN, NORMALIZED_FIELDS, FIXED_CLOCK_FIELDS, capture_dryruns,
                           capture_extra_store, capture_investigations, capture_scripted,
                           continue_checkpoint, golden_json, assert_golden, capture_with_sql,
                           object_value, array_value, checkpoint_value)
from golden_support import assert_clean_separators


if TYPE_CHECKING:
    from golden_support import DryrunCapture, SQLCapture
    from monitor.narrowing import JSON


class PersistedGoldenTests(unittest.TestCase):
    actual: ClassVar["DryrunCapture"]
    sql: ClassVar["SQLCapture"]
    expected: ClassVar["JSON"]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        # Capture once and compare with the independently regenerated golden.
        # Share these expensive runs across every case in the class.
        cls.actual, cls.sql = capture_with_sql(capture_dryruns)
        cls.expected = golden_json('dryruns.json')

    def test_every_dryrun_matches_persisted_bytes(self) -> None:
        self.assertEqual(NORMALIZED_FIELDS, ())
        assert_golden(self, self.sql, object_value(golden_json('executed-sql.json'))['dryruns'])
        self.assertEqual(set(self.actual['cases']), set(NAMES))
        assert_golden(self, self.actual, self.expected, 'storage/Slack contract changed')


class AdditionalGoldenTests(unittest.TestCase):
    def test_aggregate_cache_and_live_outbox_rows(self) -> None:
        actual, sql = capture_with_sql(capture_extra_store)
        assert_golden(self, actual, golden_json('extra-store.json'))
        assert_golden(self, sql, object_value(golden_json('executed-sql.json'))['extra-store'])
        self.assertEqual(len(array_value(object_value(actual['aggregate_cache'])['rows'])), 2)
        self.assertEqual(object_value(array_value(object_value(actual['notifications'])['rows'])[0])['status'], 'sent')

    def test_investigator_runtime_persisted_json_and_delivery(self) -> None:
        actual, sql = capture_with_sql(capture_investigations)
        assert_golden(self, actual, golden_json('investigations.json'))
        assert_golden(self, sql, object_value(golden_json('executed-sql.json'))['investigations'])
        self.assertEqual(object_value(array_value(object_value(actual['investigations'])['rows'])[0])['status'], 'sent')
        self.assertEqual(len(actual['messages']), 1)

    def test_scripted_answer_execution_and_reply_files(self) -> None:
        self.assertEqual(FIXED_CLOCK_FIELDS, ('transport_meta.checked_at', 'execution_log[*].duration_ms'))
        actual = capture_scripted()
        for name, text in actual.items():
            with self.subTest(file=name):
                self.assertEqual(text, (GOLDEN / 'scripted' / name).read_text())

    def test_legacy_checkpoints_load_and_continue_with_golden_behavior(self) -> None:
        for ref in ('4c613e5-parent', 'cd488be-parent'):
            with self.subTest(ref=ref):
                fixture = object_value(golden_json('legacy-' + ref + '.json'))
                row = checkpoint_value(fixture['checkpoint']); state = object_value(loads(row['state']))
                for key, cls in (('measurement', Measurement), ('calibration', Calibration), ('incidents', Incidents)):
                    self.assertIsInstance(cls.from_state(state[key]), cls)
                self.assertNotIn('source_only_hold', object_value(object_value(state['measurement'])['data']))
                if ref == '4c613e5-parent':
                    self.assertNotIn('source_failure_tick', object_value(object_value(state['measurement'])['data']))
                    self.assertNotIn('source_failure_checks', object_value(object_value(state['measurement'])['data']))
                actual, sql = capture_with_sql(lambda:continue_checkpoint(row))
                assert_golden(self, actual, golden_json('continued-' + ref + '.json'))
                assert_golden(self, sql, object_value(golden_json('executed-sql.json'))['continued-' + ref])


class GoldenComparisonTests(unittest.TestCase):
    def test_saved_copy_has_no_period_before_a_separator(self) -> None:
        with self.assertRaises(AssertionError):
            assert_clean_separators(self,r'{"text":"Check. \u00b7 Next"}')
        for directory in (GOLDEN,GOLDEN.parent/'fixtures'):
            for path in directory.rglob('*'):
                if path.suffix not in ('.json','.jsonl','.txt'):continue
                with self.subTest(path=path):
                    raw=path.read_text()
                    if path.suffix=='.json':assert_clean_separators(self,loads(raw))
                    elif path.suffix=='.jsonl':
                        for line in raw.splitlines():assert_clean_separators(self,loads(line))
                    else:assert_clean_separators(self,raw)

    def test_capture_comparison_rejects_numeric_type_and_key_order_changes(self) -> None:
        expected = {'count': 1, 'state': 'ok'}
        for actual in ({'count': 1.0, 'state': 'ok'}, {'state': 'ok', 'count': 1},
                       {'count': True, 'state': 'ok'}):
            with self.subTest(actual=actual):
                # Ordinary Python equality misses all three regressions.
                self.assertEqual(actual, expected)
                with self.assertRaises(AssertionError):assert_golden(self, actual, expected)
        assert_golden(self, dict(expected), expected)
