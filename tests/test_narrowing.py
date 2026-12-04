"""Behavior parity for the shared typing helpers."""
import unittest
from collections.abc import Callable, Mapping, Sequence

from monitor.core.state import Stateful
from monitor.narrowing import JSON, JSONInput, is_array, is_object, state_data


class Holder(Stateful):
    def __init__(self, x: int = 0) -> None:
        self.x: int = x


class NarrowingTests(unittest.TestCase):
    def test_json_input_accepts_specific_container_types(self) -> None:
        counts: dict[str, int] = {'x': 1}
        names: list[str] = ['text']
        object_input: JSONInput = counts
        array_input: JSONInput = names
        self.assertIs(object_input, counts)
        self.assertIs(array_input, names)

    def test_container_guards_and_narrowed_operations(self) -> None:
        cases: tuple[tuple[object, bool, bool], ...] = (
            ({'x': 1}, True, False),
            ({1: 'unchecked key'}, True, False),
            ([1], False, True),
            ('text', False, False),
            (1, False, False),
            (None, False, False),
            (True, False, False),
            ((1,), False, False),
        )
        for value, object_expected, array_expected in cases:
            with self.subTest(value=value):
                self.assertIs(is_object(value), object_expected)
                self.assertIs(is_array(value), array_expected)
        object_value: object = {'x': 1}
        if not is_object(object_value):
            self.fail('JSON object must pass the guard')
        self.assertEqual(list(object_value.items()), [('x', 1)])
        array_value: object = [1]
        if not is_array(array_value):
            self.fail('JSON array must pass the guard')
        self.assertEqual(list(array_value), [1])

    def test_json_guards_preserve_json_container_types(self) -> None:
        def check(value: JSON) -> None:
            if is_object(value):
                json_object: dict[str, JSON] = value
                self.assertEqual(json_object, {'x': 1})
            elif is_array(value):
                json_array: list[JSON] = value
                self.assertEqual(json_array, ['text'])
            else:
                self.fail('expected a JSON object or array')

        check({'x': 1})
        check(['text'])

    def test_object_guards_narrow_to_read_only_containers(self) -> None:
        def check(value: object) -> None:
            if is_object(value):
                object_dict: Mapping[str, object] = value
                self.assertEqual(object_dict, {'x': (1,)})
            elif is_array(value):
                object_list: Sequence[object] = value
                self.assertEqual(object_list, [(1,)])
            else:
                self.fail('expected an object dict or list')

        check({'x': (1,)})
        check([(1,)])

    def test_state_data_and_from_state_literal_outcomes(self) -> None:
        cases: tuple[tuple[object, Exception | None], ...] = (
            (None, AttributeError("'NoneType' object has no attribute 'get'")),
            (True, AttributeError("'bool' object has no attribute 'get'")),
            (1, AttributeError("'int' object has no attribute 'get'")),
            (1.5, AttributeError("'float' object has no attribute 'get'")),
            ('text', AttributeError("'str' object has no attribute 'get'")),
            ([], AttributeError("'list' object has no attribute 'get'")),
            ([1], AttributeError("'list' object has no attribute 'get'")),
            ({}, ValueError('unsupported state schema')),
            ({'version': 2, 'type': 'Holder', 'data': {}},
                ValueError('unsupported state schema')),
            ({'version': 1, 'type': 'Other', 'data': {}},
                ValueError('unsupported state schema')),
            ({'version': 1, 'type': 'Holder'}, KeyError('data')),
            ({'version': True, 'type': 'Holder', 'data': {'x': 1}}, None),
            ({'version': 1.0, 'type': 'Holder', 'data': {'x': 1}}, None),
            ({'version': 1, 'type': 'Holder', 'data': {'x': 1}}, None),
        )

        def read_data(state: object) -> object:
            return state_data(state, 'Holder')

        readers: tuple[tuple[str, Callable[[object], object]], ...] = (
            ('state_data', read_data), ('from_state', Holder.from_state),
        )
        state: object
        expected_error: Exception | None
        name: str
        read: Callable[[object], object]
        for state, expected_error in cases:
            for name, read in readers:
                with self.subTest(state=state, reader=name):
                    if expected_error is not None:
                        with self.assertRaises(type(expected_error)) as caught:
                            _ = read(state)
                        self.assertIs(type(caught.exception), type(expected_error))
                        self.assertEqual(str(caught.exception), str(expected_error))
                        self.assertEqual(caught.exception.args, expected_error.args)
                    else:
                        result: object = read(state)
                        if name == 'state_data':
                            if not is_object(state):
                                self.fail('successful case must contain state data')
                            self.assertIs(result, state['data'])
                            self.assertEqual(result, {'x': 1})
                        else:
                            self.assertIs(type(result), Holder)
                            self.assertEqual(vars(result), {'x': 1})


if __name__ == '__main__':
    _ = unittest.main()
