"""Marketer-facing copy and contact policy, aggregate inputs only."""
import json
from pathlib import Path
import unittest
from datetime import datetime
from typing import TYPE_CHECKING, TypedDict, Unpack
from monitor.core.timegrid import PT
from monitor.formatting import format_message, format_blocks, measurement_name, DASHBOARD
from monitor.routing import TECH_CONTACT
from investigator.jargon import JARGON
from monitor.decode import loads
from golden_support import json_object

if TYPE_CHECKING:
    from monitor.formatting import FormattingContext, FormattingIntent, FormattingValues, FormattingHealth, Numeric

    class SampleValues(FormattingValues, total=False):
        phi: Numeric
        z: Numeric
        healthy_ticks: int

    class SampleIntent(FormattingIntent):
        pass

    class EntryChanges(TypedDict, total=False):
        time: Numeric
        action: str
        severity: str | None
        mode: str
        context: FormattingContext
        previous: SampleValues | None
        incident_start: Numeric | None
        late: object


MENTION=f'<@{TECH_CONTACT}>'


def tick(hour: int=13, minute: int=5) -> int:
    return int(datetime(2026,9,22,hour,minute,tzinfo=PT).timestamp())


def entry(detector: str, values: "SampleValues", **changes: "Unpack[EntryChanges]") -> "SampleIntent":
    return {'detector':detector,'values':values,'time':tick(),'severity':'P1',
            'action':'initial','mode':'strict','context':{},**changes}


def samples() -> "dict[str, SampleIntent]":
    low=entry('measurement',{'reasons':['capture_below_floor'],'capture':7/13,'orders_3h':13,'matched_orders_3h':7},severity='P2')
    recovered: "SampleValues"={'state':'ok','healthy_ticks':3}
    return {
        'source_unavailable':entry('measurement',{'reasons':['source_unavailable']}),
        'low_match_rate':low,
        'match_rate_recovery':{**low,'action':'recovery','values':recovered,'previous':low['values'],'incident_start':tick(12,50)},
        'outage_recovery':entry('measurement',{'state':'ok','healthy_ticks':3},action='recovery',previous={'reasons':['source_unavailable']},incident_start=tick(12,50)),
        'cvr_low':entry('cvr',{'cohort':3482,'converted':51,'rate':51/3482,'p0':.032,'phi':2.5,'z':-3.68,'direction':'low'},severity='P2',context={'measurement':{'state':'ok'}}),
        'traffic_drop':entry('traffic',{'visitors':103,'expected':550,'ratio':103/550,'direction':'collapse'},severity='P2',context={'traffic_previous':{'time':tick(12),'visitors':120,'expected':600,'ratio':.2,'direction':'collapse'}}),
        'order_outage':entry('order_outage',{'cart_people_60m':47,'orders_60m':0},context={'source':{'order_poll_success':True,'pagination_complete':True,'order_poll_at':tick()}}),
        'watchdog':entry('watchdog',{'reasons':['evaluation_stopped'],'seconds_since_evaluation':901}),
    }


class GoldenMessages(unittest.TestCase):
    def test_reviewed_samples(self) -> None:
        saved=json_object(loads((Path(__file__).parent/'fixtures'/'slack-copy.json').read_text()))
        for name,value in samples().items():
            with self.subTest(name=name):
                self.assertEqual(format_message(value),saved[name])

    def test_cvr_high_and_low_use_cohort_and_context(self) -> None:
        value=entry('cvr',{'direction':'high','cohort':2244,'converted':124,'p0':.0352},severity='P2')
        self.assertEqual(format_message(value),
            '📈 *Conversion rate up · Eye Gel* · 5.53% vs 3.52% usual · 10am–1pm PT\n'+
            '124 of 2,244 visitors bought · '+DASHBOARD)
        value=entry('cvr',{'direction':'low','cohort':4000,'converted':84,'p0':.036},severity='P2',context={
            'traffic':{'ratio':1.1},'measurement':{'state':'ok'},
            'diagnostics':{'page':[['https://deals.beautyco.example/eg41-redesign',10,1]],'utm_campaign':[['sale',10,1]]}})
        self.assertEqual(format_message(value),
            '🚨 ACTION NEEDED: Conversion rate LOW · Eye Gel\n'+
            '*Conversion rate dropped to 2.1% vs 3.6% usual (10am–1pm PT).*\n'+
            '84 of 4,000 visitors bought · traffic 1.10× usual · sales tracking working normally\n'+
            "Top campaign: 'sale' (10 visitors, 1 buyer)\n"+
            '<!here> · Media buyer / funnel owner: check campaign delivery, placements and landing-page links · '+DASHBOARD)
        value['context']={}
        self.assertNotIn(' · traffic ',format_message(value))

    def test_loud_cvr_omits_unknown_traffic_and_keeps_safe_top_campaign(self) -> None:
        for action in ('initial','attach'):
            value=entry('cvr',{'direction':'low','cohort':4000,'converted':84,'p0':.036},action=action,severity='P2',
                incident_start=tick(12,50),context={'traffic':{'ratio':None},'measurement':{'state':'ok'},
                    'diagnostics':{'utm_campaign':[['small',10,1],["Launch <!here> <!channel>",2000,40]]}})
            text=format_message(value)
            self.assertNotIn('traffic unavailable',text)
            self.assertIn("Top campaign: 'Launch &lt;!here&gt; &lt;!channel&gt;' (2,000 visitors, 40 buyers)",text)
            self.assertEqual(text.count('<!here>'),1)
            self.assertNotIn('<!channel>',text)
            if action=='attach':self.assertIn('sales tracking working normally · 15 min after the first alert',text)
            else:self.assertNotIn('after the first alert',text)

    def test_non_loud_metric_attaches_use_initial_titles_and_icons(self) -> None:
        cases: "tuple[tuple[str, SampleValues, str], ...]"=(
            ('cvr',{'direction':'high','cohort':2244,'converted':124,'p0':.0352},
             '📈 *Conversion rate up* · 124 of 2,244 bought (5.53%) vs 3.52% usual'),
            ('traffic',{'direction':'surge','visitors':2435,'expected':537,'ratio':4.53},
             '📈 *Traffic up* · 2,435 visitors vs 537 usual (4.53×)'),
        )
        for detector,values,expected in cases:
            self.assertEqual(format_message(entry(detector,values,action='attach',severity='P2')),expected)

    def test_unknown_cart_activity_is_not_rendered_as_a_visitor_count(self) -> None:
        for orders,prefix in ((None,'Eye Gel order count unavailable for the last hour;'),
                              (0,'No Eye Gel orders in the last hour, but'),
                              (1,'Only 1 Eye Gel order in the last hour, but')):
            value=entry('order_outage',{'cart_people_60m':None,'orders_60m':orders})
            self.assertEqual(format_message(value).splitlines()[1],f'*{prefix} cart activity unavailable.*')

    def test_traffic_consecutive_hours_and_surge(self) -> None:
        value=entry('traffic',{'visitors':214,'expected':550,'ratio':214/550,'direction':'collapse'},severity='P2',
                    context={'traffic_previous':{'time':tick(12,5),'direction':'collapse'}})
        self.assertEqual(format_message(value),
            '📉 *Traffic down · Eye Gel* · 214 visitors vs 550 usual (0.39×) · 12pm–1pm PT\n'+
            '2nd low hour in a row · check ad delivery and landing-page links · '+DASHBOARD)
        value['context']={'traffic_previous':{'time':tick(11,5),'direction':'collapse'}}
        self.assertIn('\nCheck ad delivery',format_message(value))
        value['values']['direction']='surge'
        self.assertTrue(format_message(value).startswith('📈 *Traffic up · Eye Gel*'))

    def test_measurement_short_facts_and_first_reason_summary(self) -> None:
        cases=(
            ('capture_below_floor','Low order match rate','9 of 13 orders matched (69.23%) in the last 3 h','Order events are still flowing.'),
            ('capture_below_70pct','Low order match rate','9 of 13 orders matched (69.23%) in the last 3 h','Order events are still flowing.'),
            ('degraded_linkage','Sales reporting check','60% of 40 buyers connected to a visit in the last 3 h','Not evidence that sales changed.'),
            ('pageview_loss_availability_check','Page views low','101 vs 742 usual page views in the last 30 min','Check the site, ads and tracking; not evidence that sales changed.'),
            ('capture_unavailable_read','Sales tracking down',"can't connect sales tracking to Eye Gel orders",'Not evidence that sales changed.'),
            ('capture_unavailable_order_id_defect','Sales tracking down',"can't connect sales tracking to Eye Gel orders",'Not evidence that sales changed.'),
            ('order_source_unavailable','Sales tracking down','latest order report missing or over 10 min old','Not evidence that sales changed.'),
            ('event_ingestion_source_unavailable','Sales tracking down','visitor and sales tracking updates unavailable','Not evidence that sales changed.'),
            ('pageview_ingestion_source_lag','Sales tracking down','page views slow to reach reporting','Not evidence that sales changed.'),
            ('purchase_ingestion_source_lag','Sales tracking down','purchases slow to reach reporting','Not evidence that sales changed.'),
            ('cart_ingestion_source_lag','Sales tracking down','cart activity slow to reach reporting','Not evidence that sales changed.'),
            ('other_ingestion_source_lag','Sales tracking down','activity slow to reach reporting','Not evidence that sales changed.'),
            ('source_unavailable','Sales tracking down','latest reporting data missing or incomplete','Not evidence that sales changed.'),
            ('unknown','Sales reporting check','sales tracking needs a check','Not evidence that sales changed.'),
        )
        for reason,title,fact,reassurance in cases:
            with self.subTest(reason=reason):
                value=entry('measurement',{'reasons':[reason],'capture':9/13,'linkage':.6,'pageviews_expected':742},severity='P2',
                    context={'health':{'orders_3h':13,'matched_orders_3h':9,'buyers_3h':40,'pageviews_30m':101,'unclassified_orders_3h':2}})
                self.assertEqual(format_message(value),f'🧪 *{title} · Eye Gel* · {fact}\n{reassurance} Conversion alerts paused. {MENTION} is checking · {DASHBOARD}')
                value['severity']='P1'
                loud=format_message(value)
                self.assertIn(f'🚨 ACTION NEEDED: {title} · Eye Gel',loud)
                check=' · Check the site, ads and tracking' if reason=='pageview_loss_availability_check' else ''
                self.assertIn(fact[:1].upper()+fact[1:]+check+' · Not evidence that sales dropped; conversion alerts paused.',loud)
                value['values']['reasons']=[reason,'degraded_linkage']
                value['severity']='P2'
                self.assertIn(fact+' (+1 more)',format_message(value))

    def test_measurement_title_precedence_and_recovery_uses_prior_reasons(self) -> None:
        for reasons,title,subject,recovered in (
            (['capture_below_floor'],'Low order match rate','Order match rate','order match rate back above the threshold'),
            (['capture_below_70pct','degraded_linkage'],'Low order match rate','Order match rate','order match rate back above the threshold'),
            (['pageview_loss_availability_check','capture_below_floor'],'Page views low','Page views','page views back to normal'),
            (['pageview_loss_availability_check','source_unavailable'],'Sales tracking down','Sales tracking','sales reporting working again'),
            (['source_unavailable','capture_below_floor'],'Sales tracking down','Sales tracking','sales reporting working again'),
            (['degraded_linkage'],'Sales reporting check','Sales reporting','sales reporting working again'),
        ):
            with self.subTest(reasons=reasons):
                prior: "SampleValues"={'reasons':reasons}
                self.assertEqual(measurement_name(prior),title)
                self.assertIn(f'ACTION NEEDED: {title} · Eye Gel',format_message(entry('measurement',prior)))
                for action in ('update','thread_update','attach','escalation'):
                    reply=entry('measurement',prior,action=action,severity='P2')
                    prefix=f'🚨 *{subject} escalated*' if action=='escalation' else f'🧪 *{subject} update*'
                    self.assertTrue(format_message(reply).startswith(prefix+' · '))
                value=entry('measurement',{'state':'ok'},action='recovery',previous=prior,incident_start=tick(12,50))
                self.assertEqual(format_message(value),f'✅ *{subject} resolved* · {recovered}; conversion alerts resumed · 15 min')
        self.assertEqual(measurement_name({'capture_state':'unavailable','reasons':['capture_below_floor']}),'Sales tracking down')
        update=entry('measurement',{'reasons':['capture_below_floor'],'capture':9/13},action='thread_update',
                     previous={'reasons':['capture_below_floor','pageview_loss_availability_check']})
        self.assertIn(' · improved: page views',format_message(update))

    def test_measurement_leads_with_the_fact_that_selected_its_title(self) -> None:
        cases=(
            (['degraded_linkage','pageview_loss_availability_check'],'Page views low',
             '101 vs 742 usual page views in the last 30 min; 60% of 40 buyers connected to a visit in the last 3 h'),
            (['capture_below_floor','degraded_linkage','order_source_unavailable'],'Sales tracking down',
             'latest order report missing or over 10 min old; 9 of 13 orders matched (69.23%) in the last 3 h; 60% of 40 buyers connected to a visit in the last 3 h'),
            (['degraded_linkage','capture_below_70pct'],'Low order match rate',
             '9 of 13 orders matched (69.23%) in the last 3 h; 60% of 40 buyers connected to a visit in the last 3 h'),
            (['degraded_linkage','purchase_ingestion_source_lag'],'Sales tracking down',
             'purchases slow to reach reporting; 60% of 40 buyers connected to a visit in the last 3 h'),
        )
        for reasons,title,facts in cases:
            original_reasons=list(reasons)
            value=entry('measurement',{'reasons':reasons,'capture':9/13,'orders_3h':13,'matched_orders_3h':9,
                'linkage':.6,'buyers_3h':40,'pageviews_30m':101,'pageviews_expected':742},severity='P2')
            with self.subTest(reasons=reasons):
                first=facts.split('; ')[0]
                self.assertEqual(format_message(value).splitlines()[0],f'🧪 *{title} · Eye Gel* · {first} (+{len(reasons)-1} more)')
                value['severity']='P1'
                self.assertTrue(format_message(value).splitlines()[2].startswith(facts[:1].upper()+facts[1:]))
                self.assertEqual(value['values'].get('reasons'),original_reasons)
        unavailable=entry('measurement',{'capture_state':'unavailable','reasons':['capture_below_floor'],
            'orders_3h':13,'matched_orders_3h':9,'capture':9/13},severity='P2')
        self.assertEqual(format_message(unavailable).splitlines()[0],
            "🧪 *Sales tracking down · Eye Gel* · can't connect sales tracking to Eye Gel orders (+1 more)")

    def test_pageview_check_survives_every_measurement_title_and_action(self) -> None:
        for other,title,statement in (
            ('capture_below_floor','Page views low',
             '*Page views dropped sharply; the site, ads or tracking may have a problem.*'),
            ('source_unavailable','Sales tracking down',
             "*Sales tracking is down, so conversion numbers can't be trusted right now.*"),
        ):
            for action in ('initial','escalation','update','thread_update','attach'):
                value=entry('measurement',{'reasons':[other,'pageview_loss_availability_check'],
                    'capture':.5,'orders_3h':20,'matched_orders_3h':10,'pageviews_30m':101,'pageviews_expected':742},
                    action=action,incident_start=tick(12,50),previous={'reasons':[other]})
                with self.subTest(other=other,action=action):
                    text=format_message(value)
                    if action in ('initial','escalation'):
                        self.assertEqual(text.splitlines()[0],f'🚨 ACTION NEEDED: {title} · Eye Gel')
                        self.assertEqual(text.splitlines()[1],statement)
                        self.assertIn(' · Check the site, ads and tracking · Not evidence that sales dropped; conversion alerts paused',text.splitlines()[2])
                    else:
                        self.assertIn(' · check the site, ads and tracking · 15 min in',text)
                    value['severity']='P2'
                    if action=='initial':
                        self.assertIn('Check the site, ads and tracking;',format_message(value))
        removed=entry('measurement',{'reasons':['degraded_linkage'],'linkage':.6,'buyers_3h':20},
            action='thread_update',previous={'reasons':['degraded_linkage','pageview_loss_availability_check']})
        self.assertNotIn('check the site, ads and tracking',format_message(removed))

    def test_measurement_missing_numbers_are_readable_facts(self) -> None:
        cases: "tuple[tuple[SampleValues, str], ...]"=(
            ({'reasons':['degraded_linkage'],'linkage':None,'buyers_3h':20},
             'buyer-to-visit connection rate unavailable for the last 3 h'),
            ({'reasons':['degraded_linkage'],'linkage':.6,'buyers_3h':None},
             '60% of buyers connected to a visit in the last 3 h'),
            ({'reasons':['capture_below_floor'],'capture':None,'matched_orders_3h':9,'orders_3h':13},
             'order match rate unavailable for the last 3 h'),
            ({'reasons':['capture_below_floor'],'capture':.5,'matched_orders_3h':None,'orders_3h':13},
             'order match rate unavailable for the last 3 h'),
            ({'reasons':['capture_below_70pct'],'capture':.5,'matched_orders_3h':9,'orders_3h':None},
             'order match rate unavailable for the last 3 h'),
            ({'reasons':['pageview_loss_availability_check'],'pageviews_30m':None,'pageviews_expected':742},
             'page views unavailable for the last 30 min'),
            ({'reasons':['pageview_loss_availability_check'],'pageviews_30m':101,'pageviews_expected':None},
             '101 page views in the last 30 min'),
        )
        for values,fact in cases:
            with self.subTest(values=values):
                value=entry('measurement',values,severity='P2',context={'health':{
                    'buyers_3h':40,'orders_3h':40,'matched_orders_3h':20,'pageviews_30m':200}})
                self.assertTrue(format_message(value).splitlines()[0].endswith(' · '+fact))

    def test_cvr_missing_numbers_do_not_fill_count_or_comparison_slots(self) -> None:
        cases: "tuple[tuple[SampleValues, str, str], ...]"=(
            ({'converted':None,'cohort':4000,'rate':.021,'p0':.036},
             'buyer count unavailable for 4,000 visitors','2.1% vs 3.6% usual'),
            ({'converted':84,'cohort':None,'rate':.021,'p0':.036},
             '84 buyers; visitor count unavailable','2.1% vs 3.6% usual'),
            ({'converted':84,'cohort':4000,'rate':None,'p0':.036},
             '84 of 4,000 visitors bought','conversion rate unavailable'),
            ({'converted':84,'cohort':4000,'rate':.021,'p0':None},
             '84 of 4,000 visitors bought','usual rate unavailable'),
        )
        for values,bought,rates in cases:
            for direction in ('low','high'):
                value=entry('cvr',{**values,'direction':direction},severity='P2')
                with self.subTest(values=values,direction=direction):
                    text=format_message(value)
                    self.assertIn(bought.lower(),text.lower())
                    self.assertIn(rates,text.lower())
                    self.assertNotIn('dropped to conversion rate unavailable',text.lower())

    def test_traffic_missing_numbers_use_whole_facts_or_omit_the_comparison(self) -> None:
        cases: "tuple[tuple[SampleValues, str], ...]"=(
            ({'visitors':None,'expected':550,'ratio':.39},'visitor count unavailable; usual traffic 550'),
            ({'visitors':214,'expected':None,'ratio':.39},'214 visitors'),
            ({'visitors':214,'expected':550,'ratio':None},'214 visitors vs 550 usual'),
        )
        for values,fact in cases:
            for action in ('initial','update','attach'):
                value=entry('traffic',{**values,'direction':'collapse'},action=action)
                with self.subTest(values=values,action=action):
                    text=format_message(value)
                    if action=='initial':self.assertIn(' · '+fact+' · ',text)
                    else:self.assertTrue(text.endswith(' · '+fact))

    def test_order_updates_reuse_initial_unknown_wording(self) -> None:
        cases: "tuple[tuple[SampleValues, str], ...]"=(
            ({'cart_people_60m':30,'orders_60m':None},'Eye Gel order count unavailable for the last hour; 30 visitors added to cart'),
            ({'cart_people_60m':None,'orders_60m':0},'No Eye Gel orders in the last hour, but cart activity unavailable'),
            ({'cart_people_60m':None,'orders_60m':None},'Eye Gel order count unavailable for the last hour; cart activity unavailable'),
        )
        for values,fact in cases:
            with self.subTest(values=values):
                value=entry('order_outage',values)
                self.assertEqual(format_message(value).splitlines()[1],'*'+fact+'.*')
                for action in ('update','attach','thread_update'):
                    value['action']=action
                    self.assertEqual(format_message(value),'🛒 *Possible checkout issue update* · '+fact)

    def test_outage_freshness_singular_and_optional_last_order(self) -> None:
        value=entry('order_outage',{'cart_people_60m':1,'orders_60m':1},context={
            'health':{'last_order':tick(12,12)},
            'source':{'order_poll_at':tick(13,3),'order_poll_success':True,'pagination_complete':True}})
        self.assertEqual(format_message(value),
            '🚨 ACTION NEEDED: Possible checkout issue · Eye Gel\n'+
            '*Only 1 Eye Gel order in the last hour, but 1 visitor added to cart.*\n'+
            "Last order 12:12pm PT · order report up to date (2 min old) · Cart activity alone doesn't prove checkout is down.\n"+
            '<!here> · '+MENTION+' is checking checkout and order reporting · '+DASHBOARD)
        value['values']['orders_60m']=0
        value['context']={'source':{'order_poll_at':tick(12),'order_poll_success':True,'pagination_complete':True}}
        text=format_message(value)
        self.assertIn('*No Eye Gel orders in the last hour',text)
        self.assertIn("Order report not up to date, so we can't confirm orders stopped",text)
        self.assertNotIn('Last order',text)

    def test_outage_unknown_order_count_is_an_explicit_unknown_with_plural_visitors(self) -> None:
        health_cases: "tuple[FormattingHealth, ...]"=({},{'eg_orders_60m':4})
        for visitors,label in ((1,'1 visitor'),(30,'30 visitors')):
            for health in health_cases:
                value=entry('order_outage',{'cart_people_60m':visitors,'orders_60m':None},context={'health':health})
                expected=f'*Eye Gel order count unavailable for the last hour; {label} added to cart.*'
                self.assertEqual(format_message(value).splitlines()[1],expected)
                block=format_blocks(value)[1]
                if block['type']!='section':self.fail('Expected the loud fact section')
                self.assertEqual(block['text']['text'].splitlines()[0],expected)

    def test_loud_order_report_fact_starts_with_a_capital_without_changing_tokens(self) -> None:
        for fresh,expected in (
            (False,"Order report not up to date, so we can't confirm orders stopped"),
            (True,'Order report up to date (0 min old)'),
        ):
            expected+=" · Cart activity alone doesn't prove checkout is down."
            value=entry('order_outage',{'cart_people_60m':30,'orders_60m':0},context={
                'source':{'order_poll_at':tick(),'order_poll_success':fresh,'pagination_complete':True}})
            text=format_message(value)
            self.assertEqual(text.splitlines()[2],expected)
            self.assertEqual(text.splitlines()[3],f'<!here> · {MENTION} is checking checkout and order reporting · {DASHBOARD}')
            block=format_blocks(value)[1]
            if block['type']!='section':self.fail('Expected the loud fact section')
            self.assertEqual(block['text']['text'].splitlines()[1],expected)

    def test_technical_causes_and_watchdog_observations(self) -> None:
        for reasons,cause,pause in (
            ([], 'PostHog timing out for 30 min', 'Conversion alerts paused'),
            (['read_nontransient'],'a required data read failed','Conversion alerts paused'),
            (['cvr_checks_paused'],'last two hourly conversion checks skipped','Conversion checks paused'),
        ):
            value=entry('monitor_read',{'reasons':reasons})
            self.assertEqual(format_message(value),
                f"🛠️ *Monitor can't read its data · Eye Gel* · {cause}\n"+
                f'Monitor problem, not a tracking, sales or funnel problem. {pause}. {MENTION} is looking into it · {DASHBOARD}')
        value=entry('watchdog',{'reasons':['evaluation_stopped','persistent_delivery_failure'],'seconds_since_evaluation':3661})
        self.assertEqual(format_message(value),
            "🛠️ *Monitor issue · Eye Gel* · stopped checking for 1 h 1 min 1 s; can't post alerts to Slack (15+ min)\n"+
            f"Alerts may be missed until it's fixed. {MENTION} is looking into it · {DASHBOARD} · Sent by a separate check of the monitor")

    def test_thread_copy_elapsed_escalation_and_late(self) -> None:
        value=entry('cvr',{'direction':'high','cohort':2890,'converted':174,'p0':.0341},action='update',incident_start=tick(11,5))
        self.assertEqual(format_message(value),'📈 *Conversion rate update* · 174 of 2,890 bought (6.02%) vs 3.41% usual · 2 h in')
        value['action']='escalation';value['late']=True
        self.assertEqual(format_message(value),'🚨 *Conversion rate escalated* · 174 of 2,890 bought (6.02%) vs 3.41% usual · 2 h in · delayed, checked 1:05pm PT')
        value['action']='recovery'
        self.assertEqual(format_message(value),'✅ *Conversion rate resolved* · back to normal for 6 h · 2 h · delayed, checked 1:05pm PT')
        value['incident_start']=None
        self.assertNotIn('2 h',format_message(value))

    def test_contact_policy_and_jargon_every_lifecycle(self) -> None:
        for value in samples().values():
            for action in ('initial','thread_update','attach','escalation','recovery'):
                for severity in ('P1','P2'):
                    with self.subTest(detector=value['detector'],action=action,severity=severity):
                        event: "SampleIntent"={**value,'action':action,'severity':severity}
                        expected=int((action=='initial' and value['detector'] in ('measurement','watchdog','order_outage'))
                            or (action=='escalation' and severity=='P1' and value['detector'] in ('measurement','order_outage')))
                        for output in (format_message(event),json.dumps(format_blocks(event),ensure_ascii=False)):
                            self.assertEqual(output.count(MENTION),expected)
                            self.assertNotIn('<@',output.replace(MENTION,''))
                            self.assertIsNone(JARGON.search(output))

    def test_rendered_contact_is_redacted_before_model_packet(self) -> None:
        from investigator.packet import live
        from investigator.privacy import redact
        for name in ('source_unavailable','low_match_rate','order_outage'):
            value=samples()[name]
            value['incident_id']='copy-test'
            result=live(value)
            self.assertNotIn(TECH_CONTACT,json.dumps(result))
            self.assertEqual(redact(result),result)
