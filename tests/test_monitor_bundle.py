"""Exercise both live paths from working-tree files filtered by .vercelignore, without network."""
from email.message import Message
from pathlib import Path
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from monitor.offline import no_network


class BundleTests(unittest.TestCase):
    def test_live_path_without_replay_tests_or_evidence(self) -> None:
        root=Path(__file__).resolve().parent.parent
        try:
            tracked=subprocess.check_output(['git','ls-files','-z','-c','-o','--exclude-standard'],cwd=root)
            ignored=subprocess.check_output(['git','ls-files','-z','-i','-c','-o','--exclude-from=.vercelignore'],cwd=root)
        except FileNotFoundError:
            self.skipTest('git is unavailable; cannot select the deployment file set')
        deployed=set(tracked.split(b'\0'))-set(ignored.split(b'\0'))-{b''}
        with tempfile.TemporaryDirectory(prefix='cvr-bundle-') as tmp:
            bundle=Path(tmp)
            for path in sorted(deployed):
                name=os.fsdecode(path)
                (bundle/name).parent.mkdir(parents=True,exist_ok=True)
                _ = shutil.copy2(root/name,bundle/name)
            for name in ('monitor/schema.sql','monitor/blocks.py','investigator/schema.sql','monitor/queries/aggregates.sql',
                    'monitor/queries/warehouse_orders.sql','monitor/queries/eg_orders_view.sql',
                    'config/meta-as32934-prefixes.json'):
                self.assertTrue((bundle/name).is_file(),'missing runtime file: '+name)
            for name in ('replay','tests','evidence','watchdog'):
                self.assertFalse((bundle/name).exists())
            script=r'''
import builtins, importlib.abc, io, os, sys
from pathlib import Path
from unittest.mock import patch
bundle=Path(sys.argv[1]); original=Path(sys.argv[2]);sys.path.insert(0,str(bundle))
class BlockExcluded(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('replay','tests','evidence','watchdog'):
            raise AssertionError('excluded import: '+fullname)
sys.meta_path.insert(0,BlockExcluded())
def guard(opener):
    def opened(path,*args,**kwargs):
        if isinstance(path,(str,bytes,os.PathLike)):
            p=Path(os.fsdecode(path)).resolve()
            if p.is_relative_to(original):raise AssertionError('original repository read')
            if p.is_relative_to(bundle) and p.relative_to(bundle).parts[0] in ('replay','tests','evidence','watchdog'):
                raise AssertionError('excluded file read')
            if p.is_relative_to(bundle/'investigator') and p.relative_to(bundle/'investigator').parts[0] in ('fixtures','output','cases.json'):
                raise AssertionError('offline investigator asset read')
        return opener(path,*args,**kwargs)
    return opened
builtins.open=guard(builtins.open);io.open=guard(io.open)
from monitor.offline import no_network
with no_network(),patch.dict(os.environ,dict(MONITOR_MODE='live',MONITOR_POSTING_ENABLED='true',
        DATABASE_URL='fixture',POSTHOG_API_KEY='fixture',SHOPIFY_CLIENT_ID='fixture-id',SHOPIFY_CLIENT_SECRET='fixture-secret',
        SLACK_BOT_TOKEN='fixture',WATCHDOG_URL='fixture',WATCHDOG_FAIL_URL='fixture'),clear=True):
    from api.cron.tick import handler
    from http.server import BaseHTTPRequestHandler
    from monitor.runner import configured
    from monitor.store import SCHEMA
    from monitor.queries import render
    from monitor.shopify import OrderRead
    assert issubclass(handler,BaseHTTPRequestHandler)
    with patch('monitor.store.PostgresStore'):
        services=configured()
    assert services.live
    assert type(services.source).__name__=='LiveSource'
    assert type(services.notifier).__name__=='Slack'
    services.source.begin(1790107500)
    for kind in ('health','hourly','ingestion','diagnostics'):
        query=render(kind,1790107500,OrderRead(1790107500))
        assert query['query'] and 'shopify.orders' not in query['query']
    assert 'CREATE TABLE IF NOT EXISTS monitor_lease' in SCHEMA
    import monitor.decode
    import monitor.responses
    assert not any(name.split('.')[0] in ('replay','tests','evidence','watchdog') for name in sys.modules)
    from api.cron.investigate import handler as investigator_handler
    from investigator.runtime import run as investigate
    from investigator.store import Investigations
    from investigator.packet import live
    from investigator.agent import ScriptedTransport
    from investigator.tools import Toolbox
    from monitor.store import SQLiteStore
    from monitor.slack import DryRunNotifier
    import json, time
    from contextlib import closing
    assert issubclass(investigator_handler,BaseHTTPRequestHandler)
    class Box(Toolbox):
        def __init__(self, **kwargs):super().__init__(kwargs['budget'])
        def _call(self, name, args):return {'status':'error'}
    entry=dict(detector='measurement',time=int(time.time())-60,action='initial',mode='strict',
               severity='P1',incident_id='live:strict:test',values={'state':'alert'},context={})
    for detector in ('measurement','order_outage','traffic','cvr'):
        assert live(dict(entry,detector=detector))['windows']
    answer=dict(summary='Undetermined.',likely=[],undetermined=[dict(question='What changed?',blocked_by='Missing reads')],actions=[])
    with closing(SQLiteStore()) as store:
        Investigations(store).migrate()
        store.sql('INSERT INTO investigator_activation VALUES (1,0)')
        store.sql("INSERT INTO notifications (dedupe_key,incident_id,action,seq,payload,status,message_ts) VALUES (?,?,?,1,?,'sent',?)",
                  ('initial','live:strict:test','initial',json.dumps(entry),str(int(time.time())-1)+'.000000'))
        with patch.dict(os.environ,VERCEL_ENV='production',INVESTIGATOR_POSTING_ENABLED='true'):
            result=investigate(store=store,transport=ScriptedTransport([{'answer':answer}]),toolbox_factory=Box,notifier=DryRunNotifier())
        assert result['state']=='processed'
        assert store.sql('SELECT status FROM investigations').fetchone()['status']=='sent'
print('live bundle imports, queries, prefix config and schema: OK')
'''
            result=subprocess.run([sys.executable,'-I','-B','-c',script,str(bundle),str(root)],cwd=bundle,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('live bundle imports, queries, prefix config and schema: OK',result.stdout)

    def test_handler_logs_only_exception_type(self) -> None:
        from api.cron.tick import handler
        h=handler.__new__(handler);h.headers=Message();h.headers['Authorization']='Bearer fixture';h.wfile=io.BytesIO()
        with no_network(),patch.dict(os.environ,{'CRON_SECRET':'fixture'}),patch.object(h,'send_response') as status,patch.object(h,'send_header'),patch.object(h,'end_headers'):
            with patch('api.cron.tick.run',side_effect=RuntimeError('sensitive-detail-must-not-appear')):
                with self.assertLogs('api.cron.tick',level='ERROR') as logs:h.do_GET()
        status.assert_called_once_with(500)
        self.assertEqual(logs.output,['ERROR:api.cron.tick:Monitor run failed: RuntimeError'])
        self.assertTrue(all(record.exc_info is None for record in logs.records))
        self.assertEqual(h.wfile.getvalue(),b'{"state":"failed"}')
