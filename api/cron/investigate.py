"""Independent, authenticated investigator cron. No live work on import."""
from http.server import BaseHTTPRequestHandler
import hmac
import json
import logging
import os
import time
from typing import override

from investigator.runtime import run


def authorized(header: str | None) -> bool:
    secret = os.environ.get('CRON_SECRET')
    return bool(secret) and hmac.compare_digest((header or '').encode(), ('Bearer ' + secret).encode())


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        started = time.monotonic()
        if not authorized(self.headers.get('Authorization')):
            self.send_response(401); self.end_headers(); return
        try:
            result = run(started=started)
            body = json.dumps({'state': result['state']}).encode()
            status = 503 if result['state'] == 'disabled' else 200
        except Exception as error:
            logging.getLogger(__name__).error('Investigator run failed: %s', type(error).__name__)
            body, status = b'{"state":"failed"}', 500
        self.send_response(status); self.send_header('Content-Type', 'application/json')
        self.end_headers(); _ = self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass
