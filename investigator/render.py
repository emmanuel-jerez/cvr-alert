"""One Slack-ready reply rendered from a validated answer; the execution log stays internal."""
from dataclasses import dataclass
from datetime import datetime
from collections.abc import Callable, Iterable, Mapping
import re
from typing import TYPE_CHECKING
from monitor.core.timegrid import PT
from monitor.formatting import clock
from monitor import blocks
from monitor.routing import TECH_CONTACT
from .schema import has_answer_shape, validate
from .jargon import JARGON as JARGON, PLAIN_QUESTION, rewrite_prose

if TYPE_CHECKING:
    from .packet import Packet
    from .schema import ExecutionEntry
    from monitor.blocks import SlackBlock


MEASUREMENT_SUMMARY = ("We're checking the Eye Gel order match rate and whether sales reporting is working normally. "
                       'Unmatched orders have no matching browser purchase event. '
                       'This does not establish a change in sales or funnel performance. Conversion alerts are paused while we check.')
UNKNOWN_SUMMARY = "We're still looking into what caused this alert."


def text(value: object) -> str:
    # Normalize user-visible missing values, including model prose, without Python reprs.
    value = ' '.join(value.split()) if isinstance(value, str) else ''
    value = value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    return re.sub(r'\bNone\b', 'unavailable', value).strip() or '—'


@dataclass
class LikelyClaim:
    claim: str
    confidence: str

    def text(self) -> str:
        return ('Possibly' if self.confidence == 'low' else 'Likely') + ': ' + self.claim

    def block_line(self) -> str:
        return '*' + ('Possibly' if self.confidence == 'low' else 'Likely') + '*: ' + self.claim


@dataclass
class ReplyDocument:
    title: str
    details: str
    summary: str
    likely: list[LikelyClaim]
    undetermined: list[str]
    actions: list[tuple[str, str]]

    def action_lines(self) -> list[str]:
        return [owner + (': ' if owner else '') + action for owner, action in self.actions]

    def text(self) -> str:
        lines = [self.title, self.summary]
        for heading, items in [('What it likely means', [item.text() for item in self.likely]),
                               ('Still checking', self.undetermined), ('Next steps', self.action_lines())]:
            if items:
                lines += [heading] + ['• ' + line for line in items]
        return blocks.no_mentions('\n'.join(lines + [self.details])) + '\n'

    def blocks(self) -> "list[SlackBlock]":
        result: "list[SlackBlock]" = [blocks.header(self.title)]
        result += blocks.sections(['*' + self.summary + '*'])
        groups = [('What it likely means', [item.block_line() for item in self.likely]),
                  ('Still checking', self.undetermined), ('Next steps', self.action_lines())]
        if any(lines for _, lines in groups):
            result.append({'type': 'divider'})
        for heading, lines in groups:
            if lines:
                result += blocks.contexts([heading])
                result += blocks.sections(['• ' + line for line in lines])
        return blocks.bounded(result + blocks.contexts([self.details]))


def reply_document(answer: object, execution_log: "Iterable[ExecutionEntry | Mapping[str, object]]",
                   packet: "Packet | Mapping[str, object]", transport_meta: Mapping[str, object]) -> ReplyDocument:
    problems = validate(answer, execution_log)
    # For the unchanged plain JSON answers callers pass, an empty validation
    # result implies the shape check succeeds.
    if problems or not has_answer_shape(answer):
        raise ValueError('Cannot render invalid investigation: ' + '; '.join(problems))
    timestamp = transport_meta.get('checked_at') or packet['time']
    if isinstance(timestamp, str):
        at = datetime.fromisoformat(timestamp).astimezone(PT)
    else:
        # Let CPython reject unchecked values with its original natural exception.
        parse: Callable[..., datetime] = datetime.fromisoformat
        at = parse(timestamp).astimezone(PT)
    title = '🔎 What we found'
    details = f'checked {at:%Y-%m-%d} {clock(at)} PT'
    likely: list[LikelyClaim]
    undetermined: list[str]
    actions: list[tuple[str, str]]
    likely, undetermined, actions = [], [], []
    technical = False

    def marketer_text(value: object) -> str | None:
        nonlocal technical
        clean, removed = rewrite_prose(text(value))
        technical = technical or removed
        return clean

    summary = marketer_text(answer['summary'])
    if summary is None:
        summary = MEASUREMENT_SUMMARY if packet['detector'] == 'measurement' else UNKNOWN_SUMMARY
    for item in answer['likely']:
        claim = marketer_text(item['claim'])
        if claim is not None:
            likely.append(LikelyClaim(claim, item['confidence']))
    for item in answer['undetermined']:
        question, removed = rewrite_prose(text(item['question']))
        technical = technical or removed
        if question is None:
            # Validation already accepted this question. Preserve the unknown
            # even when its technical wording cannot safely be translated.
            question = PLAIN_QUESTION
        elif removed and not re.search(r'\?(?:\s|$)', question):
            # A retained statement must not conceal removal of the actual question.
            question += ' ' + PLAIN_QUESTION
        if question not in undetermined:
            undetermined.append(question)
    for item in answer['actions']:
        if item['owner'] in ('analytics', 'storefront on-call', 'monitor on-call'):
            technical = True
        else:
            action = marketer_text(item['action'])
            if action is not None:
                actions.append((item['owner'].capitalize(), action))
    if technical:
        actions.append(('', f'<@{TECH_CONTACT}> will follow up on the technical checks.'))
    return ReplyDocument(title, details, summary, likely, undetermined, actions)


def render(answer: object, execution_log: "Iterable[ExecutionEntry | Mapping[str, object]]",
           packet: "Packet | Mapping[str, object]", transport_meta: Mapping[str, object]) -> str:
    return reply_document(answer, execution_log, packet, transport_meta).text()


def render_blocks(answer: object, execution_log: "Iterable[ExecutionEntry | Mapping[str, object]]",
                  packet: "Packet | Mapping[str, object]", transport_meta: Mapping[str, object]) -> "list[SlackBlock]":
    return reply_document(answer, execution_log, packet, transport_meta).blocks()
