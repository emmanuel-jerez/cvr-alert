"""Drop identifiers and redact free text at every external/persistence boundary."""
import re
from collections.abc import Callable, Mapping
from operator import methodcaller
from typing import TypeGuard, overload
from urllib.parse import urlsplit, urlunsplit

PRIVATE_KEYS = {'person_id', 'distinct_id', 'email', 'ip', '$ip', 'ip_address', 'order_id',
                'order_ids', 'user', 'user_id', 'slack_user_id', 'customer', 'customer_id',
                'uuid', 'events', 'access_token', 'token', 'api_key', 'client_secret'}
ASSIGNMENT = re.compile(
    r'\b(person_id|distinct_id|order_id|email|ip|token|secret|api_key|client_secret|password|authorization)' +
    r'''\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|(?:Bearer\s+|Basic\s+)?[^\s,;<>]+)''',
    re.IGNORECASE)
PATTERNS = [r'<@[^>]+>', r'\b[UW][A-Z0-9]{8,}\b',
            r'[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}', r'\b(?:\d{1,3}\.){3}\d{1,3}\b',
            r'(?<![\w:])(?:[0-9a-fA-F]{0,4}:){2,}[0-9a-fA-F:]{1,4}(?![\w:])',
            r'\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b',
            r'\b\d{10,}\b', r'\b(?:sk-|phx_|phc_|xox[baprs]-|shpat_)[A-Za-z0-9_-]+']


def clean_text(text: str) -> str:
    return _clean_text(text)


def _clean_text(text: object) -> str:
    def clean_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        parsed = urlsplit(raw)
        # Drop credentials, queries and fragments (also Slack's optional link label).
        host = parsed.hostname or ''
        return urlunsplit((parsed.scheme, host, parsed.path, '', ''))
    # A string-pattern substitution returns str or raises its native exception.
    substitute: Callable[..., str] = ASSIGNMENT.sub
    def assignment(match: re.Match[str]) -> str:
        return match[1] + '=[redacted]'
    text = substitute(assignment, text)
    text = re.sub(r'https?://[^\s<>|]+', clean_url, text)
    for pattern in PATTERNS:
        text = re.sub(pattern, '[redacted]', text)
    return text


@overload
def redact(value: str) -> str: ...


# Quoted parameters: typing_noop.py doesn't see PEP 695 type parameters in scope and keeps these stubs.
@overload
def redact[V](value: "dict[str, V]") -> dict[str, object]: ...


@overload
def redact[V](value: "list[V]") -> list[object]: ...


@overload
def redact(value: Mapping[str, object]) -> Mapping[str, object]: ...


@overload
def redact(value: object) -> object: ...


def redact(value: object) -> object:
    if _is_dict(value):
        return {_clean_text(k): redact(v) for k, v in value.items() if _method('lower')(k) not in PRIVATE_KEYS}
    if _is_list(value):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return clean_text(value)
    return value


# Dict keys are unchecked; .lower() must still fail before clean_text on bad keys.
_method: Callable[..., Callable[[object], object]] = methodcaller


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def slack_text(text: str) -> str:
    text = re.sub(r'<@[^>]+>', '', text)
    text = re.sub(r'\b\d{7,}\b', '[redacted]', text)
    return ' '.join(clean_text(text).split())[:300]
