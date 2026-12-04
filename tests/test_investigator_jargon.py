"""Offline render regressions; the overnight fixture is synthetic, aggregate-only."""
import copy
from collections.abc import Sequence
from typing import TYPE_CHECKING, TypeGuard, TypedDict, override
from pathlib import Path
import unittest

from investigator.render import reply_document
from investigator.schema import Answer, ExecutionEntry, validate
from investigator.jargon import JARGON, PLAIN_QUESTION, rewrite_prose
from monitor.decode import convert, loads
from monitor.routing import TECH_CONTACT
from test_slack_blocks import text_elements, text_object


if TYPE_CHECKING:
    from investigator.render import ReplyDocument
    from monitor.blocks import SlackBlock
    from monitor.narrowing import JSON


class OvernightFixture(TypedDict):
    packet: dict[str, object]
    transport_meta: dict[str, object]
    execution_log: list[ExecutionEntry]
    answer: Answer


FIXTURE = Path(__file__).parent / 'fixtures/investigator-overnight-match-rate.json'


def has_fixture_shape(value: "JSON") -> TypeGuard[OvernightFixture]:
    # JSON-native fields are validated, but keep the original and all unknown keys.
    _ = convert(value, OvernightFixture, error=lambda error: AssertionError(str(error)))
    return True


def block_text(layout: "Sequence[SlackBlock]") -> str:
    return '\n'.join(obj['text'] for block in layout if block['type'] != 'divider'
                     for obj in (text_elements(block['elements']) if block['type'] == 'context' else [text_object(block['text'])]))


class InvestigatorJargonTests(unittest.TestCase):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.fixture: OvernightFixture

    @override
    def setUp(self) -> None:
        fixture = loads(FIXTURE.read_text())
        if not has_fixture_shape(fixture):
            self.fail('invalid overnight fixture')
        self.fixture = fixture

    def document(self) -> "ReplyDocument":
        return reply_document(self.fixture['answer'], self.fixture['execution_log'],
                              self.fixture['packet'], self.fixture['transport_meta'])

    def test_overnight_reply_keeps_conclusion_questions_and_actions(self) -> None:
        before = copy.deepcopy(self.fixture)
        self.assertEqual(validate(self.fixture['answer'], self.fixture['execution_log']), [])
        document = self.document()
        self.assertIn('9 of 13 Eye Gel orders', document.summary)
        self.assertTrue(document.likely)
        self.assertEqual(len(document.undetermined), 2)
        for output in (document.text(), block_text(document.blocks())):
            for expected in ('small overnight sample', 'four ordinary thank-you-page misses',
                             'What it likely means', 'Still checking', 'Next steps',
                             'Will order match rate improve as more Eye Gel orders arrive?',
                             'Funnel owner: Watch order match rate', '1:35am PT'):
                self.assertIn(expected, output)
            self.assertIsNone(JARGON.search(output), output)
            self.assertEqual(output.count(f'<@{TECH_CONTACT}>'), 1)
        self.assertEqual(self.fixture, before)

    def test_common_terms_rewrite_without_removal_or_invented_certainty(self) -> None:
        examples = [
            ('Capture may improve for 9 of 13 qualifying orders.',
             'Order match rate may improve for 9 of 13 Eye Gel orders.'),
            ('A cohort of 13 visitors has lower linkage.',
             'A group of 13 visitors has lower connecting purchases to visits.'),
            ('This small overnight cohort may need more orders.',
             'This small overnight group of visitors may need more orders.'),
            ('The high z-score may reflect a SQL query or API delay.',
             'The unusual result may reflect a reporting check or data connection delay.'),
            ('Median ingestion lag is 4 seconds across source reads.',
             'Typical data arrival delay is 4 seconds across reporting checks.'),
            ('Qualifying Eye Gel Shopify orders have order IDs in the schema.',
             'Shopify Eye Gel orders have order references in the data format.'),
        ]
        for original, expected in examples:
            with self.subTest(original=original):
                self.assertEqual(rewrite_prose(original), (expected, False))
                self.assertIsNone(JARGON.search(expected))

    def test_plain_price_bands_and_non_us_visitors_are_allowed(self) -> None:
        original = 'Price bands differ for non-US visitors.'
        self.assertEqual(rewrite_prose(original), (original, False))

    def test_unresolved_sentence_is_removed_without_losing_plain_conclusion(self) -> None:
        original = 'Nine of 13 orders matched. HTTP 400 in posthog_series(t1). More orders may clarify this.'
        self.assertEqual(rewrite_prose(original),
                         ('Nine of 13 orders matched. More orders may clarify this.', True))
        for value in ('z = 3.2', 'z 3.2', 'z-score 3.2', 'p0 = 0.03'):
            with self.subTest(value=value):
                self.assertEqual(rewrite_prose(value), (None, True))

    def test_tool_names_are_filtered_from_replies_and_keep_open_question(self) -> None:
        for name in ('slack_context', 'monitor_rows', 'order_reconciliation', 'ORDER_RECONCILIATION'):
            with self.subTest(name=name):
                self.assertEqual(rewrite_prose(f'Nine of 13 orders matched. Read {name}.'),
                                 ('Nine of 13 orders matched.', True))
                self.fixture['answer']['undetermined'] = [{
                    'question': f'Orders are still flowing. Did {name} explain the misses?',
                    'blocked_by': 'Unavailable.',
                }]
                before = copy.deepcopy(self.fixture)
                document = self.document()
                for output in (document.text(), block_text(document.blocks())):
                    self.assertNotIn(name.lower(), output.lower())
                    self.assertIn('Orders are still flowing. ' + PLAIN_QUESTION, output)
                    self.assertEqual(output.count(f'<@{TECH_CONTACT}>'), 1)
                self.assertEqual(self.fixture, before)

    def test_rewrite_preserves_urls_and_escaped_campaign_mentions(self) -> None:
        original = ('Capture may improve; https://example.test/capture?query=SQL '
                    'belongs to &lt;@U123&gt; &amp; Campaign A.')
        rewritten, removed = rewrite_prose(original)
        self.assertFalse(removed)
        self.assertEqual(rewritten, original.replace('Capture', 'Order match rate', 1))

    def test_all_unrewritable_questions_keep_one_fallback_and_one_emi_tag(self) -> None:
        self.fixture['answer']['undetermined'] = [
            {'question': 'Did posthog_series(t1) explain this?', 'blocked_by': 'Unavailable.'},
            {'question': 'Did monitor_rows t2 explain this?', 'blocked_by': 'Unavailable.'},
        ]
        self.fixture['answer']['actions'] = []
        document = self.document()
        self.assertEqual(document.undetermined, [PLAIN_QUESTION])
        for output in (document.text(), block_text(document.blocks())):
            self.assertIn('Still checking', output)
            self.assertIn(PLAIN_QUESTION, output)
            self.assertEqual(output.count(f'<@{TECH_CONTACT}>'), 1)

    def test_removed_question_keeps_a_question_when_plain_context_survives(self) -> None:
        self.fixture['answer']['undetermined'] = [{
            'question': 'Orders are still flowing. Did posthog_series(t1) explain the misses?',
            'blocked_by': 'Unavailable.',
        }]
        document = self.document()
        for output in (document.text(), block_text(document.blocks())):
            self.assertIn('Orders are still flowing. What else could explain this result?', output)
            self.assertEqual(output.count(f'<@{TECH_CONTACT}>'), 1)

    def test_rewriting_alone_does_not_assign_technical_followup(self) -> None:
        self.fixture['answer']['actions'] = self.fixture['answer']['actions'][:1]
        document = self.document()
        self.assertTrue(document.likely)
        self.assertTrue(document.undetermined)
        for output in (document.text(), block_text(document.blocks())):
            self.assertNotIn('<@', output)


if __name__ == '__main__':
    _ = unittest.main()
