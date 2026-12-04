"""Use JSON for values produced or returned: json.loads results and built values.
Use JSONInput for parameters that only read JSON-shaped data: JSON's invariant
dict/list types reject dict[str, int] and list[str]. JSONInput describes shape,
not a promise that json.dumps can serialize every Mapping/Sequence. TypedDicts
fit neither alias; consumers accepting them, such as privacy.redact in step 5.1,
should take Mapping[str, object]. A JSON argument narrows to dict[str, JSON] or
list[JSON]; any other argument narrows to read-only Mapping[str, object] or
Sequence[object]. These helpers preserve runtime behavior.
"""
from collections.abc import Mapping, Sequence
from typing import TypeGuard, overload


# The value shape json.loads produces.
type JSON = None | bool | int | float | str | list[JSON] | dict[str, JSON]
type JSONInput = None | bool | int | float | str | Sequence[JSONInput] | Mapping[str, JSONInput]
# For env: Env | None = None in monitor/slack.py, investigator/runtime.py and investigator/tools.py.
type Env = Mapping[str, str]


@overload
def is_object(value: JSON) -> TypeGuard[dict[str, JSON]]: ...


@overload
def is_object(value: object) -> TypeGuard[Mapping[str, object]]: ...


def is_object(value: object) -> bool:
    """Keys are unchecked; intended for JSON values, whose object keys are str."""
    return isinstance(value, dict)


@overload
def is_array(value: JSON) -> TypeGuard[list[JSON]]: ...


@overload
def is_array(value: object) -> TypeGuard[Sequence[object]]: ...


def is_array(value: object) -> bool:
    return isinstance(value, list)


def state_data(state: object, type_name: str) -> object:
    """Match Stateful.from_state's pre-decode behavior for JSON values and dicts."""
    if not is_object(state):
        raise AttributeError(f"'{type(state).__name__}' object has no attribute 'get'")
    if state.get('version') != 1 or state.get('type') != type_name:
        raise ValueError('unsupported state schema')
    return state['data']
