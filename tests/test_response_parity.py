"""PostHog and token boundaries against the exact legacy validation contract."""
from collections.abc import Callable, Iterator
import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard
import unittest
from unittest.mock import patch

from monitor.decode import health, loads
from monitor.narrowing import is_object, is_array
from monitor.offline import no_network
from monitor import responses
from monitor.shopify import Shopify
from monitor.sources import PostHog, COLUMNS

from golden_support import TICK
from test_golden_diagnostics import posthog_cases, shopify_cases, observe
from test_investigator_runtime import is_tuple


if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.shopify import OrderRead


class DecodedPostHog:
    def __init__(self, response: "JSON") -> None:
        self.response: "JSON" = response

    def read(self, kind: str, cutoff: int, _orders: "OrderRead | None") -> "responses.PostHogResult":
        return responses.posthog(copy.deepcopy(self.response), kind, cutoff, COLUMNS[kind])


def decoded_posthog(response: object) -> DecodedPostHog:
    return DecodedPostHog(json_fixture(response))


def legacy_posthog(response: "JSON", kind: str) -> object:
    def transport(*_args: object) -> "JSON":
        return copy.deepcopy(response)

    client = PostHog('synthetic', transport)
    return client.read(kind, TICK, None)


def legacy_token(value: "JSON") -> str | None:
    def transport(*_args: object, **_kwargs: object) -> "JSON":
        return copy.deepcopy(value)

    client = Shopify('synthetic', 'synthetic', transport)
    client.deadline = 1000
    with patch.dict('monitor.shopify._TOKENS', clear=True), patch('monitor.shopify.time.monotonic', return_value=100):
        client.authenticate()
    return client.token


def outcome(read: Callable[[], object]) -> dict[str, object]:
    try:
        return {'returned': read()}
    except Exception as error:
        return {'exception': type(error).__name__, 'message': str(error)}


def token_cases() -> "Iterator[tuple[str, JSON]]":
    cases = shopify_cases()
    if not is_object(cases):
        raise TypeError('Shopify cases must be an object')
    for name, case in cases.items():
        if not name.startswith(('token-', 'expiry-')):
            continue
        if not is_tuple(case) or len(case) != 2:
            raise TypeError('Shopify case must contain responses and options')
        raw_values, _options = case
        values = json_fixture(raw_values)
        if not is_array(values) or len(values) != 1:
            raise TypeError('token case must contain one response')
        yield name, values[0]


def is_json_fixture(value: object) -> "TypeGuard[JSON]":
    """Check fixture JSON recursively without copying identities or coercing values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if is_array(value):
        return all(is_json_fixture(item) for item in value)
    if is_object(value):
        return all(type(key) is str and is_json_fixture(item) for key, item in value.items())
    return False


def json_fixture(value: object) -> "JSON":
    if not is_json_fixture(value):
        raise TypeError('fixture must contain JSON values and string object keys')
    return value


class ResponseParityTests(unittest.TestCase):
    def test_aggregate_shapes_match_adapter_columns(self) -> None:
        shapes = (('health', responses.Health), ('hourly', responses.Hourly), ('ingestion', responses.Ingestion))
        for kind, shape in shapes:
            with self.subTest(kind=kind):
                self.assertEqual(shape.__required_keys__, COLUMNS[kind])
                self.assertEqual(shape.__optional_keys__, frozenset())

    def test_all_38_posthog_goldens(self) -> None:
        expected = loads((Path(__file__).parent / 'golden' / 'diagnostics.json').read_text())
        if not is_object(expected):
            self.fail('diagnostics golden must be an object')
        count = 0
        with no_network():
            cases = posthog_cases()
            if not is_object(cases):
                self.fail('PostHog cases must be an object')
            for name, case in cases.items():
                if not is_tuple(case) or len(case) != 2:
                    self.fail('PostHog case must contain response and kind')
                response, kind = case
                if not isinstance(kind, str):
                    self.fail('PostHog case kind must be a string')
                with self.subTest(path='posthog:' + name):
                    client = decoded_posthog(response)
                    actual = observe(lambda kind=kind: client.read(kind, TICK, None), 'posthog', kind)
                    self.assertEqual(actual, expected['posthog:' + name])
                    count += 1
        self.assertEqual(count, 38)

    def test_all_token_and_expiry_goldens(self) -> None:
        expected = loads((Path(__file__).parent / 'golden' / 'diagnostics.json').read_text())
        if not is_object(expected):
            self.fail('diagnostics golden must be an object')
        count = 0
        with no_network():
            for name, value in token_cases():
                with self.subTest(path='shopify:' + name):
                    actual = outcome(lambda: responses.token(value)['access_token'])
                    real = outcome(lambda: legacy_token(value))
                    self.assertEqual(actual, real)
                    capture = expected['shopify:' + name]
                    if not is_object(capture):
                        self.fail('golden capture must be an object')
                    self.assertEqual(actual, capture['outcome'])
                    count += 1
        self.assertEqual(count, 14)

    def test_lenient_cases_return_values(self) -> None:
        cases = posthog_cases()
        if not is_object(cases):
            self.fail('PostHog cases must be an object')
        for name in ('bool-accepted', 'diagnostic-scalar-accepted', 'negative-lag-accepted'):
            with self.subTest(name=name):
                case = cases[name]
                if not is_tuple(case) or len(case) != 2:
                    self.fail('PostHog case must contain response and kind')
                value, kind = case
                if not isinstance(kind, str):
                    self.fail('PostHog case kind must be a string')
                actual = observe(lambda kind=kind: decoded_posthog(value).read(kind, TICK, None), 'posthog', kind)
                if not is_object(actual):
                    self.fail('capture must be an object')
                outcome = actual['outcome']
                if not is_object(outcome):
                    self.fail('outcome must be an object')
                self.assertIn('returned', outcome)
                self.assertEqual(actual['failures'], [])

    def compare_posthog(self, value: "JSON", kind: str = 'health') -> object:
        actual = observe(lambda kind=kind: decoded_posthog(value).read(kind, TICK, None), 'posthog', kind)
        expected = observe(lambda: legacy_posthog(value, kind), 'posthog', kind)
        self.assertEqual(actual, expected)
        return actual

    def test_posthog_extra_values_and_check_order(self) -> None:
        columns = sorted(COLUMNS['health'])
        for value in (True, False, 1, 1.0, float('nan'), float('inf'), -float('inf'), 10**400):
            row: "list[JSON]" = [TICK if c == 'tick' else 1 for c in columns]
            row[columns.index('buyers_3h')] = value
            _ = self.compare_posthog({'columns': list(columns), 'results': [row], 'unknown': {'kept': True}})
        ticks: "list[JSON]" = [1, 1.0, float(TICK), TICK + 0.5, str(TICK), None, [], {}]
        for value in ticks:
            row = [value if c == 'tick' else 1 for c in columns]
            _ = self.compare_posthog({'columns': list(columns), 'results': [row]})
        for first, second in ((10**400, 'bad'), ('bad', 10**400), (-1, 'bad'), (float('nan'), -1)):
            row = [TICK if c == 'tick' else 1 for c in columns]
            row[0] = first
            row[1] = second
            _ = self.compare_posthog({'columns': list(columns), 'results': [row]})
        multi: "list[JSON]" = [
            {'error': True, 'columns': [[]], 'results': [None]},
            {'hasMore': True, 'columns': list(columns), 'results': [None]},
            {'columns': ['bad'], 'results': [None]},
            {'error': {'exception_code': '159'}, 'is_cached': True},
        ]
        for value in multi:
            _ = self.compare_posthog(value)
        for top in ('NaN', 'Infinity', '1e400', 'null', '2', '"text"', '[1]', '{"a":1}', '{'):
            # Compare nonfinite values by their serialized captures: NaN != NaN.
            value: "JSON" = {'columns': ['top', 'dimension', 'tick'], 'results': [[top, 'page', TICK]]}
            actual = observe(lambda: decoded_posthog(value).read('diagnostics', TICK, None), 'posthog', 'diagnostics')
            expected = observe(lambda: legacy_posthog(value, 'diagnostics'), 'posthog', 'diagnostics')
            self.assertEqual(json.dumps(actual), json.dumps(expected))
        _ = self.compare_posthog({'columns': ['tick', 'dimension', 'top'], 'results': [[TICK, [], '{']]}, 'diagnostics')

    def test_aggregate_identity_key_order_and_number_types(self) -> None:
        for kind in ('health', 'hourly', 'ingestion'):
            columns = list(reversed(sorted(COLUMNS[kind])))
            row: "list[JSON]" = [TICK if name == 'tick' else True if i % 3 == 0
                               else 1.0 if i % 3 == 1 else 1 for i, name in enumerate(columns)]
            envelope: "JSON" = {'columns': list(columns), 'results': [row], 'extra': 'ignored envelope'}
            result = responses.posthog(envelope, kind, TICK, COLUMNS[kind])
            expected = legacy_posthog(envelope, kind)
            self.assertEqual(result, expected)
            self.assertEqual(list(result), columns)
            for name, value in zip(columns, row):
                self.assertIs(dict(result)[name], value)
        original: "JSON" = {'extra': {'keep': 1}, 'tick': TICK, **{
            key: 1 for key in sorted(COLUMNS['health']) if key != 'tick'}}
        result = health(original, error=lambda _: ValueError('shape'))
        self.assertIs(result, original)
        self.assertIn('extra', result)

    def test_token_edge_inputs_and_check_order(self) -> None:
        cases: "list[JSON]" = [
            {'access_token': ' ', 'expires_in': 'bad'},
            {'access_token': 2, 'expires_in': 10**400},
            {'access_token': 'ok', 'expires_in': True},
        ]
        for expiry in (1, 1.0, float('nan'), float('inf'), -float('inf'), 10**400):
            cases.append({'access_token': 'ok', 'expires_in': expiry})
        # Each stage must win before defects in the next stage, even with extras.
        fields: "list[JSON]" = [None, False, True, 0, 1, 1.0, '', ' ', 'ok', [], [None], {}, {'x': 1}]
        for access in fields:
            for expiry in fields:
                cases.append({'access_token': access, 'expires_in': expiry, 'unknown': [1]})
        for value in cases:
            with self.subTest(value=value), no_network():
                actual = outcome(lambda: responses.token(value)['access_token'])
                expected = outcome(lambda: legacy_token(value))
                self.assertEqual(actual, expected)

    def test_token_keeps_number_types_and_original_token_text(self) -> None:
        for expiry in (3600, 3600.0):
            value: "JSON" = {'unknown': [1], 'expires_in': expiry, 'access_token': ' token '}
            result = responses.token(value)
            self.assertEqual(result['access_token'], ' token ')
            self.assertIs(type(result['expires_in']), type(expiry))
