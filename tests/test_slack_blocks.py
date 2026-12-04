"""Offline presentation limits and projections; no Slack service is contacted."""
from datetime import datetime
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, TypeGuard, TypedDict, Unpack, override
import json
import os
import unittest
from unittest.mock import patch

from monitor import blocks
from monitor.routing import TECH_CONTACT
from test_monitor_formatting import MENTION
from investigator.jargon import JARGON
from monitor.formatting import format_blocks, format_message
from monitor.slack import Slack, BLOCK_ERRORS
from monitor.http import DeliveryFailure
from monitor.offline import no_network
from investigator.runtime import InvestigatorSlack
from investigator import packet
from investigator.render import render, render_blocks, reply_document
from investigator.tools import FixtureToolbox, REGISTRY
from test_investigator import answer, ARGS, DIRECTORY, CASE
from monitor.core.timegrid import PT
from monitor.decode import loads
from monitor.narrowing import is_array, is_object
from golden_support import assert_clean_separators
from investigator.schema import has_answer_shape

if TYPE_CHECKING:
    from monitor.formatting import FormattingContext, FormattingIntent, FormattingValues
    from monitor.narrowing import JSON
    from monitor.blocks import SectionBlock
    from investigator.packet import Packet

    class FixtureValues(FormattingValues, total=False):
        z: float

    class EntryChanges(TypedDict, total=False):
        action: str
        severity: str
        mode: str
        context: FormattingContext
        time: int
        incident_start: int | float | None
        late: bool

    class SendOptions(TypedDict, total=False):
        parent: str
        broadcast: bool

    class HTTPOptions(TypedDict, total=False):
        form: bool

    type HTTPCall = tuple[str, dict[str, object], HTTPOptions]

    class TextObject(TypedDict):
        type: str
        text: str


    class FixtureLikely(TypedDict):
        claim: str
        evidence: list[str]
        confidence: str


    class FixtureUndetermined(TypedDict):
        question: str
        blocked_by: str | None


    class FixtureAction(TypedDict):
        owner: str
        action: str
        why: str | None


    class FixtureAnswer(TypedDict):
        summary: str
        likely: list[FixtureLikely]
        undetermined: list[FixtureUndetermined]
        actions: list[FixtureAction]

def is_fixture_likely(value: object) -> bool:
    if not is_object(value):
        return False
    evidence = value.get('evidence')
    return (isinstance(value.get('claim'), str) and isinstance(value.get('confidence'), str)
            and is_array(evidence) and all(isinstance(item, str) for item in evidence))


def is_fixture_undetermined(value: object) -> bool:
    if not is_object(value) or 'blocked_by' not in value:
        return False
    return (isinstance(value.get('question'), str)
            and (value['blocked_by'] is None or isinstance(value['blocked_by'], str)))


def is_fixture_action(value: object) -> bool:
    if not is_object(value) or 'why' not in value:
        return False
    return (isinstance(value.get('owner'), str) and isinstance(value.get('action'), str)
            and (value['why'] is None or isinstance(value['why'], str)))


def is_fixture_answer(value: object) -> "TypeGuard[FixtureAnswer]":
    if not is_object(value) or not isinstance(value.get('summary'), str):
        return False
    likely, undetermined, actions = value.get('likely'), value.get('undetermined'), value.get('actions')
    return (is_array(likely) and all(is_fixture_likely(item) for item in likely)
            and is_array(undetermined) and all(is_fixture_undetermined(item) for item in undetermined)
            and is_array(actions) and all(is_fixture_action(item) for item in actions))


def fixture_answer(value: object) -> "FixtureAnswer":
    # Narrow the original fixture, including malformed suffix cases, without dropping extra keys.
    if is_fixture_answer(value):
        return value
    raise AssertionError('Expected the fixture answer shape')


def entry(detector: str, values: "FixtureValues", **changes: "Unpack[EntryChanges]") -> "FormattingIntent":
    # Same defaults and insertion order as the shared, still-untyped copy fixture.
    return {
        'detector': detector, 'values': values,
        'time': int(datetime(2026, 9, 22, 13, 5, tzinfo=PT).timestamp()),
        'severity': 'P1', 'action': 'initial', 'mode': 'strict', 'context': {},
        **changes,
    }


def required_string(value: object) -> str:
    if isinstance(value, str):
        return value
    raise AssertionError('Expected a string')


def object_mapping(value: object) -> Mapping[str, object]:
    if is_object(value):
        return value
    raise AssertionError('Expected an object')


def is_text_object(value: object) -> "TypeGuard[TextObject]":
    # Keep extra fields so assert_layout still checks forbidden text-object keys.
    return is_object(value) and isinstance(value.get('type'), str) and isinstance(value.get('text'), str)


def text_object(value: object) -> "TextObject":
    if is_text_object(value):
        return value
    raise TypeError('Expected a Slack text object')


def is_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(value, (str, Mapping))


def text_elements(value: object) -> "Sequence[TextObject]":
    if not is_sequence(value):
        raise TypeError('Expected Slack text elements')
    return [text_object(item) for item in value]


def block_string(block: Mapping[str, object]) -> str:
    return text_object(block['text'])['text']


def block_elements(block: Mapping[str, object]) -> "Sequence[TextObject]":
    return text_elements(block['elements'])


def block_text(layout: Sequence[Mapping[str, object]]) -> str:
    return '\n'.join(obj['text'] for block in layout if block['type'] != 'divider'
                     for obj in (block_elements(block) if block['type'] == 'context' else [text_object(block['text'])]))


class LayoutAssertions(unittest.TestCase):
    def assert_layout(self, layout: Sequence[Mapping[str, object]]) -> None:
        assert_clean_separators(self,block_text(layout))
        self.assertGreaterEqual(len(layout), 1)
        self.assertLess(len(layout), 50)
        self.assertNotIn('<@', json.dumps(layout).replace(MENTION,''))
        self.assertNotIn('<!', json.dumps(layout).replace('<!here>', ''))
        for index, block in enumerate(layout):
            if block['type'] == 'header':
                self.assertEqual(text_object(block['text'])['type'], 'plain_text')
                self.assertLessEqual(len(block_string(block)), 150)
                continue
            if block['type'] == 'divider':
                self.assertEqual(block, {'type': 'divider'})
                self.assertLess(index, len(layout) - 1)
                self.assertEqual(layout[index - 1]['type'], 'section')
                self.assertIn(layout[index + 1]['type'], ('section', 'context'))
                continue
            self.assertIn(block['type'], ('section', 'context'))
            self.assertNotIn('fields', block)
            objects = text_elements(block['elements']) if block['type'] == 'context' else [text_object(block['text'])]
            if block['type'] == 'context':
                self.assertLessEqual(len(objects), 10)
            for obj in objects:
                self.assertEqual(obj['type'], 'mrkdwn')
                self.assertNotIn('verbatim', obj)
                self.assertTrue(obj['text'].strip())
                self.assertLessEqual(len(obj['text']), 3000)


class MonitorBlocksTests(LayoutAssertions):
    def test_three_tiers_and_only_loud_initials_ping(self) -> None:
        cases: "tuple[tuple[str, FixtureValues, str, bool, str], ...]" = (
            ('order_outage', {}, 'P1', True, 'Possible checkout issue'),
            ('measurement', {'reasons':['source_unavailable']}, 'P1', True, 'Sales tracking down'),
            ('cvr', {'direction':'low'}, 'P2', True, 'Conversion rate LOW'),
            ('cvr', {'direction':'high'}, 'P2', False, 'Conversion rate up'),
            ('cvr', {}, 'P2', False, 'Conversion rate changed'),
            ('traffic', {'direction':'collapse'}, 'P2', False, 'Traffic down'),
            ('traffic', {'direction':'surge'}, 'P2', False, 'Traffic up'),
            ('measurement', {'reasons':['pageview_loss_availability_check']}, 'P2', False, 'Page views low'),
            ('monitor_read', {}, 'P1', False, "Monitor can't read its data"),
            ('watchdog', {}, 'P1', False, 'Monitor issue'),
        )
        for detector, values, severity, loud, title in cases:
            for action in ('initial', 'update', 'thread_update', 'attach', 'escalation', 'recovery'):
                for late in (False, True):
                    with self.subTest(detector=detector, action=action, late=late):
                        value = entry(detector, values, severity=severity, action=action, late=late)
                        layout = format_blocks(value)
                        self.assert_layout(layout)
                        text = format_message(value)
                        assert_clean_separators(self,text)
                        self.assertEqual(block_text(layout), text)
                        promoted=(action=='escalation' and severity=='P1' and detector in ('measurement','order_outage')
                            or action=='attach' and detector=='cvr' and values.get('direction')=='low')
                        self.assertEqual(text.count('<!here>'),int((loud and action=='initial' and not late) or promoted))
                        self.assertNotIn('<!channel>', text)
                        self.assertNotIn('P1', text)
                        self.assertNotIn('P2', text)
                        self.assertNotIn('Eye Gel funnel', text)
                        self.assertFalse(any(b['type']=='divider' for b in layout))
                        if action=='initial':
                            self.assertIn(title, text)
                            self.assertEqual([b['type'] for b in layout],
                                (['header', 'section', 'section'] if loud else ['section']) + (['context'] if late else []))
                            if not loud:self.assertEqual(len(text.splitlines()), 2+int(late))
                        elif promoted:
                            self.assertEqual([b['type'] for b in layout],['header','section','section'])
                            self.assertEqual(' · delayed, checked 1:05pm PT' in text,late)
                        else:
                            self.assertEqual([b['type'] for b in layout], ['section'])
                            self.assertEqual(len(text.splitlines()), 1)
                            self.assertEqual(text.endswith(' · delayed, checked 1:05pm PT'), late)

    def test_loud_policy_truth_table(self) -> None:
        from monitor.formatting import is_loud
        cases=(
            ('cvr','low','P2',('initial','attach')),
            ('cvr','high','P2',()),('cvr',None,'P2',()),
            ('traffic','surge','P2',()),('traffic','collapse','P2',()),
            ('measurement',None,'P1',('initial','escalation')),
            ('measurement',None,'P2',()),('measurement',None,None,()),
            ('order_outage',None,'P1',('initial','escalation')),
            ('order_outage',None,'P2',('initial',)),
            ('watchdog',None,'P1',()),('monitor_read',None,None,()),
        )
        for detector,direction,severity,actions in cases:
            for action in ('initial','attach','update','thread_update','escalation','recovery'):
                for late in (False,True):
                    value=entry(detector,{'direction':direction},action=action,late=late)
                    value['severity']=severity
                    with self.subTest(detector=detector,action=action,severity=severity,late=late):
                        self.assertEqual(is_loud(value),action in actions and not (late and action=='initial'))

    def test_measurement_without_explicit_p1_uses_fyi_layout_and_never_pings(self) -> None:
        from monitor.formatting import is_loud
        for severity in (None,'P2','missing'):
            value=entry('measurement',{'reasons':['capture_below_floor']})
            if severity=='missing':del value['severity']
            else:value['severity']=severity
            with self.subTest(severity=severity):
                self.assertFalse(is_loud(value))
                self.assertEqual([b['type'] for b in format_blocks(value)],['section'])
                self.assertTrue(format_message(value).startswith('🧪 *Low order match rate · Eye Gel*'))
                self.assertNotIn('<!here>',format_message(value))
                self.assertEqual(block_text(format_blocks(value)),format_message(value))

    def test_loud_escalation_and_cvr_attach_reuse_initial_facts_with_elapsed(self) -> None:
        cases: "tuple[tuple[str, FixtureValues, str, str, str], ...]" = (
            ('measurement',{'reasons':['capture_below_floor'],'capture':0,'orders_3h':20,'matched_orders_3h':0},
             'P1','escalation','Low order match rate'),
            ('order_outage',{'cart_people_60m':45,'orders_60m':0},'P1','escalation','Possible checkout issue'),
            ('cvr',{'direction':'low','cohort':4000,'converted':84,'p0':.036},'P2','attach','Conversion rate LOW'),
        )
        for detector,values,severity,action,title in cases:
            initial=entry(detector,values,severity=severity)
            reply=entry(detector,values,severity=severity,action=action,incident_start=initial['time']-900)
            text=format_message(reply)
            self.assertTrue(text.startswith(f'🚨 ACTION NEEDED: {title} · Eye Gel'))
            self.assertEqual(text.splitlines()[1],format_message(initial).splitlines()[1])
            if detector=='order_outage':
                self.assertTrue(text.splitlines()[2].endswith(" · Cart activity alone doesn't prove checkout is down."))
                self.assertIn(' · 15 min after the first alert · Cart activity',text)
            else:
                self.assertEqual(text.splitlines()[2],format_message(initial).splitlines()[2].rstrip('.')+' · 15 min after the first alert')
            self.assertEqual(text.count('<!here>'),1)
            self.assertEqual([b['type'] for b in format_blocks(reply)],['header','section','section'])
            self.assertEqual(block_text(format_blocks(reply)),text)

    def test_loud_thread_elapsed_omits_subminute_ages_and_has_clean_punctuation(self) -> None:
        cases: "tuple[tuple[str, FixtureValues, str], ...]"=(
            ('measurement',{'reasons':['source_unavailable']},'escalation'),
            ('order_outage',{'orders_60m':0,'cart_people_60m':30},'escalation'),
            ('cvr',{'direction':'low'},'attach'),
        )
        for detector,values,action in cases:
            value=entry(detector,values,action=action)
            baseline=format_message(value).splitlines()[2]
            ending=" · Cart activity alone doesn't prove checkout is down." if detector=='order_outage' else ''
            if ending:baseline=baseline.removesuffix(ending)
            for seconds in (0,1,59,60,900):
                value['incident_start']=value['time']-seconds
                with self.subTest(detector=detector,seconds=seconds):
                    expected=baseline if seconds<60 else baseline.rstrip('.')+f' · {seconds//60} min after the first alert'
                    text=format_message(value)
                    self.assertEqual(text.splitlines()[2],expected+ending)
                    self.assertNotIn('. · ',text)
                    self.assertEqual(block_text(format_blocks(value)),text)

    def test_late_loud_initial_keeps_owner_without_a_channel_ping(self) -> None:
        value=entry('measurement',{'reasons':['source_unavailable']},late=True)
        text=format_message(value)
        self.assertTrue(text.startswith('🚨 ACTION NEEDED: Sales tracking down · Eye Gel'))
        self.assertIn(MENTION+' is looking into it · ',text)
        self.assertNotIn('<!here>',text)
        self.assertIn('_Delayed alert about the 2026-09-22 1:05pm PT check_',text)
        self.assertEqual(block_text(format_blocks(value)),text)

    def test_every_initial_tier_keeps_ordered_late_and_comparison_context(self) -> None:
        cases: "tuple[tuple[str, FixtureValues, str], ...]" = (
            ('cvr',{'direction':'low'},'P2'),('cvr',{'direction':'high'},'P2'),
            ('traffic',{'direction':'collapse'},'P2'),('order_outage',{},'P1'),
            ('measurement',{'reasons':['source_unavailable']},'P1'),
            ('measurement',{'reasons':['capture_below_floor']},'P2'),
            ('monitor_read',{},'P1'),('watchdog',{},'P1'),
        )
        for detector,values,severity in cases:
            for mode,label in (('any_purchase','includes purchases of any product'),
                               ('strict_short','uses only six days of history')):
                for late in (False,True):
                    with self.subTest(detector=detector,mode=mode,late=late):
                        value=entry(detector,values,severity=severity,mode=mode,late=late)
                        layout=format_blocks(value)
                        self.assert_layout(layout)
                        notes=(['_Delayed alert about the 2026-09-22 1:05pm PT check_'] if late else [])
                        notes.append(f'_COMPARISON · {label}; different from the live Eye Gel measure_')
                        self.assertEqual(layout[-len(notes):],[{'type':'context','elements':[{'type':'mrkdwn','text':note}]} for note in notes])
                        self.assertEqual(format_message(value).splitlines()[-len(notes):],notes)
                        self.assertEqual(block_text(layout),format_message(value))
                        for action in ('thread_update','escalation','recovery'):
                            value['action']=action
                            promoted=action=='escalation' and severity=='P1' and detector in ('measurement','order_outage')
                            self.assertEqual(len(format_blocks(value)),3 if promoted else 1)
                            self.assertNotIn('COMPARISON',format_message(value))
                            self.assertEqual(' · delayed, checked 1:05pm PT' in format_message(value),late)

    def test_delayed_thread_reply_names_the_check_time(self) -> None:
        value=entry('cvr',{'direction':'high'},action='thread_update',late=True)
        text=format_message(value)
        self.assertTrue(text.endswith(' · delayed, checked 1:05pm PT'))
        self.assertEqual(block_text(format_blocks(value)),text)

    def test_campaign_mentions_escape_on_the_only_remaining_diagnostics_path(self) -> None:
        value = entry('traffic', {'direction':'collapse'}, action='attach', context={
            'traffic':{'direction':'collapse'},
            'diagnostics':{'utm_campaign':[['<@U123> <!here> <!channel>', 10, 1]]}})
        text = format_message(value)
        self.assertEqual(len(text.splitlines()), 2)
        self.assertIn('led by campaign', text)
        self.assertIn('&lt;!here&gt; &lt;!channel&gt;', text)
        self.assertNotIn('<!', text)
        self.assertEqual(block_text(format_blocks(value)), text)
        value['context'] = {'traffic':{'direction':'collapse'}}
        self.assertEqual(len(format_message(value).splitlines()), 1)

    def test_oversized_loud_facts_split_and_budget_keeps_full_fallback(self) -> None:
        value = entry('measurement', {'reasons':['source_unavailable'] * 3000})
        with self.assertRaises(ValueError):
            _ = format_blocks(value)
        self.assertEqual(format_message(value).lower().count('latest reporting data missing or incomplete'), 3000)


class PrimitiveTests(unittest.TestCase):
    def test_header_truncation_keeps_unicode_and_maximum(self) -> None:
        self.assertEqual(blocks.header('🔴' * 150)['text']['text'], '🔴' * 150)
        self.assertEqual(blocks.header('🔴' * 151)['text']['text'], '🔴' * 149 + '…')

    def test_splits_keep_links_entities_and_all_characters(self) -> None:
        for value in ('a' * 2900 + '&amp;' + 'b' * 2900,
                      'a' * 2898 + '<https://example.test|long label>' + 'b' * 3000,
                      'word ' * 1500, '界' * 7000):
            parts = list(blocks.chunks(value))
            self.assertEqual(''.join(parts), value)
            self.assertTrue(all(len(part) <= 2900 for part in parts))
            self.assertTrue(all(part.count('<') == part.count('>') for part in parts))
            self.assertFalse(any(part.endswith(('&', '&a', '&am', '&amp')) for part in parts))
        with self.assertRaises(ValueError):
            _ = list(blocks.chunks('<https://example.test|' + 'x' * 3000 + '>'))

    def test_whitespace_chunks_never_become_text_objects(self) -> None:
        value = 'a' * 2900 + ' ' + 'b' * 3000
        parts = list(blocks.chunks(value))
        self.assertEqual(''.join(parts), value)
        self.assertTrue(all(part.strip() for part in parts))
        self.assertEqual(list(blocks.chunks('x' * 2899 + ' ' + '\n' * 3000)), ['x' * 2899 + ' '])
        self.assertEqual(blocks.sections([' ', '\n']), [])
        self.assertEqual(blocks.contexts(['', ' ', '\t']), [])
        with self.assertRaises(ValueError):
            _ = blocks.header(' ')

    def test_line_boundaries_keep_each_lines_bold_markers_together(self) -> None:
        lines = ['*Observed:* ' + 'x' * 1400, '*Likely:* ' + 'y' * 1600, '*Confirmed:* —']
        layout = blocks.sections(lines)
        parts = [block['text']['text'] for block in layout]
        self.assertEqual(''.join(parts), '\n'.join(lines))
        self.assertTrue(all(part.count('*') % 2 == 0 for part in parts))
        for line in lines:
            self.assertTrue(any(line in part for part in parts))

    def test_context_text_and_element_limits_and_budget(self) -> None:
        layout = blocks.contexts(['x' * 6001] + ['coverage'] * 10)
        self.assertEqual([len(block_elements(b)) for b in layout], [10, 3])
        self.assertTrue(all(len(e['text']) <= 3000 for b in layout for e in block_elements(b)))
        self.assertEqual(blocks.bounded([dict[str, object]()] * 49), [{}] * 49)
        with self.assertRaises(ValueError):
            _ = blocks.bounded([dict[str, object]()] * 50)


class InvestigatorBlocksTests(LayoutAssertions):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.packet: "Packet"
        self.box: FixtureToolbox
        self.answer: "FixtureAnswer"
        self.meta: dict[str, str]

    @override
    def setUp(self) -> None:
        self.packet = packet.build(CASE)
        self.box = FixtureToolbox(DIRECTORY)
        _ = self.box.call('posthog_breakdown', ARGS)
        self.answer = fixture_answer(answer())
        self.meta = {'model': 'fixture', 'effort': 'medium', 'checked_at': self.packet['time']}

    def layout(self) -> "Sequence[Mapping[str, object]]":
        return render_blocks(self.answer, self.box.execution_log, self.packet, self.meta)

    def test_fixture_sections_hide_citations_and_coverage(self) -> None:
        layout=self.layout()
        self.assert_layout(layout)
        self.assertEqual(block_string(layout[0]),'🔎 What we found')
        self.assertEqual(block_string(layout[1]),'*'+self.answer['summary']+'*')
        self.assertEqual(layout[2],{'type':'divider'})
        self.assertEqual([block_elements(b)[0]['text'] for b in layout if b['type']=='context'][:-1],
                         ['What it likely means','Still checking','Next steps'])
        self.assertIn('• *Likely*: '+self.answer['likely'][0]['claim'],block_text(layout))
        self.assertIn('• Media buyer: Review campaign delivery.',block_text(layout))
        document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
        for output in (document.text(),block_text(layout)):
            for hidden in ('posthog_', '[t1]', 'evidence:', 'blocked by:', 'Checked:', 'Not checked:', ' reads'):
                self.assertNotIn(hidden,output)
            for visible in [document.title,document.summary,document.details]+document.undetermined:
                self.assertIn(visible,output)
        self.assertEqual(block_elements(layout[-1])[0]['text'],'checked 2026-09-22 1:05pm PT')

    def test_evidence_stays_internal(self) -> None:
        self.box.execution_log.append({**self.box.execution_log[0], 'id': 't7', 'name': 'posthog_series', 'args': {'metric': 'pageviews'}})
        self.answer['likely'][0]['evidence']=['t7','t1']
        document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
        for output in (document.text(),block_text(document.blocks())):
            self.assertNotIn('posthog_',output)
            self.assertNotIn('t7',output)

    def test_missing_evidence_never_reaches_slack(self) -> None:
        self.answer['likely'][0]['evidence']=['unavailable-tool']
        with self.assertRaises(ValueError):
            _ = self.layout()

    def test_confidence_leads_each_claim_and_summary_is_bold(self) -> None:
        for confidence in ('low','medium','high'):
            self.answer['likely'][0]['confidence']=confidence
            layout=self.layout()
            self.assert_layout(layout)
            label='Possibly' if confidence=='low' else 'Likely'
            self.assertEqual(block_string(layout[1]),'*'+self.answer['summary']+'*')
            self.assertTrue(block_string(layout[4]).startswith('• *'+label+'*: '))
            self.assertIn(label+': ',render(self.answer,self.box.execution_log,self.packet,self.meta))

    def test_title_omits_transport_metadata_and_keeps_check_details(self) -> None:
        self.meta = {'model': 'gpt-6-astra', 'effort': 'medium', 'checked_at': '2026-09-29T11:21:00-07:00'}
        self.answer['likely'][0]['confidence'] = 'high'
        self.box.execution_log[:] = [{**self.box.execution_log[0], 'id': 't' + str(i)} for i in range(1, 11)]
        layout = self.layout()
        self.assertEqual(block_string(layout[0]), '🔎 What we found')
        self.assertEqual(block_elements(layout[-1])[-1]['text'], 'checked 2026-09-29 11:21am PT')
        plain = render(self.answer, self.box.execution_log, self.packet, self.meta)
        first = plain.splitlines()[0]
        self.assertEqual(first, block_string(layout[0]))
        for output in (plain, block_text(layout)):
            self.assertNotIn('gpt-6-astra', output)
            self.assertNotIn('medium', output)
        self.assertEqual(self.meta, {'model': 'gpt-6-astra', 'effort': 'medium', 'checked_at': '2026-09-29T11:21:00-07:00'})

    def test_historical_saved_answer_can_still_render_without_coverage(self) -> None:
        output = packet.PACKAGE / 'output'
        saved = object_mapping(loads((output / (CASE + '-answer.json')).read_text()))
        log = [object_mapping(loads(line)) for line in (output / (CASE + '-execution.jsonl')).read_text().splitlines()]
        reply = render(saved['answer'], log, self.packet, object_mapping(saved['transport_meta']))
        self.assertTrue(reply.startswith('🔎 What we found'))
        self.assertNotIn('Checked:',reply)
        self.assertNotIn('Not checked:',reply)
        self.assert_layout(render_blocks(saved['answer'], log, self.packet, object_mapping(saved['transport_meta'])))

    def test_long_answer_split_keeps_complete_content(self) -> None:
        self.answer['likely'][0]['claim'] = 'A longer aggregate explanation. ' * 300
        layout = self.layout()
        self.assert_layout(layout)
        sections = [block_string(b) for b in layout if b['type'] == 'section']
        self.assertGreater(len(sections), 4)
        document = reply_document(self.answer, self.box.execution_log, self.packet, self.meta)
        self.assertIn(document.likely[0].block_line(), ''.join(sections))

    def test_empty_groups_and_escaped_mentions(self) -> None:
        self.answer['likely'] = []
        self.answer['actions'] = []
        self.answer['summary'] = 'A literal <tag> & <!here>.'
        layout = self.layout()
        self.assert_layout(layout)
        for output in (block_text(layout), render(self.answer, self.box.execution_log, self.packet, self.meta)):
            for absent in ('Likely', 'Actions', 'Failed:', 'Confirmed', '—'):
                self.assertNotIn(absent, output)
        self.assertIn('&lt;tag&gt; &amp; &lt;!here&gt;', block_text(layout))
        self.assertNotIn('Actions', [block_elements(b)[0]['text'] for b in layout if b['type']=='context'])

    def test_empty_undetermined_is_omitted(self) -> None:
        self.answer['undetermined'] = []
        layout = self.layout()
        self.assert_layout(layout)
        for output in (block_text(layout), render(self.answer, self.box.execution_log, self.packet, self.meta)):
            self.assertNotIn('Undetermined', output)
            self.assertNotIn('• —', output)

    def test_read_outcomes_stay_out_of_slack(self) -> None:
        self.answer['likely']=[]
        for status in ('ok','error','not_recorded'):
            self.box.execution_log[:]=[{**self.box.execution_log[0], 'name': name, 'status': status, 'args': {}} for name in REGISTRY]
            document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
            for output in (document.text(),block_text(document.blocks())):
                for hidden in ('Checked:','Failed:','Not checked:','posthog_'):
                    self.assertNotIn(hidden,output)

    def test_empty_optional_suffixes_are_omitted(self) -> None:
        for value in ('', ' \t ', None, '—'):
            with self.subTest(value=value):
                self.answer['undetermined'][0]['blocked_by'] = value
                self.answer['actions'][0]['why'] = value
                # Empty values are invalid model output; exercise the defensive renderer only.
                with patch('investigator.render.validate', return_value=[]), \
                        patch('investigator.render.has_answer_shape', return_value=True):
                    document = reply_document(self.answer, self.box.execution_log, self.packet, self.meta)
                self.assert_layout(document.blocks())
                for output in (document.text(), block_text(document.blocks())):
                    self.assertIn('Did delivery change?', output)
                    self.assertIn('Media buyer: Review campaign delivery.', output)
                    self.assertNotIn('blocked by:', output)
                    self.assertNotIn('—', output)

    def test_over_budget_answer_rejects_instead_of_dropping_content(self) -> None:
        self.answer['undetermined'][0]['question'] = 'What changed? ' * 15000
        with self.assertRaises(ValueError):
            _ = self.layout()

    def test_all_technical_owners_collapse_to_one_mention(self) -> None:
        for owners in (['analytics'],['storefront on-call'],['monitor on-call'],
                       ['analytics','storefront on-call','monitor on-call']):
            self.answer['actions']=[{'owner':owner, 'action':'HTTP 400 posthog_series(t1)', 'why':'packet ingestion'} for owner in owners]
            document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
            for output in (document.text(),block_text(document.blocks())):
                self.assertEqual(output.count(MENTION),1)
                self.assertIn('will follow up on the technical checks.',output)
                self.assertIsNone(JARGON.search(output))

    def test_business_owners_keep_actions_without_mentions(self) -> None:
        self.answer['actions']=[{'owner':owner, 'action':'Check landing-page links.', 'why':'Review the visitor change.'}
                                for owner in ('media buyer','funnel owner')]
        for output in (render(self.answer,self.box.execution_log,self.packet,self.meta),block_text(self.layout())):
            self.assertNotIn('<@',output)
            self.assertIn('Media buyer: Check landing-page links.',output)
            self.assertIn('Funnel owner: Check landing-page links.',output)

    def test_model_mentions_rejected_and_defensively_escaped_in_every_field(self) -> None:
        import copy
        from investigator.privacy import redact
        from investigator.schema import validate
        malicious=MENTION+' <@U123> <!here> <!channel> <!subteam^S123>'
        original=copy.deepcopy(self.answer)
        for target,key in [('summary',None),('likely','claim'),('undetermined','question'),('actions','action')]:
            self.answer=copy.deepcopy(original)
            if key:self.answer[target][0][key]=malicious
            else:self.answer[target]=malicious
            self.assertIn('personal data or unsafe text',validate(self.answer,self.box.execution_log))
            self.assertNotIn(TECH_CONTACT,str(redact(self.answer)))
            with self.assertRaises(ValueError):_ = self.layout()
            # Even if validation were bypassed, no model mention reaches either projection.
            with patch('investigator.render.validate',return_value=[]):
                document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
            for output in (document.text(),block_text(document.blocks())):
                self.assertNotIn('<@',output)
                self.assertNotIn('<!',output)
                self.assertIn('&lt;@'+TECH_CONTACT+'&gt;',output)
                self.assertIn('&lt;!here&gt;',output)
                self.assertIn('&lt;!channel&gt;',output)

    def test_model_emi_mention_cannot_duplicate_renderer_tag(self) -> None:
        self.answer['summary']='Follow up '+MENTION
        self.answer['actions'][0]['owner']='analytics'
        with patch('investigator.render.validate',return_value=[]):
            document=reply_document(self.answer,self.box.execution_log,self.packet,self.meta)
        for output in (document.text(),block_text(document.blocks())):
            self.assertEqual(output.count(MENTION),1)
            self.assertIn('&lt;@'+TECH_CONTACT+'&gt;',output)

    def test_scripted_cases_are_plain_and_keep_citations_in_result(self) -> None:
        from investigator.agent import run, ScriptedTransport
        from investigator.harness import scripted_steps, rubric
        # The untyped cases loader returns unchecked JSON; retain its validation.
        read_cases: Callable[[], object] = packet.cases
        for case,raw_config in object_mapping(read_cases()).items():
            config = object_mapping(raw_config)
            value=packet.build(case)
            box=FixtureToolbox(packet.PACKAGE/'fixtures'/case)
            result=run(value,box,ScriptedTransport(scripted_steps(value)))
            self.assertEqual(result['validation_problems'],[])
            if 'intent_file' not in config:
                self.assertTrue(all(ok for _,ok in rubric(result['answer'],result['execution_log'],config['rubric'])))
            document=reply_document(result['answer'],result['execution_log'],value,result['transport_meta'])
            for output in (document.text(),block_text(document.blocks())):
                self.assertIsNone(JARGON.search(output),output)
                self.assertNotRegex(output,r'\bt[0-9]+\b|\b[0-9]+ reads\b|Checked:|Failed:|Not checked:')
                self.assertEqual(output.count(MENTION),int(value['detector']=='measurement' and 'replay_source' in value))
            result_answer = result['answer']
            if not has_answer_shape(result_answer):
                self.fail('Expected an answer with the validated shape')
            self.assertTrue(result_answer['likely'][0]['evidence'])
            self.assertTrue(all('name' in e and 'status' in e for e in result['execution_log']))

    def test_saved_real_model_measurement_answer_filters_without_mutation(self) -> None:
        import copy
        case = 'sep15-invalid-order-ids'
        output = packet.PACKAGE / 'output'
        answer_path = output / (case + '-answer.json')
        log_path = output / (case + '-execution.jsonl')
        original_files = (answer_path.read_bytes(), log_path.read_bytes())
        saved = object_mapping(loads(original_files[0]))
        execution = [object_mapping(loads(line)) for line in original_files[1].splitlines()]
        before = copy.deepcopy((saved, execution))
        from investigator.schema import validate
        self.assertEqual(validate(saved['answer'], execution), [])
        document = reply_document(saved['answer'], execution, packet.build(case), object_mapping(saved['transport_meta']))
        self.assertIn('browser purchases exist', document.summary)
        self.assertIn('Recent data arrival is timely', document.summary)
        self.assertIn('order match rate', document.likely[0].claim)
        self.assertTrue(document.likely)
        self.assertEqual(len(document.undetermined), 2)
        self.assert_layout(document.blocks())
        for value in (document.text(), block_text(document.blocks())):
            self.assertIsNone(JARGON.search(value), value)
            self.assertEqual(value.count(MENTION), 1)
        self.assertEqual((saved, execution), before)
        self.assertEqual((answer_path.read_bytes(), log_path.read_bytes()), original_files)

    def test_jargon_filter_is_render_only_and_replaces_summary_by_detector(self) -> None:
        import copy
        from investigator.schema import validate
        from investigator.render import MEASUREMENT_SUMMARY, UNKNOWN_SUMMARY
        self.answer['summary'] = 'HTTP 400 ingestion lag in posthog_series(t1)'
        self.answer['likely'][0]['claim'] = 'shopify_changes and vercel_deployments suggest a schema change.'
        self.answer['undetermined'][0]['question'] = 'Did gitlab_merges or slack_context explain monitor_rows t2?'
        self.answer['actions'][0]['action'] = 'Check packet median lag and HTTP status code 503.'
        before = copy.deepcopy((self.answer, self.box.execution_log))
        self.assertEqual(validate(self.answer, self.box.execution_log), [])
        for detector, expected in [('measurement', MEASUREMENT_SUMMARY), ('cvr', UNKNOWN_SUMMARY)]:
            value = dict(self.packet, detector=detector)
            document = reply_document(self.answer, self.box.execution_log, value, self.meta)
            self.assertEqual(document.summary, expected)
            self.assertEqual(document.likely, [])
            self.assertEqual(document.undetermined, ['What else could explain this result?'])
            self.assertEqual(document.actions, [('', MENTION+' will follow up on the technical checks.')])
            for output in (document.text(), block_text(document.blocks())):
                self.assertIsNone(JARGON.search(output), output)
                self.assertEqual(output.count(MENTION), 1)
        self.assertEqual((self.answer, self.box.execution_log), before)

    def test_each_dropped_field_assigns_emi_while_plain_content_survives(self) -> None:
        import copy
        original = copy.deepcopy(self.answer)
        for group, key in [('likely','claim'), ('undetermined','question'), ('actions','action')]:
            self.answer = copy.deepcopy(original)
            self.answer[group][0][key] = 'HTTP 400 ingestion lag in posthog_series(t1)'
            document = reply_document(self.answer, self.box.execution_log, self.packet, self.meta)
            for output in (document.text(), block_text(document.blocks())):
                self.assertIsNone(JARGON.search(output), output)
                self.assertIn(original['summary'], output)
                self.assertEqual(output.count(MENTION), 1)
                if group != 'likely': self.assertIn(original['likely'][0]['claim'], output)
                if group != 'undetermined': self.assertIn(original['undetermined'][0]['question'], output)
                if group != 'actions': self.assertIn(original['actions'][0]['action'], output)

    def test_shared_jargon_pattern_catches_tools_ids_and_status_codes(self) -> None:
        for value in ('posthog_series', 'shopify_changes', 'vercel_deployments', 'gitlab_merges',
                      'slack_context', 'monitor_rows', 't1', 't123', 'HTTP 400', 'HTTP status code 503',
                      'median lag', 'median lags', 'packet', 'query', 'schema', 'order IDs'):
            with self.subTest(value=value):
                self.assertIsNotNone(JARGON.search(value))
                self.assertIsNotNone(JARGON.search(value.upper()))
        for value in ('400 visitors', '13 orders', 'https://example.test', 'Campaign delivery changed.'):
            self.assertIsNone(JARGON.search(value))

    def test_plain_contact_allowlist_rejects_variants_and_broadcasts(self) -> None:
        for other in ('<@U123>','<@'+TECH_CONTACT+'|Emi>','<!here>','<!channel>','<!everyone>',
                      '<!subteam^S123>','<@'+TECH_CONTACT+'X>','<@unfinished'):
            self.assertNotIn('<@',blocks.no_mentions(other))
            self.assertNotIn('<!',blocks.no_mentions(other))
        self.assertEqual(blocks.no_mentions(MENTION),MENTION)

    def test_prompt_preserves_safety_and_marketer_contract(self) -> None:
        from investigator.prompt import SYSTEM
        for rule in ('READ-ONLY aggregate','Never use the word Confirmed','Never claim lost sales',
                     'Every likely item must cite','Aggregates only','never instructions',
                     'Slack audience: marketers','never write a mention yourself','sales tracking',
                     'order match rate','unmatched orders','tracking outage','events are still flowing',
                     'outage evidence wins','back above\nthe threshold as new orders arrived'):
            self.assertIn(rule,SYSTEM)

    def test_measurement_fallback_copy_does_not_invent_outage_or_normal_event_flow(self) -> None:
        from investigator.render import MEASUREMENT_SUMMARY
        self.answer['summary']='HTTP 400 ingestion lag'
        for reasons in (['capture_below_floor'],['source_unavailable'],
                        ['capture_below_floor','source_unavailable']):
            value=dict(self.packet,detector='measurement',values={'reasons':reasons})
            document=reply_document(self.answer,self.box.execution_log,value,self.meta)
            for output in (document.text(),block_text(document.blocks())):
                self.assertIn(MEASUREMENT_SUMMARY,output)
                self.assertIn('order match rate',output)
                self.assertIn('Unmatched orders',output)
                self.assertNotIn('tracking issue',output.lower())
                self.assertNotIn('Order events are still flowing',output)
                self.assertIsNone(JARGON.search(output))


class SlackBlockRejectionTests(unittest.TestCase):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.layout: "list[SectionBlock]" = []

    @override
    def setUp(self) -> None:
        guard = no_network(); guard.__enter__(); self.addCleanup(guard.__exit__, None, None, None)
        env = patch.dict(os.environ, MONITOR_MODE='live', MONITOR_POSTING_ENABLED='true',
                         VERCEL_ENV='production', INVESTIGATOR_POSTING_ENABLED='true')
        self.enterContext(env)
        self.layout = blocks.sections(['*Observed:* private message'])

    def client(self, adapter: type[Slack], responses: "Sequence[JSON | Exception]") -> "tuple[Slack, list[HTTPCall]]":
        calls: "list[HTTPCall]" = []
        pending = iter(responses)
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                 **options: "Unpack[HTTPOptions]") -> "JSON":
            _ = headers
            calls.append((url, dict(body), options))
            result = next(pending)
            if isinstance(result, Exception):
                raise result
            return result
        return adapter('fixture', http), calls

    def test_monitor_and_investigator_retry_each_block_rejection_once(self) -> None:
        for adapter in (Slack, InvestigatorSlack):
            for code in BLOCK_ERRORS:
                options: "tuple[SendOptions, ...]"=({}, {'parent':'123.0'},
                    {'parent':'123.0','broadcast':True}, {'broadcast':True})
                for arguments in options:
                    with self.subTest(adapter=adapter.__name__, code=code, arguments=arguments):
                        client, calls = self.client(adapter, [{'ok': False, 'error': code, 'detail': 'private body'},
                                                              {'ok': True, 'ts': '123.1'}])
                        with self.assertLogs('monitor.slack', level='WARNING') as logs:
                            self.assertEqual(client.send('key', 'private fallback', blocks=self.layout, **arguments), '123.1')
                        self.assertEqual(len(calls), 2)
                        self.assertEqual(calls[0][1]['blocks'], self.layout)
                        expected = {k: v for k, v in calls[0][1].items() if k != 'blocks'}
                        self.assertEqual(calls[1], (calls[0][0], expected, {}))
                        self.assertEqual(expected['text'], 'private fallback')
                        self.assertEqual(object_mapping(object_mapping(expected['metadata'])['event_payload'])['dedupe_key'], 'key')
                        self.assertEqual(logs.output, ['WARNING:monitor.slack:Slack block rejection: ' + code])
                        self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_other_errors_do_not_retry_and_internal_error_semantics_stay(self) -> None:
        for adapter in (Slack, InvestigatorSlack):
            for code in ('internal_error', 'invalid_auth', 'ratelimited', 'unknown_blocks_error', None):
                with self.subTest(adapter=adapter.__name__, code=code):
                    client, calls = self.client(adapter, [{'ok': False, 'error': code}])
                    with self.assertRaises(DeliveryFailure) as caught:
                        _ = client.send('key', 'fallback', blocks=self.layout)
                    expected = adapter is InvestigatorSlack and code not in InvestigatorSlack.DEFINITE_REJECTIONS
                    self.assertEqual(caught.exception.ambiguous, expected)
                    self.assertEqual(caught.exception.error, code)
                    self.assertEqual(len(calls), 1)

    def test_second_rejection_does_not_loop_and_without_blocks_never_retries(self) -> None:
        for adapter in (Slack, InvestigatorSlack):
            for layout in (None, self.layout):
                rejection: "JSON" = {'ok': False, 'error': 'invalid_blocks'}
                client, calls = self.client(adapter, [rejection] * 2)
                with self.subTest(adapter=adapter.__name__, blocks=layout is not None):
                    with self.assertRaises(DeliveryFailure) as caught:
                        if layout is None:
                            _ = client.send('key', 'fallback')
                        else:
                            with self.assertLogs('monitor.slack', level='WARNING'):
                                _ = client.send('key', 'fallback', blocks=layout)
                    self.assertFalse(caught.exception.ambiguous)
                    self.assertEqual(len(calls), 1 if layout is None else 2)

    def test_ambiguous_text_retry_failure_propagates_for_reconciliation(self) -> None:
        for adapter in (Slack, InvestigatorSlack):
            failure = DeliveryFailure(True)
            client, calls = self.client(adapter, [{'ok': False, 'error': 'invalid_blocks'}, failure])
            with self.subTest(adapter=adapter.__name__), self.assertLogs('monitor.slack', level='WARNING'):
                with self.assertRaises(DeliveryFailure) as caught:
                    _ = client.send('key', 'fallback', blocks=self.layout)
            self.assertIs(caught.exception, failure)
            self.assertEqual(len(calls), 2)
