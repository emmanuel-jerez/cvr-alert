"""Versioned JSON values, including civil timezone and repeated-hour identity."""
from dataclasses import asdict, is_dataclass
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Self, TypeGuard, cast
from zoneinfo import ZoneInfo
import json

from monitor.narrowing import is_array, is_object, state_data


if TYPE_CHECKING:
    from .checkpoint_types import EncodedState, RunnerCheckpoint, LoadedRunnerCheckpoint


def _is_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def encode(value: object) -> object:
    if isinstance(value, datetime):
        return {'$datetime': value.isoformat(), 'zone': getattr(value.tzinfo, 'key', None), 'fold': value.fold}
    if _is_tuple(value):
        return {'$tuple': [encode(v) for v in value]}
    if is_dataclass(value):
        from .adopted import Adopted
        if not isinstance(value, Adopted) or type(value) is not Adopted:
            name = value.__qualname__ if isinstance(value, type) else type(value).__qualname__
            raise TypeError(f'cannot encode dataclass {name} in state')
        return {'$adopted': asdict(value)}
    if _is_dict(value):
        return {k: encode(v) for k,v in value.items()}
    if is_array(value):
        return [encode(v) for v in value]
    return value


def decode(value: object) -> object:
    if is_array(value):
        return [decode(v) for v in value]
    if is_object(value):
        if '$datetime' in value:
            # Checkpoint tag boundary: fromisoformat retains natural errors for malformed values.
            at=datetime.fromisoformat(cast(str, value['$datetime']))
            if value['zone']:
                # Checkpoint tag boundary: ZoneInfo retains natural errors for malformed values.
                at=at.astimezone(ZoneInfo(cast(str, value['zone'])))
            # Checkpoint tag boundary: replace retains natural errors and accepts boolean folds.
            return at.replace(fold=cast(int, value['fold']))
        if '$tuple' in value:
            # Checkpoint tag boundary: iteration retains all accepted iterables and natural errors.
            return tuple(decode(v) for v in cast(Iterable[object], value['$tuple']))
        if '$adopted' in value:
            from .adopted import Adopted
            # Checkpoint boundary: preserve the class object and natural keyword-expansion errors.
            tag=cast(Mapping[str, object], value['$adopted'])
            make = cast(Callable[..., Adopted], Adopted)
            return make(**tag)
        return {k:decode(v) for k,v in value.items()}
    return value


class Stateful:
    def to_state(self) -> "EncodedState":
        return {'version': 1, 'type': type(self).__name__, 'data': encode(vars(self))}

    @classmethod
    def from_state(cls, state: object) -> Self:
        data=state_data(state, cls.__name__)
        obj=cls.__new__(cls)
        # Checkpoint data boundary: dict.update retains list-of-pairs support and natural errors.
        obj.__dict__.update(cast(Mapping[str, object], decode(data)))
        return obj


def restore_runner_checkpoint[
    M: Stateful, C: Stateful, I: Stateful, S: "RunnerCheckpoint | LoadedRunnerCheckpoint",
](state: S, measurement_type: type[M], calibration_type: type[C],
  incidents_type: type[I]) -> tuple[M, C, I, S]:
    """Restore the core objects in order; the original encoded wrapper remains unchecked."""
    measurement=measurement_type.from_state(state['measurement'])  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing measurement keeps its native KeyError (or TypeError on a non-dict) here
    calibration=calibration_type.from_state(state['calibration'])  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing calibration keeps its native KeyError (or TypeError on a non-dict) here
    incidents=incidents_type.from_state(state['incidents'])  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing incidents keeps its native KeyError (or TypeError on a non-dict) here
    return measurement,calibration,incidents,state


def dumps(value: object) -> str:
    return json.dumps(value, separators=(',', ':'), allow_nan=False)
