"""PostHog aggregates and Shopify tokens with the adapters' exception order."""
from collections.abc import Iterator, Set
import math
from typing import TypedDict

from monitor import decode
from monitor.decode import Health as Health, Hourly as Hourly, Ingestion as Ingestion, convert, loads
from monitor.http import ReadFailure, DeliveryFailure, posthog_error
from monitor.narrowing import JSON, is_array, is_object


type Scalar = None | bool | int | float | str


type PostHogResult = Health | Hourly | Ingestion | dict[Scalar, JSON]


class AccessToken(TypedDict):
    access_token: str


class TokenExpiry(TypedDict):
    expires_in: int | float


class Token(TypedDict):
    access_token: str
    expires_in: int | float


def _iter(value: JSON) -> Iterator[JSON]:
    if is_array(value) or is_object(value) or isinstance(value, str):
        return iter(value)
    raise TypeError(f"'{type(value).__name__}' object is not iterable")


def _length(value: JSON) -> int:
    if is_array(value) or is_object(value) or isinstance(value, str):
        return len(value)
    raise TypeError(f"object of type '{type(value).__name__}' has no len()")


def _integer(value: JSON) -> int:
    if isinstance(value, (str, int, float)):
        return int(value)
    raise TypeError("int() argument must be a string, a bytes-like object or a real number, "
                    + f"not '{type(value).__name__}'")


def _get(value: JSON, key: str, default: JSON = None) -> JSON:
    if not is_object(value):
        raise AttributeError(f"'{type(value).__name__}' object has no attribute 'get'")
    return value.get(key, default)


def _scalar(value: JSON) -> Scalar:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f"unhashable type: '{type(value).__name__}'")


def posthog(response: JSON, kind: str, cutoff: int, columns: Set[str]) -> PostHogResult:
    """All PostHog checks after HTTP, with persisted aggregate dicts kept intact."""
    rows = _get(response, 'results')
    names = _get(response, 'columns')
    if _get(response, 'error') or not is_array(rows) or not is_array(names):
        backend = posthog_error(response)
        if backend:
            raise DeliveryFailure(kind=backend)
    if (_get(response, 'error') or _get(response, 'hasMore')
            or _get(response, 'has_more') or _get(response, 'is_cached')):
        raise ReadFailure('event query incomplete or cached')
    if not is_array(rows) or not is_array(names):
        raise ReadFailure('event query incomplete')
    if set(_scalar(name) for name in names) != columns or len(set(_scalar(name) for name in names)) != len(names):
        raise ReadFailure('unexpected aggregate schema')
    if any(_length(row) != len(names) for row in rows):
        raise ReadFailure('event query malformed')
    # Schema equality above established string column names in response order.
    string_names: list[str] = []
    for name in names:
        if not isinstance(name, str):
            raise ReadFailure('unexpected aggregate schema')
        string_names.append(name)
    records = [dict(zip(string_names, _iter(row))) for row in rows]
    if kind == 'diagnostics':
        result: dict[Scalar, JSON] = {}
        for record in records:
            # Assignment evaluates json.loads before hashing the dimension.
            raw = record['top']
            if not isinstance(raw, str):
                raise TypeError('the JSON object must be str, bytes or bytearray, '
                                + f'not {type(raw).__name__}')
            top = loads(raw)
            result[_scalar(record['dimension'])] = top
        return result
    if len(records) != 1 or _integer(records[0]['tick']) != cutoff:
        raise ReadFailure('event grid incomplete')
    for value in records[0].values():
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ReadFailure('invalid aggregate value')
    # The preceding loop proved numeric values; isinstance narrows them here.
    if any(isinstance(value, (int, float)) and value < 0
           for key, value in records[0].items() if not key.endswith('_lag_seconds')):
        raise ReadFailure('negative count')
    if kind == 'health':
        return decode.health(records[0], error=lambda _: ReadFailure('unexpected aggregate schema'))
    if kind == 'hourly':
        return decode.hourly(records[0], error=lambda _: ReadFailure('unexpected aggregate schema'))
    return decode.ingestion(records[0], error=lambda _: ReadFailure('unexpected aggregate schema'))


def token(response: JSON) -> Token:
    """Token type/strip, then expiry type/finite/positive, in the original order."""
    access = convert(response, AccessToken, error=lambda _: ReadFailure('invalid access token response'))
    if not access['access_token'].strip():
        raise ReadFailure('invalid access token response')
    expiry = convert(response, TokenExpiry, error=lambda _: ReadFailure('invalid access token expiry'))
    expires = expiry['expires_in']
    if not math.isfinite(expires) or expires <= 0:
        raise ReadFailure('invalid access token expiry')
    # This is a new field-only result, never forwarded as the original response.
    return {'access_token': access['access_token'], 'expires_in': expires}
