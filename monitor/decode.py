"""Typed msgspec boundaries with caller-owned exception contracts."""
from collections.abc import Callable
from typing import TypedDict, cast
import json

import msgspec

from monitor.narrowing import JSON


type Failure = msgspec.MsgspecError | UnicodeEncodeError
type ErrorMap = Callable[[Failure], Exception]
type Number = bool | int | float


class Health(TypedDict):
    tick: Number
    cart_people_60m: Number
    pageviews_30m: Number
    matched_orders_3h: Number
    buyers_3h: Number
    linked_buyers_3h: Number
    pageview_ingested: Number
    purchase_ingested: Number
    cart_ingested: Number
    purchase_events_3h: Number
    valid_purchase_events_3h: Number
    eg_orders_60m: Number
    orders_3h: Number
    unclassified_orders_3h: Number
    last_order: Number


class Hourly(TypedDict):
    tick: Number
    cohort_all: Number
    cohort: Number
    excl_meta: Number
    excl_screen: Number
    excl_nonus: Number
    conv_eg: Number
    conv_any: Number
    conv_eg_all: Number
    conv_any_all: Number
    traffic_all: Number
    traffic: Number
    protection_diff: Number
    late_events_viewer_people: Number


class Ingestion(TypedDict):
    tick: Number
    pageview_deliveries: Number
    pageview_median_lag_seconds: Number
    purchase_deliveries: Number
    purchase_median_lag_seconds: Number
    cart_deliveries: Number
    cart_median_lag_seconds: Number


def loads(raw: str | bytes | bytearray) -> JSON:
    """Read stdlib JSON without changing its accepted values or exceptions."""
    # json.loads produces JSON-shaped values, including its accepted NaN/inf floats.
    return cast(JSON, json.loads(raw))


def convert[T](value: object, type_: type[T], *, error: ErrorMap) -> T:
    """Convert strictly; every msgspec failure uses the caller's exception."""
    try:
        return msgspec.convert(value, type=type_, strict=True)
    except msgspec.MsgspecError as failure:
        raise error(failure) from None


def decode[T](raw: bytes | str, type_: type[T], *, error: ErrorMap) -> T:
    """Decode strictly. Unlike json.loads, reject NaN/Infinity and overflowing floats.

    Do not replace json.loads on paths that can see these without a user decision.
    json.loads followed by convert or a named validator is the parity-safe route.
    Lone surrogate strings also fail encoding; that failure uses the same mapping.
    """
    try:
        return msgspec.json.decode(raw, type=type_)
    except (msgspec.MsgspecError, UnicodeEncodeError) as failure:
        raise error(failure) from None


def _validate[T](value: JSON, type_: type[T], *, error: ErrorMap) -> T:
    """Validate, then return the original, preserving identity, keys and numbers.

    Targets must use JSON-native types: no datetime, bytes, UUID, Struct, Enum,
    tuple, set, frozenset, NamedTuple or dataclass targets; msgspec may construct
    these from JSON containers, while the original remains a list or dict.
    Use int | float wherever ints occur, or explicitly accept original ints under
    float annotations. Validation must imply the original has the declared type;
    msgspec's converted copy is deliberately discarded.
    """
    _ = convert(value, type_, error=error)
    # Named validators use JSON-native TypedDicts, so validation also types the original.
    return cast(T, value)


def health(value: JSON, *, error: ErrorMap) -> Health:
    """Validate health aggregates without copying their persisted record."""
    return _validate(value, Health, error=error)


def hourly(value: JSON, *, error: ErrorMap) -> Hourly:
    """Validate hourly aggregates without copying their persisted record."""
    return _validate(value, Hourly, error=error)


def ingestion(value: JSON, *, error: ErrorMap) -> Ingestion:
    """Validate ingestion aggregates without copying their persisted record."""
    return _validate(value, Ingestion, error=error)
