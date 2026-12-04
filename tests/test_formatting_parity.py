"""Partial renderer inputs and native failures for values still displayed."""
import json
from typing import TYPE_CHECKING, TypeGuard
import unittest

from monitor.formatting import format_blocks, format_message
from golden_support import assert_clean_separators

if TYPE_CHECKING:
    from monitor.formatting import FormattingIntent, FormattingValues


def is_fixture_record(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def write_item(record: object, key: str, value: object) -> None:
    # Deliberately corrupt a fixture as an external untyped writer could.
    if not is_fixture_record(record):
        raise TypeError('Expected a fixture dict')
    record[key] = value


def delete_item(record: object, key: str) -> None:
    if not is_fixture_record(record):
        raise TypeError('Expected a fixture dict')
    del record[key]


def intent(detector: str, values: "FormattingValues | None" = None) -> "FormattingIntent":
    return {'detector': detector, 'time': 1790107500, 'values': values or {},
            'action': 'initial', 'context': {}}


class FormattingParityTests(unittest.TestCase):
    def test_every_detector_action_handles_full_and_null_metrics_without_placeholder_counts(self) -> None:
        from test_slack_blocks import block_text
        baseline: "FormattingValues"={
            'cohort':4000,'converted':84,'rate':.021,'p0':.036,
            'visitors':214,'expected':550,'ratio':.39,'capture':9/13,
            'orders_3h':13,'matched_orders_3h':9,'buyers_3h':40,'linkage':.6,
            'pageviews_30m':101,'pageviews_expected':742,'cart_people_60m':30,
            'orders_60m':0,'seconds_since_evaluation':3661,
            'reasons':['degraded_linkage','capture_below_floor','pageview_loss_availability_check','evaluation_stopped'],
        }
        numeric_fields=tuple(key for key,value in baseline.items() if type(value) in (int,float))
        for detector,directions in (
            ('cvr',('low','high',None)),('traffic',('collapse','surge',None)),
            ('measurement',(None,)),('order_outage',(None,)),('monitor_read',(None,)),('watchdog',(None,)),
        ):
            for direction in directions:
                for severity in ('P1','P2'):
                    for action in ('initial','update','attach','thread_update','escalation','recovery'):
                        for missing in (*numeric_fields,'all','none'):
                            values: "FormattingValues"={**baseline,'direction':direction}
                            if missing!='none':
                                for field in numeric_fields if missing=='all' else (missing,):write_item(values,field,None)
                            value=intent(detector,values)
                            value['action']=action;value['severity']=severity
                            with self.subTest(detector=detector,direction=direction,severity=severity,action=action,missing=missing):
                                text=format_message(value)
                                layout=format_blocks(value)
                                assert_clean_separators(self,text)
                                assert_clean_separators(self,block_text(layout))
                                for fragment in ('unavailable of','of unavailable','unavailable added','unavailable visitors',
                                                 'unavailable eye gel','unavailable usual','unavailable%','unavailable buyers',
                                                 'unavailable orders','unavailable page views','unavailable bought','only unavailable',
                                                 'dropped to unavailable'):
                                    self.assertNotIn(fragment,text.lower())
                                self.assertEqual(block_text(layout),text)
                                self.assertLess(len(layout),50)

    def test_partial_records_have_readable_fallbacks(self) -> None:
        for detector in ('cvr','traffic','measurement','order_outage','watchdog','monitor_read'):
            for action in ('initial','thread_update','attach','escalation','recovery'):
                value=intent(detector)
                value['action']=action
                for renderer in (format_message,format_blocks):
                    with self.subTest(detector=detector,action=action):
                        text=json.dumps(renderer(value),ensure_ascii=False)
                        self.assertNotIn('None',text)
                        self.assertNotIn('unavailable%',text)
                        self.assertNotIn('duration',text)

    def test_remaining_required_and_numeric_reads_keep_native_failures(self) -> None:
        for field in ('detector','values','time'):
            value=intent('cvr')
            delete_item(value,field)
            for renderer in (format_message,format_blocks):
                with self.subTest(field=field),self.assertRaises(KeyError) as caught:
                    _ = renderer(value)
                self.assertIs(type(caught.exception),KeyError)
                self.assertEqual(str(caught.exception),repr(field))
        for field in ('rate','cohort','converted','p0'):
            value=intent('cvr')
            write_item(value['values'],field,'bad')
            for renderer in (format_message,format_blocks):
                with self.subTest(field=field),self.assertRaises(ValueError) as caught:
                    _ = renderer(value)
                self.assertEqual(str(caught.exception),"Unknown format code 'f' for object of type 'str'")

    def test_thread_elapsed_is_shown_only_after_a_full_minute(self) -> None:
        for detector in ('cvr','traffic','measurement','order_outage','monitor_read','watchdog'):
            for action in ('update','thread_update','attach','escalation','recovery'):
                value=intent(detector)
                value['action']=action
                baseline=format_message(value)
                for seconds in (0,1,59,60):
                    value['incident_start']=value['time']-seconds
                    with self.subTest(detector=detector,action=action,seconds=seconds):
                        expected=baseline+(' · 1 min'+('' if action=='recovery' else ' in') if seconds==60 else '')
                        self.assertEqual(format_message(value),expected)
