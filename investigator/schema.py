"""Strict final-answer contract and validation without an SDK or jsonschema dependency."""
from collections.abc import Iterable, Iterator, Mapping, Sequence
import re
from typing import Literal, NotRequired, TypeGuard, TypedDict
from .privacy import redact


type Confidence = Literal['low', 'medium', 'high']
type Owner = Literal['media buyer', 'funnel owner', 'analytics', 'storefront on-call', 'monitor on-call']


class Likely(TypedDict):
    claim: str
    evidence: list[str]
    confidence: Confidence


class Undetermined(TypedDict):
    question: str
    blocked_by: str


class Action(TypedDict):
    owner: Owner
    action: str
    why: str


class Answer(TypedDict):
    summary: str
    likely: list[Likely]
    undetermined: list[Undetermined]
    actions: list[Action]


class ExecutionEntry(TypedDict):
    id: str
    name: str
    args: dict[str, object]
    status: Literal['ok', 'error', 'not_recorded']
    duration_ms: int
    error_code: NotRequired[str]
    retried: NotRequired[Literal[True]]
    result_digest: str


class ObjectSchema(TypedDict):
    type: Literal['object']
    properties: 'dict[str, Schema]'
    required: list[str]
    additionalProperties: bool


class ArraySchema(TypedDict):
    type: Literal['array']
    items: 'Schema'
    minItems: NotRequired[int]
    maxItems: NotRequired[int]


class StringSchema(TypedDict):
    type: Literal['string']
    minLength: NotRequired[int]
    maxLength: NotRequired[int]
    enum: NotRequired[list[str]]


type Schema = ObjectSchema | ArraySchema | StringSchema


def obj(properties: dict[str, Schema]) -> ObjectSchema:
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


STRING: StringSchema = {'type': 'string', 'minLength': 1}
OWNERS: list[str] = ['media buyer', 'funnel owner', 'analytics', 'storefront on-call', 'monitor on-call']
SCHEMA: ObjectSchema = obj({
    'summary': {**STRING, 'maxLength': 300},
    'likely': {'type': 'array', 'maxItems': 5, 'items': obj({
        'claim': STRING, 'evidence': {'type': 'array', 'minItems': 1, 'items': STRING},
        'confidence': {'type': 'string', 'enum': ['low', 'medium', 'high']}})},
    'undetermined': {'type': 'array', 'items': obj({'question': STRING, 'blocked_by': STRING})},
    'actions': {'type': 'array', 'maxItems': 5, 'items': obj({
        'owner': {'type': 'string', 'enum': OWNERS}, 'action': STRING, 'why': STRING})},
})
FORBIDDEN = re.compile(r'\bconfirmed\b|lost\s+sales|wasted\s+spend|revenue\s+lost', re.I)


def _is_dict(value: object) -> TypeGuard[Mapping[object, object]]:
    # Arbitrary keys remain unchecked, just as in the original isinstance check.
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, list)


class _LikelyInput(TypedDict):
    likely: list[object]


class _EvidenceInput(TypedDict):
    evidence: list[object]


def _has_likely(value: Mapping[object, object]) -> TypeGuard[_LikelyInput]:
    return _is_list(value.get('likely'))


def _has_evidence(value: object) -> TypeGuard[_EvidenceInput]:
    return _is_dict(value) and _is_list(value.get('evidence'))


def schema_problems(value: object, schema: Schema, path: str = '$') -> list[str]:
    problems: list[str] = []
    # Preserve the original early KeyError/TypeError for unsupported schema types.
    _ = {'object': dict, 'array': list, 'string': str}[schema['type']]
    if schema['type'] == 'object':
        if not _is_dict(value):
            return [f'{path}: expected object']
        if set(value) != set(schema['properties']):
            problems.append(f'{path}: missing or unexpected fields')
        for key, child in schema['properties'].items():
            if key in value:
                problems += schema_problems(value[key], child, path + '.' + key)
    elif schema['type'] == 'array':
        if not _is_list(value):
            return [f'{path}: expected array']
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', float('inf')):
            problems.append(f'{path}: invalid item count')
        for i, item in enumerate(value):
            problems += schema_problems(item, schema['items'], f'{path}[{i}]')
    else:
        if not isinstance(value, str):
            return [f'{path}: expected string']
        if not value.strip() or len(value) > schema.get('maxLength', float('inf')):
            problems.append(f'{path}: empty or too long')
        if 'enum' in schema and value not in schema['enum']:
            problems.append(f'{path}: invalid choice')
    return problems


def strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif _is_dict(value):
        for v in value.values():
            yield from strings(v)
    elif _is_list(value):
        for v in value:
            yield from strings(v)


def validate(answer: object, execution_log: Iterable[Mapping[str, object]]) -> list[str]:
    problems = schema_problems(answer, SCHEMA)
    if any(FORBIDDEN.search(s) for s in strings(answer)):
        problems.append('forbidden claim language')
    if redact(answer) != answer:
        problems.append('personal data or unsafe text')
    if not _is_dict(answer):
        return problems
    if answer.get('likely') == [] and answer.get('undetermined') == []:
        problems.append('likely and undetermined cannot both be empty')
    entries = {e['id']: e for e in execution_log}
    claims: Sequence[object] = answer.get('likely', []) if _has_likely(answer) else []
    for claim in claims:
        if not _has_evidence(claim):
            continue
        for ref in claim['evidence']:
            if not isinstance(ref, str) or ref not in entries:
                problems.append('unknown evidence id')
            elif entries[ref]['status'] != 'ok':
                problems.append('evidence call did not succeed: ' + ref)
    return problems


def is_answer(value: object, execution_log: Iterable[Mapping[str, object]]) -> TypeGuard[Answer]:
    """Narrow the original answer only after all validation problems are absent.

    Keep hand-written validation: msgspec cannot reproduce the complete ordered
    problem list, and a converted copy would drop unknown persisted fields.
    """
    return not validate(value, execution_log)


def has_answer_shape(value: object) -> TypeGuard[Answer]:
    """Inspect the answer's structure without reading an execution log."""
    return not schema_problems(value, SCHEMA)
