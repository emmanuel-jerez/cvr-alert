"""Behavior snapshots captured before the match-rate typing follow-up."""
import json
import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest.mock import patch

from monitor.core.detectors import Adopted
from replay import match_rate_bound as bound

if TYPE_CHECKING:
    from replay.records import CaptureCheck, CaptureInput, ReplayData


def capture(tick: int, score: float | None) -> "CaptureCheck":
    return {'tick': tick, 'time': str(tick), 'orders': 20, 'matched': 9,
            'ratio': .45, 'bound': score, 'available': True, 'fires': True,
            'severity': 'P1', 'score': score}


def empty_history(delay: int = 0) -> "ReplayData":
    _ = delay
    return {'health': {}, 'hourly': {}, 'ingestion': {}, 'diagnostics': {}}


class MatchRateParityTests(unittest.TestCase):
    def check_error(self, action: Callable[..., object], kind: type[Exception], message: str,
                    *args: object) -> None:
        with self.assertRaises(kind) as caught:
            _ = action(*args)
        self.assertIs(type(caught.exception), kind)
        self.assertEqual(str(caught.exception), message)

    def test_capture_missing_keys_and_numeric_edges(self) -> None:
        cases: list[tuple[dict[str, object], str]] = [
            ({}, 'orders_3h'), ({'orders_3h': 1}, 'matched_orders_3h'),
            ({'orders_3h': 1, 'matched_orders_3h': 0}, 'capture_state')]
        for row, key in cases:
            self.check_error(bound.evaluate_capture, KeyError, repr(key), row, Adopted())
        rows: "list[CaptureInput]" = [
            {'tick': 0, 'orders_3h': None, 'matched_orders_3h': 1, 'capture_state': 'available'},
            {'tick': 0, 'orders_3h': -1, 'matched_orders_3h': 0, 'capture_state': 'available'},
            {'tick': 0, 'orders_3h': True, 'matched_orders_3h': False, 'capture_state': 'available'}]
        expected = [
            (False, False, None, None), (True, False, None, None),
            (True, True, 0.0, 0.6215524967746473)]
        for row, values in zip(rows, expected):
            result = bound.evaluate_capture(row, Adopted())
            self.assertEqual(tuple(result[k] for k in ('available', 'fires', 'ratio', 'bound')), values)
        invalid: "CaptureInput" = {'tick': 0, 'orders_3h': 1, 'matched_orders_3h': 2, 'capture_state': 'available'}
        self.check_error(lambda: bound.evaluate_capture(invalid, Adopted()), ValueError,
                         'require 0 <= matched <= orders')

    def test_episode_empty_nullable_scores_ties_and_gaps(self) -> None:
        self.check_error(lambda: bound.summarize([]), IndexError, 'list index out of range')
        first, tie = capture(0, .4), capture(300, .4)
        summary = bound.summarize([first, tie, capture(900, .3)])
        self.assertEqual(summary['episode_count'], 2)
        self.assertIs(summary['episodes'][0]['peak'], first)
        self.assertIs(bound.summarize([capture(0, None)])['episodes'][0]['peak']['score'], None)
        self.check_error(lambda: bound.summarize([capture(0, None), capture(300, .4)]),
                         TypeError, "'<' not supported between instances of 'float' and 'NoneType'")

    def test_saved_export_failures_before_capture_evaluation(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not subscriptable"),
            ({}, KeyError, "'truncated'"),
            ({'truncated': True}, ValueError, 'incomplete saved history'),
            ({'truncated': False}, KeyError, "'row_count'"),
            ({'truncated': False, 'row_count': 0}, KeyError, "'rows'"),
            ({'truncated': False, 'row_count': 1, 'rows': []}, ValueError, 'incomplete saved history'),
            ({'truncated': False, 'row_count': 0, 'rows': None}, TypeError,
             "object of type 'NoneType' has no len()"),
            ({'truncated': False, 'row_count': 1, 'rows': [{}]}, KeyError, "'namespace'"),
            ({'truncated': False, 'row_count': 1, 'rows': [{'namespace': 'live:strict'}]}, KeyError, "'tick'"),
            ({'truncated': False, 'row_count': 2, 'rows': [
                {'namespace': 'live:strict', 'tick': 0}, {'namespace': 'live:strict', 'tick': 0}]},
             ValueError, 'duplicate tick: live:strict')]
        for export, kind, message in cases:
            with self.subTest(export=export), patch.object(bound, 'load_data', empty_history), \
                    patch.object(bound, 'VARIANTS', dict[str, Adopted]()), \
                    patch.object(bound.LIVE.__class__, 'read_text', return_value=json.dumps(export)):
                self.check_error(bound.build_report, kind, message)

    def test_saved_export_read_order_and_short_circuit(self) -> None:
        calls: list[str] = []

        def read_bytes(path: Path) -> bytes:
            self.assertEqual(path, bound.LIVE)
            calls.append('bytes')
            return b'saved export'

        def history(delay: int = 0) -> "ReplayData":
            calls.append(f'history:{delay}')
            return empty_history(delay)

        def read_text(path: Path) -> str:
            self.assertEqual(path, bound.LIVE)
            calls.append('text')
            return '{"truncated":true}'

        with patch.object(bound, 'load_data', history), \
                patch.object(bound, 'VARIANTS', dict[str, Adopted]()), \
                patch.object(Path, 'read_bytes', read_bytes), \
                patch.object(Path, 'read_text', read_text):
            self.check_error(bound.build_report, ValueError, 'incomplete saved history')
        self.assertEqual(calls, ['bytes', 'history:0', 'history:5', 'history:15', 'text'])

    def test_main_writes_saved_json_tsv_and_narrative_bytes(self) -> None:
        report = bound.build_report()
        saved = bound.ROOT
        with TemporaryDirectory(prefix='cvr-mrb-parity-') as directory:
            root = Path(directory)
            with patch.object(bound, 'ROOT', root), patch.object(bound, 'build_report', return_value=report), \
                    redirect_stdout(io.StringIO()):
                bound.main()
            for name in ('match-rate-bound-summary.json', 'match-rate-bound-episodes.tsv'):
                self.assertEqual((root / 'output' / name).read_bytes(), (saved / 'output' / name).read_bytes())
            self.assertEqual((root / 'match-rate-bound-report.md').read_bytes(),
                             (saved / 'match-rate-bound-report.md').read_bytes())

    def test_markdown_nullable_defect_and_samples_keep_native_failures(self) -> None:
        report = bound.build_report()
        report['defect']['historical-delay0']['upper95-floor70']['first'] = None
        self.check_error(lambda: bound.markdown(report), TypeError, "'NoneType' object is not subscriptable")


if __name__ == '__main__':
    _ = unittest.main()
