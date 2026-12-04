"""Offline case runner and transparent substring/tool-call rubric."""
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, TypeGuard
import json
import operator
import os
from .agent import run, CodexTransport, ResponsesTransport, ScriptedTransport, TransportError
from .packet import build, cases, PACKAGE
from .render import render, MEASUREMENT_SUMMARY
from .tools import FixtureToolbox

if TYPE_CHECKING:
    from .agent import RunResult, Transport
    from .packet import Packet
    from .schema import Answer, ExecutionEntry, Owner

    class ExecutionResult(RunResult):
        reply: str


# Only unchecked answer/case JSON goes through these native operations. Their
# results remain object, except str.join/str.__add__, which return strings.
_item: Callable[..., object] = operator.getitem
_iter: Callable[..., Iterator[object]] = iter
_method: Callable[..., Callable[[object], object]] = operator.methodcaller
_join: Callable[..., str] = ' '.join
_or_join: Callable[..., str] = ' or '.join
_prefix: Callable[..., str] = str.__add__
_contains: Callable[[str, object], bool] = operator.contains


def _get(value: object, *args: object) -> object:
    return _method('get', *args)(value)


def _is_dict(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, list)


OUTPUT = PACKAGE / 'output'


def scripted_steps(packet: "Packet") -> list[dict[str, object]]:
    """Deterministic smoke test, not an LLM or evidence of model quality."""
    window = packet['windows']['default']
    if 'replay_source' not in packet:
        # A detector-neutral smoke answer verifies a successful fixture read.
        # Keep canned historical explanations confined to replay cases.
        neutral: "Answer" = {
            'summary': 'The incident cause remains undetermined.',
            'likely': [{'claim': 'Monitor history is available for this window; the cause remains undetermined.',
                        'evidence': ['t1'], 'confidence': 'medium'}],
            'undetermined': [{'question': 'What explains the incident?', 'blocked_by': 'Limited evidence.'}],
            'actions': [{'owner': 'funnel owner', 'action': 'Review the alert and available history.',
                         'why': 'Understand the evidence before deciding next steps.'}],
        }
        return [{'name': 'monitor_rows', 'args': {'window': window}}, {'answer': neutral}]
    args: Mapping[str, object]
    owner: "Owner"
    if packet['detector'] == 'cvr':
        name, args = 'posthog_breakdown', {'dimension': 'utm_campaign', 'window': window}
        claim = ('Scaling - EyeG - Bidcap brought 2,828 of 3,482 visitors, with '
                 + '33 buyers. Its lower conversion rate coincides with the Meta traffic surge.')
        summary = 'The Meta traffic surge coincided with a lower conversion rate.'
        owner, action = 'media buyer', 'Review campaign delivery and placements around 12pm PT.'
    elif packet['detector'] == 'traffic':
        if 'series' not in packet['windows']:
            raise KeyError('series')
        series_window = packet['windows']['series']
        name, args = 'posthog_series', {'metric': 'pageviews', 'window': series_window}
        claim = ('Fewer visitors reached the four landing pages. Reduced ad delivery or a destination '
                 + 'change could explain it; we do not yet know whether ads paused or sent visitors elsewhere.')
        summary = 'Traffic fell on the four landing pages; a destination change is still only a possibility.'
        owner, action = 'media buyer', 'Check landing-page links and campaign delivery during the drop.'
    else:
        name, args = 'posthog_series', {'metric': 'purchase_events_with_valid_order_id', 'window': window}
        summary = MEASUREMENT_SUMMARY
        claim = 'Sales tracking could not connect purchases to orders between 9pm and midnight PT.'
        owner, action = 'analytics', 'Check why purchases are missing from sales reports.'
    evidence = ['t1']
    steps: list[dict[str, object]] = [{'name': name, 'args': args}]
    if packet['detector'] == 'cvr':
        if 'monitor' not in packet['windows']:
            raise KeyError('monitor')
        monitor_window = packet['windows']['monitor']
        steps.append({'name': 'monitor_rows', 'args': {'window': monitor_window}})
        evidence.append('t2')
    answer: "Answer" = {
        'summary': summary,
        'likely': [{'claim': claim, 'evidence': evidence, 'confidence': 'medium'}],
        'undetermined': [{'question': 'Did anything change in the ads, landing page or sales tracking at that time?',
                          'blocked_by': 'Change history and platform access are not recorded.'}],
        'actions': [{'owner': owner, 'action': action, 'why': 'Understand the cause before changing ads.'}],
    }
    return steps + [{'name': 'shopify_changes', 'args': {'window': window}}, {'answer': answer}]


def transport_for(name: str, packet: "Packet") -> "Transport":
    if name == 'codex':
        return CodexTransport()
    if name == 'responses':
        return ResponsesTransport(os.environ.get('OPENAI_API_KEY'))
    return ScriptedTransport(scripted_steps(packet))


def execute(case: str, transport: str) -> "ExecutionResult":
    packet = build(case)
    toolbox = FixtureToolbox(PACKAGE / 'fixtures' / case)
    result: "RunResult"
    try:
        result = run(packet, toolbox, transport_for(transport, packet))
    except TransportError as error:
        result = {'answer': None, 'execution_log': toolbox.execution_log,
                  'transport_meta': {'transport': transport}, 'validation_problems': [str(error)]}
    problems = result['validation_problems']
    reply = render(result['answer'], result['execution_log'], packet, result['transport_meta']) if not problems else ''
    OUTPUT.mkdir(exist_ok=True)
    # Invalidate any old successful reply when this attempt fails.
    _ = (OUTPUT / (case + '-answer.json')).write_text(json.dumps({
        'answer': result['answer'] if not problems else None, 'transport_meta': result['transport_meta'],
        'validation_problems': problems}, indent=2, ensure_ascii=False) + '\n')
    _ = (OUTPUT / (case + '-execution.jsonl')).write_text(''.join(
        json.dumps(e, ensure_ascii=False, sort_keys=True) + '\n' for e in result['execution_log']))
    _ = (OUTPUT / (case + '-reply.txt')).write_text(reply)
    return {**result, 'reply': reply}


def rubric(answer: object, log: "Iterable[ExecutionEntry]",
           rules: object) -> list[tuple[str, bool]]:
    answer = answer if _is_dict(answer) else {}
    claims = answer.get('likely', [])
    text = (str(answer.get('summary', '')) + ' ' + _join(
        item.get('claim', '') for item in _iter(claims) if _is_dict(item))).casefold()
    results: list[tuple[str, bool]] = []
    for expected in _iter(_item(rules, 'must_mention')):
        choices = expected if _is_list(expected) else [expected]
        results.append(('must mention ' + _or_join(choices),
                        any(_contains(text, _method('casefold')(s)) for s in choices)))
    all_text = json.dumps(answer).casefold()
    for forbidden in _iter(_item(rules, 'must_not_mention')):
        results.append((_prefix('must not mention ', forbidden),
                        not _contains(all_text, _method('casefold')(forbidden))))

    def called(requirement: object) -> bool:
        requirement = {'name': requirement} if isinstance(requirement, str) else requirement
        return any(e['status'] == 'ok' and e['name'] == _item(requirement, 'name') and
                   all(e['args'].get(_item(pair, 0)) == _item(pair, 1)  # pyright: ignore[reportArgumentType]  unchecked cases.json rubric argument key value; dict.get keeps its native failure
                       for pair in _iter(_method('items')(_get(requirement, 'args', {})))) for e in log)

    for expected in _iter(_item(rules, 'must_call')):
        choices = expected if _is_list(expected) else [expected]
        results.append(('must call ' + json.dumps(expected, ensure_ascii=False), any(called(c) for c in choices)))
    return results


def evaluate(transport: str, case: str | None = None) -> int:
    report = ['# Incident investigator evaluation', '',
              f'Transport: {transport}. Recorded repository aggregates; no live ecosystem reads or posts.', '',
              'Rubrics check text/tool coverage, not causal truth. Validation also checks evidence ids and language.', '']
    failed = False
    read_cases: Callable[[], object] = cases
    configs = read_cases()
    pairs = list(_iter(_method('items')(configs)))
    if case is not None:
        pairs = [pair for pair in pairs if _item(pair, 0) == case]
        if not pairs:
            raise ValueError('Unknown investigator case: ' + case)
    for pair in pairs:
        # JSON object keys are strings. Use native concatenation so a malformed
        # mocked key keeps the same TypeError as the original progress message.
        case = _prefix('', _item(pair, 0))
        config = _item(pair, 1)
        print('Running ' + case + ' (' + transport + ')', flush=True)
        result = execute(case, transport)
        smoke = transport == 'scripted' and _is_dict(config) and 'intent_file' in config
        grades = ([] if result['validation_problems'] or smoke else
                  rubric(result['answer'], result['execution_log'], _item(config, 'rubric')))
        passed = not result['validation_problems'] and all(ok for _, ok in grades)
        known_gap = not result['validation_problems'] and not smoke and _get(config, 'expect') == 'fail'
        status = ('XPASS' if passed else 'XFAIL') if known_gap else ('PASS' if passed else 'FAIL')
        failed |= passed if known_gap else not passed
        print(status + ' ' + case, flush=True)
        report += ['## ' + case + ': ' + status, '']
        if result['validation_problems']:
            report += ['- SKIP: rubric not run because the answer failed validation']
        elif smoke:
            report += ['- SKIP: scripted intent-case smoke test; validation only, rubric not run']
        else:
            report += [('- PASS: ' if ok else '- FAIL: ') + label for label, ok in grades]
        report += ['', 'Validation problems: ' + ('; '.join(result['validation_problems']) or 'none'), '',
                   '```text', result['reply'].rstrip() or '(no validated reply)', '```', '', 'Tool calls:', '']
        report += ['- ' + e['id'] + ' ' + e['name'] + ' ' + json.dumps(e['args'], sort_keys=True) +
                   ' → ' + e['status'] for e in result['execution_log']] or ['- No calls']
        report += ['']
        # Preserve partial progress if a later local evaluator is interrupted.
        OUTPUT.mkdir(exist_ok=True)
        _ = (OUTPUT / 'report.md').write_text('\n'.join(report))
    return int(failed)
