"""The monitor’s Vercel cron entry point."""
from http.server import BaseHTTPRequestHandler
import hmac
import json
import logging
import os
from datetime import datetime, timezone
import time
from typing import override
from monitor.runner import run, Disabled


def authorized(header: str | None) -> bool:
    secret=os.environ.get('CRON_SECRET')
    return bool(secret) and hmac.compare_digest((header or '').encode(), ('Bearer '+secret).encode())


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        started=time.monotonic()
        if not authorized(self.headers.get('Authorization')):
            self.send_response(401);self.end_headers();return
        try:
            result=run(datetime.now(timezone.utc),started=started)
            projection: dict[str, object]={}
            if 'state' in result:projection['state']=result['state']
            if 'tick' in result:projection['tick']=result['tick']
            body=json.dumps(projection).encode()
            status=200
        except Disabled:
            # Explicit, so a disabled deployment never looks like a healthy committed run.
            body=b'{"state":"disabled"}';status=503
        except Exception as error:
            logging.getLogger(__name__).error('Monitor run failed: %s', type(error).__name__)
            body=b'{"state":"failed"}';status=500
        self.send_response(status);self.send_header('Content-Type','application/json')
        self.end_headers();_ = self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass
