"""Typed boundary contracts, including the deliberate json.loads differences."""
import math
from typing import NotRequired, TypedDict
import unittest

import msgspec

from monitor.decode import convert, decode, health, hourly, ingestion, loads, Health, Hourly, Ingestion, Failure
from monitor.narrowing import JSON


class Shape(TypedDict):
    number: int | float
    note: NotRequired[str]


class DecodeTests(unittest.TestCase):
    def test_loads_preserves_stdlib_values_and_errors(self) -> None:
        for raw in ('{"extra":1,"number":2}', b'{"extra":1,"number":2}', bytearray(b'{"extra":1,"number":2}')):
            result = loads(raw)
            self.assertEqual(result, {'extra': 1, 'number': 2})
            if not isinstance(result, dict):
                self.fail('loads must return an object for object JSON')
            self.assertEqual(list(result), ['extra', 'number'])
            self.assertIs(type(result['number']), int)
        import json
        with self.assertRaises(json.JSONDecodeError) as caught:
            _ = loads('{')
        self.assertIs(type(caught.exception), json.JSONDecodeError)
        self.assertEqual(str(caught.exception), 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)')

    def test_conversion_maps_validation_failure(self) -> None:
        failures: list[Failure] = []

        def error(failure: Failure) -> Exception:
            failures.append(failure)
            return KeyError('boundary')

        with self.assertRaises(KeyError) as caught:
            _ = convert({'number': 'bad'}, Shape, error=error)
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(str(caught.exception), "'boundary'")
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertIsInstance(caught.exception.__context__, msgspec.ValidationError)
        self.assertIsInstance(failures[0], msgspec.ValidationError)

    def test_decode_maps_syntax_and_validation_errors(self) -> None:
        for raw, failure in ((b'{', msgspec.DecodeError), (b'{"number":"bad"}', msgspec.ValidationError)):
            with self.subTest(raw=raw), self.assertRaises(ValueError) as caught:
                _ = decode(raw, Shape, error=lambda _: ValueError('invalid'))
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), 'invalid')
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__)
            self.assertIsInstance(caught.exception.__context__, failure)
        self.assertEqual(decode('{"number":2}', Shape, error=lambda _: ValueError('bad')), {'number': 2})

    def test_named_validators_preserve_identity_unknown_keys_order_and_numbers(self) -> None:
        for validator, shape in ((health, Health), (hourly, Hourly), (ingestion, Ingestion)):
            original: dict[str, JSON] = {'extra': [1], **{key: 2 for key in sorted(shape.__required_keys__)}}
            original['tick'] = True
            result = validator(original, error=lambda _: ValueError('bad'))
            self.assertIs(result, original)
            self.assertEqual(list(result), list(original))
            self.assertIs(type(result['tick']), bool)
            for key, value in original.items():
                self.assertIs(dict(result)[key], value)
            converted = convert(original, shape, error=lambda _: ValueError('bad'))
            self.assertIsNot(converted, original)
            self.assertNotIn('extra', converted)
            for key in shape.__required_keys__ - {'tick'}:
                self.assertIs(type(dict(result)[key]), int)
            for invalid in (None, {}, {**original, 'tick': 'bad'}):
                with self.subTest(shape=shape, invalid=invalid), self.assertRaisesRegex(ValueError, '^bad$') as caught:
                    _ = validator(invalid, error=lambda _: ValueError('bad'))
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(caught.exception.__suppress_context__)

    def test_decode_rejects_nonfinite_tokens_json_loads_accepts(self) -> None:
        for raw in ('NaN', 'Infinity', '-Infinity', '1e400'):
            with self.subTest(raw=raw):
                parsed = loads(raw)
                if not isinstance(parsed, float):
                    self.fail('json.loads must return a float')
                self.assertFalse(math.isfinite(parsed))
                self.assertFalse(math.isfinite(convert(parsed, float, error=lambda _: ValueError('bad'))))
                with self.assertRaisesRegex(ValueError, '^nonfinite$'):
                    _ = decode(raw, float, error=lambda _: ValueError('nonfinite'))

    def test_surrogate_encoding_failure_is_mapped(self) -> None:
        raw = '"\ud800"'
        self.assertEqual(loads(raw), '\ud800')
        with self.assertRaisesRegex(ValueError, '^encoding$'):
            _ = decode(raw, str, error=lambda _: ValueError('encoding'))

    def test_strict_conversion_rejects_coercion_but_keeps_big_ints(self) -> None:
        with self.assertRaisesRegex(ValueError, '^strict$'):
            _ = convert('2', int, error=lambda _: ValueError('strict'))
        with self.assertRaisesRegex(ValueError, '^strict$'):
            _ = convert({'number': True}, Shape, error=lambda _: ValueError('strict'))
        self.assertEqual(convert(10**400, int, error=lambda _: ValueError('strict')), 10**400)
        self.assertIs(type(convert(2, float, error=lambda _: ValueError('strict'))), float)
