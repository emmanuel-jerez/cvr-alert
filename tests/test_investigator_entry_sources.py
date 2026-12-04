"""Entry-source tool contracts at the catalogue, HTTP and SQL aggregate seams."""
from collections.abc import Mapping, Sequence
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from typing import TYPE_CHECKING
import io
import re
import sqlite3
import unicodedata

from investigator import packet, record
from investigator.prompt import SYSTEM
from test_investigator_entry_pages import COLUMNS, WINDOW, CountIf
from test_investigator_live_parity import capture
from investigator.tools import LiveToolbox, catalogue
from test_investigator_tools import OfflineTests

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from investigator.packet import Window


def register_sql(connection: sqlite3.Connection) -> None:
    def matches(value: str, pattern: str) -> bool:
        return re.search(pattern, value) is not None

    def replace_regexp(value: str, pattern: str, replacement: str) -> str:
        # SQL string literals unescape backslashes before RE2 sees the pattern.
        # Python re lacks Unicode category escapes; these are its equivalent
        # whitespace/separator/control classes for our synthetic label inputs.
        pattern = pattern.replace('\\\\', '\\')
        if pattern == r'\p{Cf}':
            return ''.join(char for char in value if unicodedata.category(char) != 'Cf')
        pattern = pattern.replace(r'\p{Z}', r'\s').replace(r'\p{Cc}', r'\x00-\x1f\x7f-\x9f')
        return re.sub(pattern, replacement, value)

    def substring(value: str, start: int, length: int) -> str:
        return value[start - 1:start - 1 + length]

    def to_string(value: str | None) -> str | None:
        return value

    def empty(value: str) -> bool:
        return not value

    connection.create_aggregate('countIf', 1, CountIf)
    connection.create_function('match', 2, matches)
    connection.create_function('toString', 1, to_string)
    connection.create_function('replaceRegexpAll', 3, replace_regexp)
    connection.create_function('substringUTF8', 3, substring)
    connection.create_function('empty', 1, empty)
    connection.create_function('concat', -1, lambda *values: ''.join(values))


def source_aggregates(sql: str, entries: Sequence[tuple[str, str, str | None, int, int, int, int]]) -> list[list["JSON"]]:
    """Execute the emitted source cleaning and label/ranking SQL on entrants.

    Event selection/argMinIf stays at the fake-HTTP seam; this local database
    tests the query's real grouping, thresholds, remainders and ordering.
    """
    expression = sql.split('argMinIf(', 1)[1].split(', tuple(timestamp, uuid)', 1)[0]
    expression = expression.replace('properties.utm_content', 'raw_source').replace('properties.utm_campaign', 'raw_source')
    tail = sql.split('), paths AS (', 1)[1]
    query = re.sub(r'\bif\(', 'iif(', 'WITH per_person AS (SELECT *, ' + expression
                   + ' AS entry_source FROM entrants), paths AS (' + tail)
    with closing(sqlite3.connect(':memory:')) as connection:
        register_sql(connection)
        _ = connection.execute('CREATE TABLE entrants (window TEXT, entry_path TEXT, raw_source TEXT, '
                               + 'entry_is_monitored INTEGER, entry_at INTEGER, last_monitored INTEGER, last_purchase INTEGER)')
        _ = connection.executemany('INSERT INTO entrants VALUES (?, ?, ?, ?, 1, ?, ?)',
                                  [(window, path, source, monitored, reached, bought)
                                   for window, path, source, people, monitored, reached, bought in entries
                                   for _ in range(people)])
        fetched: list[tuple[object, ...]] = connection.execute(query).fetchall()
        return [[str(row[0]), *[int(str(value)) for value in row[1:-1]], str(row[-1])]
                for row in fetched]


class EntrySourceTests(OfflineTests):
    def read(self, rows: "Sequence[JSON]", split: str = 'ad', window: "Window" = WINDOW,
             packet: Mapping[str, object] | None = None) -> tuple[dict[str, object], str]:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = url, headers, form
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': [*COLUMNS, 'source'], 'results': list(rows)}
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http, packet=packet)
        result = box.call('posthog_entry_sources', {'window': window, 'split': split})
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(len(queries), 1)
        return result, queries[0]

    def test_strict_split_schema_and_empty_totals_for_all_detectors(self) -> None:
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            spec = next(t for t in catalogue(detector) if t['name'] == 'posthog_entry_sources')
            self.assertEqual(spec['parameters']['required'], ['split', 'window'])
            self.assertIs(spec['parameters']['additionalProperties'], False)
            self.assertEqual(self.mapping(spec['parameters']['properties']['split'])['enum'], ['campaign', 'ad'])
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'))
        for args in ({'window': WINDOW}, {'split': 'utm_content', 'window': WINDOW},
                     {'split': 'ad', 'window': WINDOW, 'extra': True}, {'split': 'ad'}):
            self.assertEqual(box.call('posthog_entry_sources', args)['error_code'], 'invalid_arguments')
        for split in ('campaign', 'ad'):
            result, _ = self.read([], split)
            self.assertEqual(result['rows'], [])
            self.assertEqual(result['totals'], {name: {'people': 0, 'reached_monitored': 0, 'buyers': 0}
                                                for name in ('current', 'day_ago', 'week_ago')})

    def read_breakdown(self, rows: "list[JSON]", context: Mapping[str, object] | None = None,
                       dimension: str = 'utm_content') -> tuple[dict[str, object], str]:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if 'myshopify.com' in url:
                return None  # Offline warehouse fallback for SQL snapshots.
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': list(rows)}
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http, packet=context)
        result = box.call('posthog_breakdown', {'window': WINDOW, 'dimension': dimension})
        self.assertEqual(result['status'], 'ok', result)
        return result, queries[0]

    def test_ad_breakdown_uses_first_monitored_view_and_sql_folding(self) -> None:
        _, sql = self.read_breakdown([])
        self.assertIn('properties.utm_content', sql)
        self.assertIn('argMinIf(e.extra_label, tuple(e.timestamp, e.uuid), e.is_view', sql)
        self.assertIn("if(people >= 5, label, '(other source)')", sql)

    def test_prompt_and_rubric_request_entry_sources(self) -> None:
        from investigator.packet import cases
        for start, end in (('CVR high:', 'CVR low with surge:'),
                           ('CVR low with surge:', 'Traffic collapse:'),
                           ('Traffic collapse:', 'Measurement capture:')):
            checklist = SYSTEM.split(start, 1)[1].split(end, 1)[0]
            self.assertIn('posthog_entry_sources', checklist)
            self.assertIn('campaign or ad', checklist)
        self.assertIn('stronger evidence than either alone', SYSTEM)
        self.assertNotIn('This tool sees only', SYSTEM)
        case = self.mapping(self.mapping(cases())['oct15-cvr-high'])
        self.assertIn('posthog_entry_sources', self.array(self.mapping(case['rubric'])['must_call']))
        self.assertNotIn('expect', case)

    def test_sql_cleans_and_folds_sources_and_paths_independently_per_window(self) -> None:
        for split in ('campaign', 'ad'):
            with self.subTest(split=split):
                _, sql = self.read([], split)
                data = source_aggregates(sql, [
                    ('current', '/game', 'rare', 4, 0, 0, 0),
                    ('day_ago', '/game', 'rare', 4, 0, 0, 0),
                    ('week_ago', '/game', 'rare', 4, 0, 0, 0),
                    ('current', '/game', 'five', 5, 0, 1, 2),
                    ('current', '/game', '  Fl\u200bip\t\n\x00 Game\x7f\x85\u2003 Ad\u202e  ', 5, 0, 0, 0),
                    ('current', '/game', 'é' * 121, 5, 0, 0, 0),
                    ('current', '/game', None, 2, 0, 0, 0),
                    ('current', '/game', ' \t\x00 ', 3, 0, 0, 0),
                    ('current', '/small-path', 'five', 4, 0, 0, 0),
                    ('current', '/a1b2c3d4-e5f6-a1b2-c3d4-e5f6a1b2c3d4', 'five', 5, 0, 0, 0),
                    ('current', '/previous', 'day-five', 1, 0, 0, 0),
                    ('day_ago', '/previous', 'day-five', 5, 0, 0, 0),
                    ('current', '/previous', 'week-five', 1, 0, 0, 0),
                    ('week_ago', '/previous', 'week-five', 5, 0, 0, 0),
                    ('current', '/eg41-bof', 'shared', 2, 1, 1, 2),
                    ('current', '/eg41-bof', 'five', 3, 1, 1, 0),
                    ('current', '/game', 'shared', 3, 0, 0, 0),
                ])
                result, _ = self.read(data, split)
                rows = self.rows(result['rows'])
                labels = {(self.text(row['entry_page']), self.text(row['source'])) for row in rows}
                self.assertEqual(labels, {('/game', '(other source)'), ('/game', 'five'),
                                          ('/game', 'Flip Game Ad'), ('/game', 'é' * 120), ('/game', '(none)'),
                                          ('(other path)', 'five'), ('/previous', 'day-five'),
                                          ('/previous', 'week-five'), ('/game', 'shared'),
                                          ('/eg41-bof', 'shared'), ('/eg41-bof', 'five')})
                self.assertNotIn('rare', str(result))
                hidden_path = next(row for row in rows if row['entry_page'] == '(other path)')
                self.assertEqual(self.mapping(self.mapping(hidden_path['windows'])['current'])['people'], 9)
                hidden_source = next(row for row in rows if row['source'] == '(other source)')
                self.assertEqual(self.mapping(hidden_source['windows']), {
                    name: {'people': 4, 'reached_monitored': 0, 'buyers': 0}
                    for name in ('current', 'day_ago', 'week_ago')})
                five = next(row for row in rows if row['entry_page'] == '/game' and row['source'] == 'five')
                self.assertEqual(self.mapping(self.mapping(five['windows'])['current']),
                                 {'people': 5, 'reached_monitored': 5, 'buyers': 5})
                self.assertIs(five['monitored'], False)
                monitored = next(row for row in rows if row['entry_page'] == '/eg41-bof')
                self.assertIs(monitored['monitored'], True)
                self.assertEqual(self.mapping(result['totals'])['current'],
                                 {'people': 43, 'reached_monitored': 10, 'buyers': 7})

    def test_remainder_includes_comparison_only_pairs_and_can_sort_first(self) -> None:
        _, sql = self.read([])
        entries = [('current', '/game', f'main-{i}', 100, 0, 0, 0) for i in range(15)]
        entries.extend(('current', '/game', f'extra-{i}', 20, 0, 1, 2) for i in range(11))
        entries.append(('day_ago', '/past', 'past-ad', 5, 0, 0, 2))
        result, _ = self.read(source_aggregates(sql, entries))
        rows = self.rows(result['rows'])
        self.assertEqual(len(rows), 16)
        self.assertEqual((rows[0]['entry_page'], rows[0]['source'], rows[0]['monitored']),
                         ('(other pairs)', '(other pairs)', None))
        self.assertEqual(self.mapping(self.mapping(rows[0]['windows'])['current']),
                         {'people': 220, 'reached_monitored': 220, 'buyers': 220})
        self.assertEqual(self.mapping(self.mapping(rows[0]['windows'])['day_ago'])['people'], 5)
        self.assertEqual(self.mapping(result['totals'])['current'],
                         {'people': 1720, 'reached_monitored': 220, 'buyers': 220})
        self.assertEqual([row['source'] for row in rows[1:]], sorted(f'main-{i}' for i in range(15)))

    def test_default_sql_snapshot_cutoff_entry_selection_host_scope_and_redaction(self) -> None:
        result, sql = self.read([], packet=packet.build('oct15-cvr-high'))
        self.assertEqual(sql + '\n', (Path(__file__).parent / 'fixtures/investigator-entry-sources.sql').read_text())
        _, campaign_sql = self.read([], split='campaign', packet=packet.build('oct15-cvr-high'))
        self.assertEqual(campaign_sql + '\n', (Path(__file__).parent / 'fixtures/investigator-entry-sources-campaign.sql').read_text())
        self.assertIn('toString(properties.utm_content)', sql)
        self.assertNotIn('properties.utm_campaign', sql)
        self.assertIn('toString(properties.utm_campaign)', campaign_sql)
        self.assertNotIn('properties.utm_content', campaign_sql)
        self.assertIn("(event = 'purchase' OR properties.$host = 'deals.beautyco.example')", sql)
        self.assertEqual(sql.count("properties.$host = 'deals.beautyco.example'"), 1)
        self.assertIn("event IN ('$pageview', 'purchase')", sql)
        self.assertIn("tuple(timestamp, uuid), event = '$pageview' AND timestamp < w.2) AS entry_source", sql)
        self.assertIn('last_purchase > entry_at', sql)
        self.assertIn('last_monitored >= entry_at', sql)
        windows = self.mapping(result['windows'])
        for name, day in (('current', '15'), ('day_ago', '14'), ('week_ago', '08')):
            self.assertEqual(self.mapping(windows[name])['cutoff'], f'2026-10-{day}T17:05:00-07:00')
        for phrase in ('unfiltered', 'any product', 'not an attribution model',
                       'UTM value on the entry page view', 'current or a comparison window covers a clock-change hour',
                       'one can be empty or twice as long as the other',
                       'comparison-only (page, source) pairs', 'Unicode format characters stripped'):
            self.assertIn(phrase, self.text(result['scope']))
        redacted, _ = self.read([['/game', 0, 0, 5, 0, 0, 0, 0, 0, 0, 0, 0, 'sk-syntheticcredential'],
                                 ['/eg41-bof', 1, 1, 5, 0, 0, 0, 0, 0, 0, 0, 0, 'Fl\u200bip\u202e']])
        sources = {row['source'] for row in self.rows(redacted['rows'])}
        self.assertEqual(sources, {'[redacted]', 'Flip'})

    def test_24_hour_cap_keeps_shared_exception_and_failure_code(self) -> None:
        window: "Window" = {'start': '2026-10-14T17:00:00-07:00', 'end': WINDOW['end']}
        _ = self.read([], window=window)
        window['start'] = '2026-10-14T16:59:59-07:00'
        result = capture('posthog_entry_sources', {'window': window, 'split': 'ad'}, [])
        self.assertEqual(result, {'error_class': 'ReadFailure', 'message': 'entry-page window exceeds 24 hours', 'requests': []})
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'))
        self.assertEqual(box.call('posthog_entry_sources', {'window': window, 'split': 'ad'})['error_code'], 'entry_pages_window')

    def test_recorder_records_both_splits_and_new_breakdown_dimension(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]] = []
        class FakeLive:
            def __init__(self, **kwargs: object) -> None:
                _ = kwargs

            def call(self, name: str, args: Mapping[str, object]) -> dict[str, object]:
                calls.append((name, args))
                return {'status': 'ok', 'tool_call_id': 't1', 'rows': []}
        with TemporaryDirectory() as tmp, patch.object(record, 'PACKAGE', Path(tmp)), \
                patch.object(record, 'LiveToolbox', FakeLive), redirect_stdout(io.StringIO()):
            self.assertEqual(record.record('oct15-cvr-high', ['posthog_entry_sources', 'posthog_breakdown']), 0)
            saved = (Path(tmp) / 'fixtures/oct15-cvr-high/posthog_entry_sources.json').read_text()
            self.assertNotIn('tool_call_id', saved)
        self.assertEqual(calls[:2], [('posthog_entry_sources', {'split': split, 'window': WINDOW})
                                    for split in ('campaign', 'ad')])
        self.assertIn(('posthog_breakdown', {'dimension': 'utm_content', 'window': WINDOW}), calls)

    def test_breakdown_sql_cleaning_thresholds_and_total_counts(self) -> None:
        for dimension in ('utm_content', 'utm_campaign', 'utm_source_medium'):
            with self.subTest(dimension=dimension):
                self.check_breakdown_sources(dimension)

    def check_breakdown_sources(self, dimension: str) -> None:
        _, sql = self.read_breakdown([], packet.build('oct15-cvr-high'), dimension)
        # .hogql keeps this wire snapshot out of the prefix renderer's .sql consumers.
        if dimension == 'utm_content':
            self.assertEqual(sql + '\n', (Path(__file__).parent / 'fixtures/investigator-breakdown-utm-content.hogql').read_text())
        expression = sql.split('event, ', 1)[1].split(' AS extra_label,', 1)[0].replace('properties.utm_content', 'raw_source').replace('properties.utm_campaign', 'raw_source').replace('properties.utm_source', 'raw_source').replace('properties.utm_medium', "'paid'")
        tail = sql.split('), groups AS (', 1)[1]
        query = re.sub(r'\bif\(', 'iif(', 'WITH classified AS (SELECT *, ' + expression
                       + ' AS extra_label FROM entrants), groups AS (' + tail)
        entries = [('rare', 4, 1, 'counted', 0), ('five', 5, 1, 'counted', 1),
                   ('  Fl\u200bip\n\t\x00 Game\x7f\x85\u2003 Ad\u202e ', 5, 1, 'counted', 0),
                   ('é' * 121, 5, 1, 'counted', 1), (None, 3, 1, 'counted', 0),
                   ('\t\x00', 2, 1, 'counted', 0), ('outside', 5, 0, 'counted', 0),
                   ('excluded', 5, 1, 'excluded', 0)]
        with closing(sqlite3.connect(':memory:')) as connection:
            register_sql(connection)
            _ = connection.execute('CREATE TABLE entrants (raw_source TEXT, in_cohort INTEGER, class TEXT, bought_eg INTEGER)')
            _ = connection.executemany('INSERT INTO entrants VALUES (?, ?, ?, ?)',
                                      [(label, cohort, category, buyer) for label, people, cohort, category, buyer in entries
                                       for _ in range(people)])
            if dimension == 'utm_source_medium':
                missing_medium: list[tuple[object, ...]] = connection.execute(query.replace("'paid'", 'NULL')).fetchall()
                self.assertIn(('(none)', 5, 0, 24, 10), missing_medium)
            fetched: list[tuple[object, ...]] = connection.execute(query).fetchall()
            rows: list["JSON"] = [[str(row[0]), *[int(str(value)) for value in row[1:]]]
                                  for row in fetched]
        result, _ = self.read_breakdown(rows, dimension=dimension)
        suffix = ' / paid' if dimension == 'utm_source_medium' else ''
        self.assertEqual(result['rows'], [[('(none)' + suffix)[:120], 5, 0], [('Flip Game Ad' + suffix)[:120], 5, 0],
                                          [('five' + suffix)[:120], 5, 5], ['é' * 120, 5, 5], ['(other source)', 4, 0]])
        self.assertEqual(result['totals'], {'people': 24, 'buyers': 10})
