"""Details stay available to the investigator without entering monitor copy."""
from copy import deepcopy
import unittest
from monitor.decode import loads
from monitor.formatting import format_message, format_blocks
from test_monitor_formatting import entry
from test_formatting_parity import write_item


class DiagnosticsParityTests(unittest.TestCase):
    def test_campaign_missing_counts_and_ratio_are_complete_phrases(self) -> None:
        for visitors,buyers,fact in (
            (None,1,'visitor count unavailable, 1 buyer'),
            (10,None,'10 visitors, buyer count unavailable'),
            (None,None,'visitor count unavailable, buyer count unavailable'),
        ):
            for detector,action in (('cvr','initial'),('traffic','attach')):
                value=entry(detector,{'direction':'low','cohort':500,'converted':10,'p0':.05},action=action,
                    context={'traffic':{'direction':'surge','ratio':None},
                             'diagnostics':{'utm_campaign':[['Launch <!here>',visitors,buyers]]}})
                with self.subTest(visitors=visitors,buyers=buyers,detector=detector):
                    text=format_message(value)
                    self.assertIn("'Launch &lt;!here&gt;' ("+fact+')',text)
                    self.assertNotIn('(unavailable typical)',text)
                    self.assertEqual(text.count('<!here>'),int(detector=='cvr'))

    def test_removed_diagnostics_are_not_read_or_mutated(self) -> None:
        for detector in ('cvr','traffic','measurement','order_outage','monitor_read','watchdog'):
            for action in ('initial','update','thread_update','escalation','recovery'):
                value=entry(detector,{'direction':'high'},action=action)
                expected=(format_message(value),format_blocks(value))
                for raw in ('null', '1', '"bad"', '[null]', '[[[],{},null]]'):
                    malformed=loads(raw)
                    write_item(value,'context',{'diagnostics':{'page':malformed,'utm_campaign':malformed}})
                    before=deepcopy(value)
                    with self.subTest(detector=detector,action=action,malformed=malformed):
                        self.assertEqual((format_message(value),format_blocks(value)),expected)
                        self.assertEqual(value,before)
