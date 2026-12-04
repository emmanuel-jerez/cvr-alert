"""Exact investigator validation outcomes captured before the schema migration."""
from collections.abc import Mapping
import copy
import hashlib
import json
from pathlib import Path
import pickle
from typing import TYPE_CHECKING
import unittest

from investigator import schema
from investigator.privacy import redact
from monitor.decode import loads

if TYPE_CHECKING:
    from monitor.narrowing import JSON


ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT / 'golden' / 'scripted'
PARITY = ROOT / 'investigator_schema_parity.json'
type Case = tuple[str, object, list[Mapping[str, object]]]
type Outcome = list[str] | tuple[str, str]


def golden_answer() -> 'dict[str, JSON]':
    saved = loads((GOLDEN / 'sep22-meta-surge-answer.json').read_text())
    assert isinstance(saved, dict)
    answer = saved['answer']
    assert isinstance(answer, dict)
    return answer


def golden_log() -> list[Mapping[str, object]]:
    entries: list[Mapping[str, object]] = []
    for line in (GOLDEN / 'sep22-meta-surge-execution.jsonl').read_text().splitlines():
        entry = loads(line)
        assert isinstance(entry, dict)
        entries.append(entry)
    return entries


def child(node: 'JSON', key: str | int) -> 'JSON':
    if isinstance(key, str):
        assert isinstance(node, dict)
        return node[key]
    assert isinstance(node, list)
    return node[key]


def set_field(answer: 'dict[str, JSON]', path: tuple[str | int, ...], value: 'JSON', *, remove: bool = False) -> None:
    node: JSON = answer
    for key in path[:-1]:
        node = child(node, key)
    key = path[-1]
    if isinstance(key, str):
        assert isinstance(node, dict)
        if remove:
            del node[key]
        else:
            node[key] = value
    else:
        assert isinstance(node, list)
        node[key] = value


def corpus() -> list[Case]:
    log = golden_log()
    cases: list[Case] = [('golden', golden_answer(), log)]
    wrong: tuple[object, ...] = (None, False, True, 0, 1, 1.5, float('nan'), float('inf'), '', 'text', [], {}, ())
    for i, value in enumerate(wrong):
        cases.append((f'root-{i}', value, log))
    paths: tuple[tuple[str | int, ...], ...] = (
        ('summary',), ('likely',), ('likely', 0), ('likely', 0, 'claim'),
        ('likely', 0, 'evidence'), ('likely', 0, 'evidence', 0), ('likely', 0, 'confidence'),
        ('undetermined',), ('undetermined', 0), ('undetermined', 0, 'question'),
        ('undetermined', 0, 'blocked_by'), ('actions',), ('actions', 0),
        ('actions', 0, 'owner'), ('actions', 0, 'action'), ('actions', 0, 'why'),
    )
    replacements: tuple[JSON, ...] = (None, False, 0, float('nan'), '', ' ', [], {})
    for path in paths:
        label = '.'.join(map(str, path))
        for i, replacement in enumerate(replacements):
            answer = golden_answer()
            set_field(answer, path, copy.deepcopy(replacement))
            cases.append((f'{label}-wrong-{i}', answer, log))
        if isinstance(path[-1], str):
            answer = golden_answer()
            set_field(answer, path, None, remove=True)
            cases.append((f'{label}-missing', answer, log))
    edits: tuple[tuple[str, tuple[str | int, ...], JSON], ...] = (
        ('extra', ('extra',), {'kept': True}),
        ('nested-extra', ('likely', 0, 'extra'), ['kept']),
        ('long-summary', ('summary',), 'x' * 301),
        ('boundary-summary', ('summary',), 'x' * 300),
        ('unicode-summary', ('summary',), '🌿' * 300),
        ('forbidden', ('summary',), 'Confirmed lost sales and wasted spend; revenue lost'),
        ('private', ('summary',), 'Contact synthetic@example.test'),
        ('unknown-ref', ('likely', 0, 'evidence'), ['missing', 'missing']),
        ('mixed-refs', ('likely', 0, 'evidence'), [False, {}, [], float('nan'), 't1', 'missing', 't2']),
        ('empty-evidence', ('likely', 0, 'evidence'), []),
        ('bad-confidence', ('likely', 0, 'confidence'), 'certain'),
        ('bad-owner', ('actions', 0, 'owner'), 'CEO'),
        ('private-key', ('email',), 'synthetic@example.test'),
        ('extra-forbidden', ('extra',), {'text': 'Confirmed'}),
    )
    for name, path, value in edits:
        answer = golden_answer()
        set_field(answer, path, value)
        cases.append((name, answer, log))
    for field in ('likely', 'actions'):
        for count in (0, 5, 6):
            answer = golden_answer()
            values = answer[field]
            assert isinstance(values, list)
            answer[field] = values * count
            cases.append((f'{field}-count-{count}', answer, log))
    answer = golden_answer()
    answer.update(likely=[], undetermined=[])
    cases.append(('both-empty', answer, log))
    answer = golden_answer()
    answer.update(summary='Confirmed synthetic@example.test', extra=True)
    set_field(answer, ('likely', 0, 'claim'), False)
    set_field(answer, ('likely', 0, 'evidence'), [None, 't1', 't2', 'missing'])
    set_field(answer, ('actions', 0, 'owner'), '')
    cases.append(('ordered-problems', answer, [{'id': 't1', 'status': 'error'}, {'id': 't2', 'status': 'not_recorded'}]))
    log_cases: list[tuple[str, list[Mapping[str, object]]]] = [
        ('no-log', []), ('failed-evidence', [{'id': 't1', 'status': 'error'}, {'id': 't2', 'status': 'not_recorded'}]),
        ('duplicate-last-ok', [{'id': 't1', 'status': 'error'}, {'id': 't1', 'status': 'ok'}, {'id': 't2', 'status': 'ok'}]),
        ('duplicate-last-error', [{'id': 't1', 'status': 'ok'}, {'id': 't1', 'status': 'error'}, {'id': 't2', 'status': 'ok'}]),
        ('missing-id', [{}]), ('missing-status', [{'id': 't1'}]),
        ('unhashable-id', [{'id': []}]), ('numeric-status', [{'id': 't1', 'status': False}, {'id': 't2', 'status': 0}]),
    ]
    for name, entries in log_cases:
        cases.append((name, golden_answer(), entries))
    cases.append(('nonstring-key', {1: 'value'}, log))
    return cases


def observe(value: object, entries: list[Mapping[str, object]], *, structural: bool) -> Outcome:
    try:
        return schema.schema_problems(value, schema.SCHEMA) if structural else schema.validate(value, entries)
    except Exception as error:
        return type(error).__name__, str(error)


class InvestigatorSchemaParity(unittest.TestCase):
    def test_validation_matches_pre_migration_outputs_without_mutating_inputs(self) -> None:
        expected = loads(PARITY.read_text())
        assert isinstance(expected, dict)
        cases = corpus()
        expected_names: list[str] = [name for name in expected]
        case_names: list[str] = [name for name, _, _ in cases]
        self.assertEqual(expected_names, case_names)
        for name, value, entries in cases:
            with self.subTest(case=name):
                before = pickle.dumps((value, entries))
                saved = expected[name]
                assert isinstance(saved, dict)
                structural: list[str] = list(observe(value, entries, structural=True))
                semantic: list[str] = list(observe(value, entries, structural=False))
                self.assertEqual(structural, saved['schema_problems'])
                self.assertEqual(semantic, saved['validate'])
                self.assertEqual(schema.has_answer_shape(value), not structural)
                if not semantic:
                    self.assertTrue(schema.has_answer_shape(value))
                self.assertEqual(pickle.dumps((value, entries)), before)
                if 'redacted_digest' in saved:
                    raw = json.dumps(redact(value), ensure_ascii=False, allow_nan=True).encode()
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), saved['redacted_digest'])

    def test_invalid_schema_types_raise_before_value_checks(self) -> None:
        cases: tuple[tuple[object, type[Exception], tuple[object, ...], str], ...] = (
            ('number', KeyError, ('number',), "'number'"),
            ([], TypeError, ("unhashable type: 'list'",), "unhashable type: 'list'"),
        )
        values: tuple[object, ...] = ('text', '', False, [], {})
        raised: list[Exception] = []

        def check(value: object, definition: schema.Schema) -> None:
            try:
                _ = schema.schema_problems(value, definition)
            except Exception as error:
                raised.append(error)
                raise

        for kind, error, args, message in cases:
            malformed: dict[str, object] = {'type': kind}
            for value in values:
                with self.subTest(kind=kind, value=value):
                    raised.clear()
                    # assertRaises invokes deliberately invalid schemas at the runtime boundary.
                    self.assertRaises(error, check, value, malformed)
                    caught = raised[0]
                    exception_args: tuple[object, ...] = caught.args
                    self.assertIs(type(caught), error)
                    self.assertEqual(exception_args, args)
                    self.assertEqual(str(caught), message)

    def test_strings_walks_only_strings_dict_values_and_lists(self) -> None:
        value: object = {'key ignored': ['first', {'also ignored': 'second'}, False, 1, float('nan'), ('ignored',)], 'last': 'third'}
        found: list[str] = [text for text in schema.strings(value)]
        expected: list[str] = ['first', 'second', 'third']
        self.assertEqual(found, expected)


class InvestigatorAnswerNarrowing(unittest.TestCase):
    def test_guard_requires_structural_and_semantic_success_without_replacing_answer(self) -> None:
        for name, value, entries in corpus():
            with self.subTest(case=name):
                expected = observe(value, entries, structural=False)
                if isinstance(expected, tuple):
                    with self.assertRaises(Exception) as caught:
                        _ = schema.is_answer(value, entries)
                    self.assertEqual((type(caught.exception).__name__, str(caught.exception)), expected)
                    continue
                before = pickle.dumps(value)
                narrowed = schema.is_answer(value, entries)
                self.assertEqual(narrowed, not expected)
                self.assertEqual(pickle.dumps(value), before)
                if schema.is_answer(value, entries):
                    # The guard exposes the nested types on the original persisted dict.
                    self.assertIs(type(value), dict)
                    for claim in value['likely']:
                        self.assertIsInstance(claim['claim'], str)
                        self.assertIn(claim['confidence'], ('low', 'medium', 'high'))

    def test_execution_entry_fits_validator_with_full_toolbox_fields(self) -> None:
        entry: schema.ExecutionEntry = {
            'id': 't1', 'name': 'posthog_breakdown', 'args': {'dimension': 'utm_campaign'},
            'status': 'ok', 'duration_ms': 0, 'result_digest': 'a' * 64,
        }
        answer: schema.Answer = {
            'summary': 'Traffic changed.',
            'likely': [{'claim': 'Campaign mix changed.', 'evidence': ['t1'], 'confidence': 'low'}],
            'undetermined': [], 'actions': [],
        }
        no_problems: list[str] = []
        self.assertEqual(schema.validate(answer, [entry]), no_problems)
        self.assertTrue(schema.is_answer(answer, [entry]))
