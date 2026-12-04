"""Checkpoint serialization rejects dataclasses without a matching wire type."""
import json
import unittest
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfoNotFoundError

from monitor.core.detectors import Adopted, Measurement
from monitor.core.state import Stateful, decode, dumps, encode


# Give json.loads an honest object return type.
parse_json: Callable[[str], object] = json.loads


@dataclass(frozen=True)
class OtherState:
    count: int


@dataclass(frozen=True)
class ExtendedAdopted(Adopted):
    extra: int = 1


class Holder(Stateful):
    def __init__(self, value: OtherState) -> None:
        self.value: OtherState = value


def parameters() -> Adopted:
    return Adopted(linkage_min=.6, linkage_buyers=12, capture_rule='ratio')


class CoreStateTests(unittest.TestCase):
    def test_decode_datetime_exact_errors(self) -> None:
        timestamp: str = '2026-01-01T00:00:00+00:00'
        cases: tuple[tuple[object, Exception], ...] = (
            ({'$datetime': 5, 'zone': None, 'fold': 0},
                TypeError('fromisoformat: argument must be str')),
            ({'$datetime': None, 'zone': None, 'fold': 0},
                TypeError('fromisoformat: argument must be str')),
            ({'$datetime': 'nope', 'zone': None, 'fold': 0},
                ValueError("Invalid isoformat string: 'nope'")),
            ({'$datetime': timestamp, 'fold': 0}, KeyError('zone')),
            ({'$datetime': timestamp, 'zone': 5, 'fold': 0},
                TypeError('expected str, bytes or os.PathLike object, not int')),
            ({'$datetime': timestamp, 'zone': 'Nowhere/X', 'fold': 0},
                ZoneInfoNotFoundError('No time zone found with key Nowhere/X')),
            ({'$datetime': timestamp, 'zone': ['a'], 'fold': 0},
                TypeError("unhashable type: 'list'")),
            ({'$datetime': timestamp, 'zone': None}, KeyError('fold')),
            ({'$datetime': timestamp, 'zone': None, 'fold': 2},
                ValueError('fold must be either 0 or 1')),
            ({'$datetime': timestamp, 'zone': None, 'fold': '1'},
                TypeError("'str' object cannot be interpreted as an integer")),
            ({'$datetime': timestamp, 'zone': None, 'fold': None},
                TypeError("'NoneType' object cannot be interpreted as an integer")),
            ({'$datetime': timestamp, 'zone': None, 'fold': 1.0},
                TypeError("'float' object cannot be interpreted as an integer")),
        )
        payload: object
        expected: Exception
        for payload, expected in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(type(expected)) as caught:
                    _ = decode(payload)
                self.assertIs(type(caught.exception), type(expected))
                self.assertEqual(str(caught.exception), str(expected))
                self.assertEqual(caught.exception.args, expected.args)

    def test_decode_datetime_accepts_falsy_zones_and_boolean_fold(self) -> None:
        cases: tuple[tuple[object, object, int], ...] = (
            ('', 0, 0), (0, 0, 0), (None, True, 1),
        )
        zone: object
        fold: object
        expected_fold: int
        for zone, fold, expected_fold in cases:
            with self.subTest(zone=zone, fold=fold):
                payload: dict[str, object] = {
                    '$datetime': '2026-01-01T00:00:00+00:00',
                    'zone': zone, 'fold': fold,
                }
                restored: object = decode(payload)
                self.assertIs(type(restored), datetime)
                if not isinstance(restored, datetime):
                    self.fail('datetime tag must decode to a datetime')
                self.assertEqual(restored, datetime(2026, 1, 1, tzinfo=timezone.utc))
                self.assertEqual(restored.fold, expected_fold)

    def test_decode_tuple_iterable_values(self) -> None:
        cases: tuple[tuple[object, tuple[str, ...]], ...] = (
            ('ab', ('a', 'b')), ({'a': 1}, ('a',)),
        )
        tag: object
        expected: tuple[str, ...]
        for tag, expected in cases:
            with self.subTest(tag=tag):
                restored: object = decode({'$tuple': tag})
                self.assertIs(type(restored), tuple)
                self.assertEqual(restored, expected)
        with self.assertRaises(TypeError) as caught:
            _ = decode({'$tuple': 5})
        self.assertIs(type(caught.exception), TypeError)
        self.assertEqual(str(caught.exception), "'int' object is not iterable")
        self.assertEqual(caught.exception.args, ("'int' object is not iterable",))

    def test_decode_adopted_exact_errors_and_defaults(self) -> None:
        cases: tuple[tuple[object, str], ...] = (
            ([], 'monitor.core.detectors.Adopted() argument after ** must be a mapping, not list'),
            (5, 'monitor.core.detectors.Adopted() argument after ** must be a mapping, not int'),
            ('x', 'monitor.core.detectors.Adopted() argument after ** must be a mapping, not str'),
            (None, 'monitor.core.detectors.Adopted() argument after ** must be a mapping, not NoneType'),
            ({'nope': 1}, "Adopted.__init__() got an unexpected keyword argument 'nope'"),
            ({1: 2}, 'keywords must be strings'),
        )
        tag: object
        message: str
        for tag, message in cases:
            with self.subTest(tag=tag):
                with self.assertRaises(TypeError) as caught:
                    _ = decode({'$adopted': tag})
                self.assertIs(type(caught.exception), TypeError)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(caught.exception.args, (message,))
        restored: object = decode({'$adopted': {}})
        self.assertIs(type(restored), Adopted)
        self.assertEqual(restored, Adopted())

    def test_stateful_data_preserves_dict_update_successes(self) -> None:
        cases: tuple[tuple[object, dict[str, object]], ...] = (
            ([['x', 1], ['y', 2]], {'x': 1, 'y': 2}),
            (['ab'], {'a': 'b'}),
            ({'x': 1}, {'x': 1}),
        )
        data: object
        expected: dict[str, object]
        for data, expected in cases:
            with self.subTest(data=data):
                state: dict[str, object] = {'version': 1, 'type': 'Holder', 'data': data}
                restored: Holder = Holder.from_state(state)
                self.assertIs(type(restored), Holder)
                self.assertEqual(vars(restored), expected)

    def test_stateful_data_preserves_dict_update_exact_errors(self) -> None:
        cases: tuple[tuple[object, Exception], ...] = (
            (5, TypeError("'int' object is not iterable")),
            (None, TypeError("'NoneType' object is not iterable")),
            ('ab', ValueError('dictionary update sequence element #0 has length 1; 2 is required')),
            ([1], TypeError('cannot convert dictionary update sequence element #0 to a sequence')),
        )
        data: object
        expected: Exception
        for data, expected in cases:
            with self.subTest(data=data):
                state: dict[str, object] = {'version': 1, 'type': 'Holder', 'data': data}
                with self.assertRaises(type(expected)) as caught:
                    _ = Holder.from_state(state)
                self.assertIs(type(caught.exception), type(expected))
                self.assertEqual(str(caught.exception), str(expected))
                self.assertEqual(caught.exception.args, expected.args)

    def test_adopted_wire_format_and_json_round_trip(self) -> None:
        value: Adopted = parameters()
        encoded: object = encode(value)
        self.assertEqual(encoded, {'$adopted': asdict(value)})
        text: str = dumps(encoded)
        self.assertEqual(text,
            '{"$adopted":{"linkage_min":0.6,"linkage_buyers":12,'
            + '"source_stale_minutes":10,"latency_min_deliveries":5,'
            + '"pageview_expected_min":200,"capture_p1_orders":20,'
            + '"recovery_ticks":3,"delivery_failure_minutes":15,'
            + '"delivery_failure_attempts":3,"capture_rule":"ratio",'
            + '"capture_confidence":0.9,"capture_floor":0.75}}')
        loaded: object = parse_json(text)
        restored: object = decode(loaded)
        self.assertIs(type(restored), Adopted)
        self.assertEqual(restored, value)

    def test_other_dataclass_is_rejected_at_top_level_and_nested(self) -> None:
        value: OtherState = OtherState(count=7)
        payloads: dict[str, object] = {
            'top-level': value,
            'dict': {'value': value},
            'list': [value],
            'tuple': (value,),
            'mixed': {'values': [(value,)]},
        }
        name: str
        payload: object
        for name, payload in payloads.items():
            with self.subTest(container=name):
                with self.assertRaisesRegex(TypeError,
                        'cannot encode dataclass OtherState in state'):
                    _ = encode(payload)

    def test_adopted_subclass_is_rejected(self) -> None:
        value: ExtendedAdopted = ExtendedAdopted(extra=9)
        with self.assertRaisesRegex(TypeError,
                'cannot encode dataclass ExtendedAdopted in state'):
            _ = encode(value)

    def test_dataclass_classes_are_rejected_with_their_names(self) -> None:
        classes: tuple[type[OtherState] | type[Adopted], ...] = (
            OtherState, Adopted, ExtendedAdopted)
        cls: type[OtherState] | type[Adopted]
        for cls in classes:
            with self.subTest(dataclass=cls.__name__):
                with self.assertRaisesRegex(TypeError,
                        f'cannot encode dataclass {cls.__name__} in state'):
                    _ = encode(cls)

    def test_stateful_rejects_other_dataclass_attribute(self) -> None:
        holder: Holder = Holder(OtherState(count=7))
        with self.assertRaisesRegex(TypeError,
                'cannot encode dataclass OtherState in state'):
            _ = holder.to_state()

    def test_measurement_parameters_survive_checkpoint_json_round_trip(self) -> None:
        original: Measurement = Measurement(parameters())
        state: object = original.to_state()
        loaded: object = parse_json(dumps(state))
        restored: Measurement = Measurement.from_state(loaded)
        self.assertIs(type(restored.parameters), Adopted)
        self.assertEqual(restored.parameters, original.parameters)


if __name__ == '__main__':
    _ = unittest.main()
