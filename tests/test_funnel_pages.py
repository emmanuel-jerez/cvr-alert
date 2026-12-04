"""All live URL predicates share exact page and suffix semantics."""
from pathlib import Path
import re
import unittest

from investigator.live import PAGE
from monitor.queries import render
from monitor.dryrun import instant
from monitor.shopify import OrderRead

PAGES = ('eg10-main-shopify', 'eg41-bof', 'eg41-bof-otp-gifts',
         'eg41-bof-gifts', 'eg41-redesign', 'eg41-bof-rd5')


class FunnelPagesTests(unittest.TestCase):
    def test_every_live_regex_accepts_six_pages_and_rejects_lookalikes(self) -> None:
        tick = instant('2026-10-01T13:05:00')
        definitions = {
            'investigator': PAGE,
            **{kind: render(kind, tick, OrderRead(tick))['query']
               for kind in ('hourly', 'health', 'diagnostics')},
            **{name: Path(name).read_text() for name in (
                'queries/alert-cvr-daily.sql', 'queries/orders-buyers-health-daily.sql')},
        }
        for name, sql in definitions.items():
            patterns: list[str] = re.findall(r"'(\^https://deals[^']+\$)'", sql)
            self.assertTrue(patterns, name)
            for pattern in patterns:
                regex = re.compile(pattern.replace('\\\\', '\\'))
                for page in PAGES:
                    for suffix in ('', '/', '?utm_source=test', '#offer', '/?x=1#offer', '/#offer', '?', '#'):
                        with self.subTest(name=name, page=page, suffix=suffix):
                            self.assertIsNotNone(regex.fullmatch('https://deals.beautyco.example/' + page + suffix))
                for page in ('eg41-redesign', 'eg41-bof-rd5'):
                    for url in (f'https://deals.beautyco.example/{page}-v2',
                                f'https://deals.beautyco.example/{page}x',
                                f'https://deals.beautyco.example/{page}/child',
                                f'https://deals.beautyco.example/{page}//',
                                f'http://deals.beautyco.example/{page}',
                                f'https://dealsXbeautyco.example/{page}',
                                f'https://deals.beautyco.example.evil.test/{page}'):
                        with self.subTest(name=name, url=url):
                            self.assertIsNone(regex.fullmatch(url))
