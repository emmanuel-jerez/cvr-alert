"""Small, bounded Block Kit primitives shared by the two message documents."""
import re
from collections.abc import Iterable, Iterator, Sequence
from typing import Literal, TypedDict
from .routing import TECH_CONTACT


class PlainText(TypedDict):
    type: Literal['plain_text']
    text: str


class MarkdownText(TypedDict):
    type: Literal['mrkdwn']
    text: str


class HeaderBlock(TypedDict):
    type: Literal['header']
    text: PlainText


class SectionBlock(TypedDict):
    type: Literal['section']
    text: MarkdownText


class ContextBlock(TypedDict):
    type: Literal['context']
    elements: list[MarkdownText]


class DividerBlock(TypedDict):
    type: Literal['divider']


type SlackBlock = HeaderBlock | SectionBlock | ContextBlock | DividerBlock

# Reference URLs supplied for this offline change; live verification is pending.
# https://docs.slack.dev/reference/block-kit/blocks/header-block/
HEADER_LIMIT = 150
# https://docs.slack.dev/reference/block-kit/blocks/section-block/
SECTION_LIMIT = 3000
SECTION_TARGET = 2900  # Leave headroom while splitting at line/word boundaries.
# https://docs.slack.dev/reference/block-kit/composition-objects/text-object/
TEXT_LIMIT = 3000
# https://docs.slack.dev/reference/block-kit/blocks/context-block/
CONTEXT_ELEMENTS = 10
# https://docs.slack.dev/block-kit/ (50 blocks per message)
# https://docs.slack.dev/reference/methods/chat.postMessage/
MESSAGE_LIMIT = 50
BLOCK_BUDGET = MESSAGE_LIMIT - 1  # Keep our layouts strictly below the platform limit.


def no_mentions(value: str) -> str:
    # Untrusted labels/model prose must be escaped before reaching these primitives.
    return re.sub(r'<[@!][^>\n]*(?:>|(?=\n)|$)', lambda match: match[0] if match[0] == f'<@{TECH_CONTACT}>'
                  else match[0].replace('<', '&lt;').replace('>', '&gt;'), value).replace('<!', '&lt;!')


def chunks(value: str, limit: int=SECTION_TARGET) -> Iterator[str]:
    """Keep lines/words together where possible, and never cut links or entities."""
    while len(value) > limit:
        cut = limit
        for match in re.finditer(r'<[^>\n]*>|&(?:amp|lt|gt);', value):
            if match.start() < cut < match.end():
                cut = match.start()
                break
        if not cut:
            raise ValueError('Indivisible Slack token exceeds text limit')
        boundary = value.rfind('\n', 0, cut)
        if boundary < 0:
            boundary = value.rfind(' ', 0, cut)
        if boundary >= 0 and value[:boundary + 1].strip():
            # A space inside a Slack link is not a safe break point.
            candidate = boundary + 1
            if not any(m.start() < candidate < m.end()
                       for m in re.finditer(r'<[^>\n]*>|&(?:amp|lt|gt);', value[:cut])):
                cut = candidate
        if value[:cut].strip():
            yield value[:cut]
        value = value[cut:]
    if value.strip():
        yield value


def header(value: str) -> HeaderBlock:
    value = no_mentions(value)
    if not value.strip():
        raise ValueError('Empty Slack header')
    if len(value) > HEADER_LIMIT:
        value = value[:HEADER_LIMIT - 1] + '…'
    return {'type': 'header', 'text': {'type': 'plain_text', 'text': value}}


def loud_section(owner: str) -> SectionBlock:
    # Only the loud renderer (first posts and loud thread replies) uses this path.
    # Escape content before adding our own ping.
    return {'type':'section', 'text':{'type':'mrkdwn', 'text':'<!here> · '+no_mentions(owner)}}


def sections(lines: Iterable[str]) -> list[SectionBlock]:
    return [{'type': 'section', 'text': {'type': 'mrkdwn', 'text': part}}
            for part in chunks(no_mentions('\n'.join(lines)), min(SECTION_TARGET, SECTION_LIMIT, TEXT_LIMIT))]


def contexts(lines: Iterable[str]) -> list[ContextBlock]:
    elements: list[MarkdownText] = [{'type': 'mrkdwn', 'text': part}
                for line in lines for part in chunks(no_mentions(line), TEXT_LIMIT)]
    return [{'type': 'context', 'elements': elements[i:i + CONTEXT_ELEMENTS]}
            for i in range(0, len(elements), CONTEXT_ELEMENTS)]


def bounded[Blocks: Sequence[object]](blocks: Blocks) -> Blocks:
    # Never silently drop content. Delivery guards send the complete text instead.
    if len(blocks) > BLOCK_BUDGET:
        raise ValueError('Slack block budget exceeded')
    return blocks
