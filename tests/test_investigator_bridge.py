"""Parent-owned accounting across the sandbox file bridge."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from investigator.bridge import ToolBridge, client_call
from investigator.packet import PACKAGE, build
from investigator.tools import FixtureToolbox
from test_monitor_adapters import object_value


class BridgeTests(unittest.TestCase):
    def test_client_receives_parent_id_and_budget_cannot_be_reset(self) -> None:
        case = 'sep22-meta-surge'
        box = FixtureToolbox(PACKAGE / 'fixtures' / case, budget=1)
        args = {'dimension': 'utm_campaign', 'window': build(case)['windows']['default']}
        with TemporaryDirectory(dir=PACKAGE / 'output') as tmp:
            session = Path(tmp)
            with ToolBridge(session, box):
                result = object_value(client_call(session, 'posthog_breakdown', args))
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(result['tool_call_id'], box.execution_log[0]['id'])
                self.assertEqual(box.execution_log[0]['args'], args)
                _ = (session / 'execution.jsonl').write_text('')
                _ = (session / 'session.json').write_text('{"budget": 1000}')
                self.assertEqual(object_value(client_call(session, 'posthog_breakdown', args))['status'], 'budget_exhausted')
            self.assertEqual(len(box.execution_log), 1)
            self.assertEqual(len(list((session / 'requests/done').glob('*.json'))), 2)
