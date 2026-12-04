"""Entry diagnostics stay bounded, aggregate-only and explicit about scope."""
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing, redirect_stdout
import io
from unittest.mock import patch
from typing import TYPE_CHECKING
import unittest
import re
import sqlite3

from investigator.prompt import SYSTEM
from investigator.live import PAGE, entry_page_label
from investigator import packet, record
from investigator.tools import FixtureToolbox

from investigator.tools import LiveToolbox, catalogue
from monitor.offline import no_network
from test_investigator_live_parity import capture
from test_investigator_tools import OfflineTests

if TYPE_CHECKING:
    from investigator.packet import Window
    from monitor.narrowing import JSON


COLUMNS = ['entry_page', 'all_monitored', 'any_monitored', 'current_people', 'current_reached_monitored', 'current_buyers',
           'day_ago_people', 'day_ago_reached_monitored', 'day_ago_buyers',
           'week_ago_people', 'week_ago_reached_monitored', 'week_ago_buyers']
WINDOW: "Window" = {'start': '2026-10-15T14:00:00-07:00', 'end': '2026-10-15T17:00:00-07:00'}


class CountIf:
    def __init__(self) -> None:
        self.value: int = 0

    def step(self, value: object) -> None:
        if value:
            self.value += 1

    def finalize(self) -> int:
        return self.value


def label_aggregates(sql: str, entries: list[tuple[str, str, int, int]]) -> list[tuple[object, ...]]:
    """Execute the emitted label stages over synthetic per-person aggregates.

    SQLite supplies GROUP BY and window ranking; only HogQL's conditional
    count and regex functions need local equivalents. No event scan is run.
    """
    def matches(value: str, pattern: str) -> bool:
        return re.search(pattern, value) is not None

    tail = sql.split('), paths AS (', 1)[1]
    query = re.sub(r'\bif\(', 'iif(', 'WITH paths AS (' + tail)
    with closing(sqlite3.connect(':memory:')) as connection:
        connection.create_aggregate('countIf', 1, CountIf)
        connection.create_function('match', 2, matches)
        _ = connection.execute('CREATE TABLE per_person (window TEXT, entry_path TEXT, '
                               + 'entry_is_monitored INTEGER, entry_at INTEGER, last_monitored INTEGER, last_purchase INTEGER)')
        _ = connection.executemany('INSERT INTO per_person VALUES (?, ?, ?, 1, ?, 0)',
                                  [(window, path, monitored, monitored) for window, path, people, monitored in entries
                                   for _ in range(people)])
        return connection.execute(query).fetchall()


class EntryPageTests(OfflineTests):
    def test_monitored_flag_uses_entry_url_and_preserves_mixed_matches(self) -> None:
        _, sql = self.read([])
        self.assertIn(f'argMinIf(if({PAGE}, 1, 0), tuple(timestamp, uuid),', sql)
        aggregated = label_aggregates(sql, [('current', '/eg41-bof', 5, 1),
                                           ('current', '/eg41-bof', 5, 0),
                                           ('current', '/eg41-bof-gifts', 5, 0),
                                           ('current', '/eg41-redesign', 5, 1)])
        result, _ = self.read([[str(row[0]), *[int(str(value)) for value in row[1:]]] for row in aggregated])
        rows = self.rows(result['rows'])
        self.assertIsNone(rows[0]['monitored'])
        self.assertIs(rows[1]['monitored'], False)
        self.assertIs(rows[2]['monitored'], True)
        self.assertEqual(self.mapping(self.mapping(rows[1]['windows'])['current'])['reached_monitored'], 0)

    def test_sql_folds_uuid_and_rare_tokens_before_returning_labels(self) -> None:
        _, sql = self.read([])
        rows = label_aggregates(sql, [
            ('current', '/a1b2c3d4-e5f6-a1b2-c3d4-e5f6a1b2c3d4', 50, 0),
            ('current', '/x7k2m9p4q1w8z3v6n5b0', 1, 0),
            ('current', '/r-9fk2qz7m3x', 1, 0),
            ('current', '/small-page', 4, 0),
            ('current', '/four-each', 4, 0), ('day_ago', '/four-each', 4, 0), ('week_ago', '/four-each', 4, 0),
            ('current', '/just-five', 5, 0),
            ('current', '/previous-five', 1, 0), ('day_ago', '/previous-five', 5, 0),
            ('current', '/week-five', 1, 0), ('week_ago', '/week-five', 5, 0),
        ])
        self.assertEqual({row[0] for row in rows}, {'(other path)', '/just-five', '/previous-five', '/week-five'})
        hidden = next(row for row in rows if row[0] == '(other path)')
        self.assertEqual((hidden[3], hidden[6], hidden[9]), (60, 4, 4))
        self.assertEqual(entry_page_label('/a1b2c3d4-e5f6-a1b2-c3d4-e5f6a1b2c3d4'), '(other path)')

    def test_rare_provider_labels_are_also_folded_and_combined(self) -> None:
        result, _ = self.read([
            ['/x7k2m9p4q1w8z3v6n5b0', 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0],
            ['/r-9fk2qz7m3x', 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0],
            ['/small-page', 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0],
            ['/previous-five', 0, 0, 4, 0, 0, 5, 0, 0, 0, 0, 0],
            ['/week-five', 0, 0, 4, 0, 0, 0, 0, 0, 5, 0, 0],
        ])
        rows = self.rows(result['rows'])
        self.assertEqual([row['entry_page'] for row in rows], ['(other path)', '/previous-five', '/week-five'])
        self.assertEqual(self.mapping(self.mapping(rows[0]['windows'])['current'])['people'], 6)
        self.assertNotIn('x7k2m9p4q1w8z3v6n5b0', str(result))
        self.assertNotIn('r-9fk2qz7m3x', str(result))

    def test_sql_remainder_can_outrank_individual_top_ten_pages(self) -> None:
        _, sql = self.read([])
        entries = [('current', f'/main-{index}', 100, 0) for index in range(10)]
        entries.extend(('current', f'/extra-{index}', 20, 0) for index in range(11))
        rows = label_aggregates(sql, entries)
        self.assertEqual(len(rows), 11)
        self.assertEqual(rows[0][0], '(other entry pages)')
        self.assertEqual(rows[0][3], 220)
        self.assertEqual(sum(int(str(row[3])) for row in rows), 1220)

    def test_scope_explains_empty_or_longer_comparisons_at_dst(self) -> None:
        cases: tuple[tuple["Window", int], ...] = (
            ({'start': '2026-03-09T02:00:00-07:00', 'end': '2026-03-09T03:00:00-07:00'}, 0),
            ({'start': '2026-11-02T01:00:00-08:00', 'end': '2026-11-02T02:00:00-08:00'}, 7200),
            ({'start': '2026-11-01T01:00:00-07:00', 'end': '2026-11-01T01:00:00-08:00'}, 0),
            ({'start': '2026-03-08T01:00:00-08:00', 'end': '2026-03-08T03:00:00-07:00'}, 7200),
        )
        for window, elapsed in cases:
            with self.subTest(window=window):
                result, _ = self.read([], window=window)
                previous = self.mapping(self.mapping(result['windows'])['day_ago'])
                actual = datetime.fromisoformat(self.text(previous['end'])).timestamp() - datetime.fromisoformat(self.text(previous['start'])).timestamp()
                self.assertEqual(actual, elapsed)
                self.assertIn('current or a comparison window covers a clock-change hour', self.text(result['scope']))
                self.assertIn('one can be empty or twice as long as the other', self.text(result['scope']))

    def test_entry_window_is_limited_to_24_elapsed_hours(self) -> None:
        window: "Window" = {'start': '2026-10-14T17:00:00-07:00', 'end': WINDOW['end']}
        _ = self.read([], window=window)
        window['start'] = '2026-10-14T16:59:59-07:00'
        result = capture('posthog_entry_pages', {'window': window}, [])
        self.assertEqual(result, {'error_class': 'ReadFailure',
                                 'message': 'entry-page window exceeds 24 hours', 'requests': []})
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'))
        error = box.call('posthog_entry_pages', {'window': window})
        self.assertEqual(error['status'], 'error')
        self.assertEqual(error['error_code'], 'entry_pages_window')

    def read(self, rows: "list[JSON]", window: "Window" = WINDOW,
             packet: Mapping[str, object] | None = None) -> tuple[dict[str, object], str]:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = url, headers, form
            query = self.mapping(self.mapping(body)['query'])
            queries.append(self.text(query['query']))
            return {'columns': [column for column in COLUMNS], 'results': rows}
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http, packet=packet)
        result = box.call('posthog_entry_pages', {'window': window})
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(len(queries), 1)
        return result, queries[0]

    def test_entry_pages_available_for_every_detector_and_empty_totals(self) -> None:
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            spec = next(t for t in catalogue(detector) if t['name'] == 'posthog_entry_pages')
            self.assertEqual(list(spec['parameters']['properties']), ['window'])
        result, sql = self.read([])
        self.assertEqual(result['rows'], [])
        self.assertEqual(result['totals'], {
            'current': {'people': 0, 'reached_monitored': 0, 'buyers': 0},
            'day_ago': {'people': 0, 'reached_monitored': 0, 'buyers': 0},
            'week_ago': {'people': 0, 'reached_monitored': 0, 'buyers': 0}})
        self.assertEqual(sql.count('FROM events'), 1)
        self.assertIn("properties.$host = 'deals.beautyco.example'", sql)

    def test_purchases_are_not_restricted_to_the_entry_page_host(self) -> None:
        _, sql = self.read([])
        self.assertIn("(event = 'purchase' OR properties.$host = 'deals.beautyco.example')", sql)
        self.assertEqual(sql.count("properties.$host = 'deals.beautyco.example'"), 1)
        self.assertNotIn("WHERE properties.$host = 'deals.beautyco.example'", sql)
        self.assertIn("event IN ('$pageview', 'purchase')", sql)

    def test_default_cutoff_and_sql_snapshot(self) -> None:
        result, sql = self.read([], packet=packet.build('oct15-cvr-high'))
        for start, end, cutoff in (
            ('2026-10-15 21:00:00', '2026-10-16 00:00:00', '2026-10-16 00:05:00'),
            ('2026-10-14 21:00:00', '2026-10-15 00:00:00', '2026-10-15 00:05:00'),
            ('2026-10-08 21:00:00', '2026-10-09 00:00:00', '2026-10-09 00:05:00'),
        ):
            self.assertIn(f"timestamp >= toDateTime('{start}')", sql)
            self.assertIn(f"timestamp < toDateTime('{cutoff}')", sql)
            self.assertIn(f"created_at < toDateTime('{cutoff}')", sql)
            self.assertIn(f"toDateTime('{end}')", sql)
        self.assertIn(PAGE, sql)
        self.assertIn("event = '$pageview' AND timestamp < w.2", sql)
        self.assertIn('tuple(timestamp, uuid)', sql)
        self.assertIn('last_purchase > entry_at', sql)
        self.assertIn('last_monitored >= entry_at', sql)
        self.assertEqual(self.mapping(self.mapping(result['windows'])['current'])['cutoff'],
                         '2026-10-15T17:05:00-07:00')
        expected = Path(__file__).parent / 'fixtures/investigator-entry-pages.sql'
        self.assertEqual(sql + '\n', expected.read_text())

    def test_cutoff_only_extends_the_default_window_and_never_moves_back(self) -> None:
        for context in (None,
                        {'time': '2026-10-15T16:00:00-07:00', 'windows': {'default': WINDOW}},
                        {'time': '2026-10-16T01:00:00-07:00', 'windows': {'default': {
                            'start': '2026-10-15T13:00:00-07:00', 'end': WINDOW['end']}}}):
            with self.subTest(context=context):
                result, sql = self.read([], packet=context)
                self.assertEqual(self.mapping(self.mapping(result['windows'])['current'])['cutoff'], WINDOW['end'])
                self.assertIn("created_at < toDateTime('2026-10-16 00:00:00')", sql)
        # A cross-midnight default still carries the same delay to each comparison.
        context = {'time': '2026-10-16T01:00:00-07:00', 'windows': {'default': WINDOW}}
        result, _ = self.read([], packet=context)
        self.assertEqual(self.mapping(self.mapping(result['windows'])['day_ago'])['cutoff'],
                         '2026-10-15T01:00:00-07:00')

    def test_comparisons_keep_pacific_wall_clock_hours_across_both_dst_changes(self) -> None:
        comparisons: tuple[tuple["Window", str, str, str, str, str], ...] = (
            ({'start': '2026-11-01T10:00:00-08:00', 'end': '2026-11-01T13:00:00-08:00'},
             '2026-11-01T13:05:00-08:00', '2026-10-31 17:00:00', '2026-10-31 20:05:00',
             '2026-10-25 17:00:00', '2026-10-25 20:05:00'),
            ({'start': '2026-03-08T10:00:00-07:00', 'end': '2026-03-08T13:00:00-07:00'},
             '2026-03-08T13:05:00-07:00', '2026-03-07 18:00:00', '2026-03-07 21:05:00',
             '2026-03-01 18:00:00', '2026-03-01 21:05:00'),
        )
        for window, time, day_start, day_cutoff, week_start, week_cutoff in comparisons:
            with self.subTest(window=window):
                _, sql = self.read([], window=window, packet={'time': time, 'windows': {'default': window}})
                for start, cutoff in ((day_start, day_cutoff), (week_start, week_cutoff)):
                    self.assertIn(f"timestamp >= toDateTime('{start}')", sql)
                    self.assertIn(f"timestamp < toDateTime('{cutoff}')", sql)
                    self.assertIn(f"created_at < toDateTime('{cutoff}')", sql)

    def test_path_normalization_and_identifier_allowlist(self) -> None:
        for raw, expected in (
            ('/eg41-flip-game/?token=secret#fragment', '/eg41-flip-game'),
            ('/eg41-bof-rd5///', '/eg41-bof-rd5'), ('/a', '/a'),
            ('/' + 'g' * 48, '/' + 'g' * 48),
            ('/' + 'g' * 49, '(other path)'), ('/123', '(other path)'),
            ('/a1234567', '/a1234567'), ('/a12345678', '(other path)'),
            ('/abcdefabcdefabc', '/abcdefabcdefabc'),
            ('/abcdefabcdefabcd', '(other path)'),
            ('/token/secret', '(other path)'), ('/Uppercase', '(other path)'),
            ('/reset_credential', '(other path)'), ('/%61', '(other path)'),
            ('/phx_credential', '(other path)'), ('/', '(other path)'),
            ('/a@example.test', '(other path)'),
        ):
            with self.subTest(path=raw):
                self.assertEqual(entry_page_label(raw), expected)
                result, sql = self.read([[raw, 0, 0, 5, 1, 1, 0, 0, 0, 0, 0, 0]])
                for predicate in ("match(entry_path, '^/[a-z0-9-]{1,48}$')",
                                  "match(entry_path, '[a-z]')",
                                  "NOT match(entry_path, '[0-9]{8}')",
                                  "NOT match(entry_path, '[0-9a-f]{16}')"):
                    self.assertIn(predicate, sql)
                self.assertIn("'[?#].*$', ''", sql)
                self.assertIn("'/+$', ''", sql)
                self.assertEqual(self.rows(result['rows'])[0]['entry_page'], expected)

    def test_allowed_path_still_passes_through_redaction(self) -> None:
        result, _ = self.read([['/sk-syntheticcredential', 0, 0, 5, 0, 0, 0, 0, 0, 0, 0, 0]])
        self.assertEqual(self.rows(result['rows'])[0]['entry_page'], '/[redacted]')
        self.assertNotIn('syntheticcredential', str(result))

    def test_top_ten_remainder_totals_monitored_flags_and_scope(self) -> None:
        data: list["JSON"] = [[path, int(path == '/eg41-bof'), int(path == '/eg41-bof'), 100, 50, 4, 80, 40, 2, 60, 30, 1] for path in (
            '/eg41-bof', '/eg41-flip-game', '/nc41-bof-rd5', '/a', '/b', '/c', '/d', '/e', '/f', '/g')]
        data.append(['(other entry pages)', 0, 1, 200, 3, 1, 30, 4, 2, 40, 5, 3])
        result, sql = self.read(data)
        self.assertIn('position <= 10 AND current_people > 0', sql)
        self.assertIn('ORDER BY current_people DESC, entry_page', sql)
        self.assertIn('LIMIT 11', sql)
        self.assertEqual(result['totals'], {
            'current': {'people': 1200, 'reached_monitored': 503, 'buyers': 41},
            'day_ago': {'people': 830, 'reached_monitored': 404, 'buyers': 22},
            'week_ago': {'people': 640, 'reached_monitored': 305, 'buyers': 13}})
        rows = self.rows(result['rows'])
        self.assertEqual(len(rows), 11)
        self.assertIsNone(rows[0]['monitored'])
        self.assertEqual(rows[0]['entry_page'], '(other entry pages)')
        flags = {self.text(row['entry_page']): row['monitored'] for row in rows}
        self.assertIs(flags['/eg41-bof'], True)
        self.assertIs(flags['/eg41-flip-game'], False)
        self.assertIs(flags['/nc41-bof-rd5'], False)
        self.assertEqual(self.mapping(rows[0]['windows'])['current'],
                         {'people': 200, 'reached_monitored': 3, 'buyers': 1})
        self.assertEqual(len(self.array(result['monitored_pages'])), 6)
        self.assertIn('/eg41-bof-rd5', self.array(result['monitored_pages']))
        scope = self.text(result['scope'])
        for phrase in ('first deals.beautyco.example page', 'any product', 'Eye Gel buyer definition',
                       'unfiltered', 'bot, Meta-network and non-US', 'not an attribution model'):
            self.assertIn(phrase, scope)

    def test_missing_fixture_and_recorder_window_only_variant(self) -> None:
        case = packet.build('oct15-cvr-high')
        with TemporaryDirectory() as empty:
            box = FixtureToolbox(empty)
            self.assertEqual(box.call('posthog_entry_pages', {'window': case['windows']['default']})['status'],
                             'not_recorded')
        calls: list[tuple[str, Mapping[str, object]]] = []
        class FakeLive:
            def __init__(self, **kwargs: object) -> None:
                _ = kwargs

            def call(self, name: str, args: Mapping[str, object]) -> dict[str, object]:
                calls.append((name, args))
                return {'status': 'ok', 'tool_call_id': 't1', 'rows': []}
        with TemporaryDirectory() as tmp, patch.object(record, 'PACKAGE', Path(tmp)), \
                patch.object(record, 'LiveToolbox', FakeLive), redirect_stdout(io.StringIO()):
            self.assertEqual(record.record('oct15-cvr-high', ['posthog_entry_pages']), 0)
            saved = (Path(tmp) / 'fixtures/oct15-cvr-high/posthog_entry_pages.json').read_text()
            self.assertNotIn('tool_call_id', saved)
        self.assertEqual(calls, [('posthog_entry_pages', {'window': case['windows']['default']})])

    def test_prompt_explains_entry_selection_and_current_live_diagnostics(self) -> None:
        self.assertNotIn('assume a destination outside the monitored five pages', SYSTEM)
        self.assertIn('outside the monitored six', SYSTEM)
        self.assertIn('only from posthog_entry_pages evidence', SYSTEM)
        self.assertIn('only once they reach a monitored page', SYSTEM)
        self.assertIn('separate a change in where visitors land', SYSTEM)
        self.assertIn('cannot establish an Eye Gel conversion change on their own', SYSTEM)
        self.assertNotIn('before calling a change real', SYSTEM)
        self.assertIn('packet.context.diagnostics', SYSTEM)
        self.assertIn('current even when breakdown buyers are incomplete', SYSTEM)
        self.assertIn('CVR high:', SYSTEM)
        high = SYSTEM.split('CVR high:', 1)[1].split('CVR low with surge:', 1)[0]
        for text in ('already narrowed down before they reach a monitored page', 'campaign and ad mix', 'offer, price or discount',
                     'duplicate or misattributed purchase events', 'order match rate'):
            self.assertIn(text, high)
        for checklist, end in (('CVR low with surge:', 'Traffic collapse:'),
                               ('Traffic collapse:', 'Measurement capture:')):
            text = SYSTEM.split(checklist, 1)[1].split(end, 1)[0]
            self.assertIn('posthog_entry_pages', text)
            self.assertIn('only deals.beautyco.example', text)
            self.assertIn('not evidence against a diversion elsewhere', text)
        self.assertIsNone(re.search(r'at most \d+ (?:tool calls|reads)', SYSTEM))


if __name__ == '__main__':
    with no_network():
        _ = unittest.main()
