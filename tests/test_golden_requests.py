"""Exact outgoing HogQL, SQL templates, prompt and HTTP bytes; all transports fake."""
import ast
import io
import json
import unittest
from unittest.mock import patch
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, TypedDict, override
from urllib.request import Request
from monitor.decode import loads

from investigator.agent import ResponsesTransport, post_json
from investigator.packet import build
from investigator.prompt import SYSTEM
from investigator.tools import FixtureToolbox, catalogue
from monitor.http import HTTP
from monitor.offline import no_network
from monitor.queries import render
from monitor.routing import CHANNEL
from monitor.shopify import Shopify, OrderRead
from monitor.slack import Slack
from golden_support import ROOT, TICK, golden_json, assert_golden, object_value, string_value


if TYPE_CHECKING:
    from investigator.tools import CatalogueEntry
    from monitor.queries import HogQLQuery
    from monitor.narrowing import JSON


class WireRequest(TypedDict):
    url: str
    method: str
    headers: dict[str, str]
    body: str | None


WireCaptures = TypedDict('WireCaptures', {
    'hogql': dict[str, 'HogQLQuery'],
    'shopify-full-day': list[WireRequest],
    'shopify-three-hour': list[WireRequest],
    'slack': list[WireRequest],
    'responses': list[WireRequest],
    'system_prompt': str,
    'sql': dict[str, dict[str, list[str | None]]],
    'schemas': dict[str, str],
    'responses-tools': dict[str, list['CatalogueEntry']],
    'slack-block-fallback': list[WireRequest],
})


def wire_capture(target: str, action: Callable[[], object], responses: list[object]) -> list[WireRequest]:
    requests: list[WireRequest] = []
    def urlopen(request: Request, **kwargs: object) -> io.BytesIO:
        _ = kwargs
        data = request.data
        if data is not None and not isinstance(data, bytes):raise AssertionError('golden request body is not bytes')
        requests.append({'url': request.full_url, 'method': request.get_method(),
                         'headers': dict(request.header_items()),
                         'body': data.decode() if data is not None else None})
        return io.BytesIO(json.dumps(responses.pop(0)).encode())
    with patch(target, side_effect=urlopen):_ = action()
    if responses:raise AssertionError('unused fake responses')
    return requests


def sql_templates(path: Path) -> dict[str, list[str | None]]:
    # Freeze the SQL argument expressions, including dynamic table/clock templates.
    # An annotation or a change to surrounding control flow does not alter these.
    source = path.read_text(); tree = ast.parse(source); out: dict[str, list[str | None]] = {}
    def walk(node: ast.AST, scope: str = '') -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = scope + '.' + node.name if scope else node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'sql':
            out.setdefault(scope, []).append(ast.get_source_segment(source, node.args[0]))
        if isinstance(node, ast.FunctionDef) and node.name == 'clock':
            out[scope + ':expression'] = [ast.get_source_segment(source, child.value) if child.value is not None else None
                                        for child in node.body if isinstance(child, ast.Return)]
        for child in ast.iter_child_nodes(node):walk(child, scope)
    walk(tree)
    return out


def capture_requests() -> WireCaptures:
    tokens: dict[tuple[str, bytes], tuple[str, float]] = {}
    with no_network(), patch('monitor.shopify._TOKENS', tokens):
        hogql = {kind + (':warehouse' if orders is None else ':orders'): render(kind, TICK, orders)
                             for kind in ('hourly', 'health', 'ingestion', 'diagnostics')
                             for orders in (None, OrderRead(TICK, orders=[('0', TICK-600, 'website'),
                                                                         ('1', TICK-300, 'non_website'),
                                                                         ('2', TICK+300, 'unclassified')]))}
        # Synthetic order IDs exist only as query parameters, never personal/order rows.
        order = dict(id='gid://shopify/Order/0', legacyResourceId='0',
                     createdAt='2026-09-24T19:00:00Z', sourceName='synthetic', app=None,
                     test=False, tags=[], lineItems={'nodes': [], 'pageInfo': {'hasNextPage': True, 'endCursor': 'lines-1'}})
        def page(nodes: Iterable[object] = (), cursor: str | None = None) -> dict[str, object]:
            return {'data': {'orders': {'nodes': list(nodes), 'pageInfo': {'hasNextPage': bool(cursor), 'endCursor': cursor}}}}
        responses: list[object] = [{'access_token': 'synthetic-token', 'expires_in': 86400}, page([order], 'orders-1'),
                     {'data': {'order': {'lineItems': {'nodes': [], 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}, page()]
        tokens.clear()
        try:
            def shopify() -> None:
                shop = Shopify('synthetic-client', 'synthetic-secret', HTTP(), clock=lambda:TICK)
                result = shop.read(TICK)
                if not result.success:raise AssertionError('fake paginated order read failed')
            shopify_full_day = wire_capture('monitor.http.urlopen', shopify, responses)
            tokens.clear()
            def short_shopify() -> None:
                shop = Shopify('synthetic-client', 'synthetic-secret', HTTP(), clock=lambda:TICK)
                if not shop.read(TICK, False).success:raise AssertionError('fake short order read failed')
            shopify_three_hour = wire_capture('monitor.http.urlopen', short_shopify,
                                                        [{'access_token': 'synthetic-token', 'expires_in': 86400}, page()])
        finally:tokens.clear()
        def send_slack() -> None:
            # Gate patched inside this offline test; no MONITOR_MODE=live environment.
            client = Slack('synthetic-token', HTTP())
            _ = client.send('synthetic-key', 'Synthetic offline message.', blocks=[{'type': 'section', 'text': {'type': 'mrkdwn', 'text': 'Offline.'}}])
            _ = client.send('synthetic-reply', 'Synthetic reply.', parent='1.000000',broadcast=True)
            _ = client.lookup('absent', oldest=TICK)
            _ = client.lookup('absent', parent='1.000000')
            _ = client.acknowledged('1.000000')
        responses = [{'ok': True, 'ts': '1.000000'}, {'ok': True, 'ts': '2.000000'},
                     {'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 'next'}},
                     {'ok': True, 'messages': [], 'response_metadata': {}},
                     {'ok': True, 'messages': [], 'response_metadata': {}},
                     {'ok': True, 'message': {'reactions': []}}]
        with patch('monitor.slack.enabled', return_value=True):
            slack = wire_capture('monitor.http.urlopen', send_slack, responses)
        packet = build('sep22-meta-surge')
        box = FixtureToolbox(ROOT / 'investigator/fixtures/sep22-meta-surge')
        answer = dict(summary='The cause remains undetermined.', likely=[],
                      undetermined=[{'question': 'What changed?', 'blocked_by': 'Missing change history.'}], actions=[])
        responses = [dict(status='completed', id='response-1', model='synthetic-model', output=[dict(
            type='function_call', call_id='call-1', name='posthog_breakdown',
            arguments=json.dumps({'dimension': 'utm_campaign', 'window': object_value(packet['windows'])['default']}))]),
            dict(status='completed', id='response-2', model='synthetic-model', output=[dict(
                type='message', content=[{'type': 'output_text', 'text': json.dumps(answer)}])])]
        def openai() -> None:_ = ResponsesTransport('synthetic-key', http=post_json).run(packet, box, 1)
        openai_requests = wire_capture('investigator.agent.urlopen', openai, responses)
        system_prompt = SYSTEM
        sql = {path: sql_templates(ROOT / path) for path in ('monitor/store.py', 'investigator/store.py')}
        schemas = {path: (ROOT / path).read_text() for path in ('monitor/schema.sql', 'investigator/schema.sql')}
        responses_tools = {detector: catalogue(detector)
                                       for detector in ('measurement', 'order_outage', 'traffic', 'cvr')}
        def slack_fallback() -> None:
            client = Slack('synthetic-token', HTTP())
            _ = client.send('synthetic-fallback', 'Synthetic offline fallback.', parent='1.000000',
                        blocks=[{'type': 'section', 'text': {'type': 'mrkdwn', 'text': 'Offline.'}}],broadcast=True)
        with patch('monitor.slack.enabled', return_value=True):
            slack_block_fallback = wire_capture('monitor.http.urlopen', slack_fallback,
                                                          [{'ok': False, 'error': 'invalid_blocks'},
                                                           {'ok': True, 'ts': '3.000000'}])
    return {'hogql': hogql, 'shopify-full-day': shopify_full_day, 'shopify-three-hour': shopify_three_hour, 'slack': slack, 'responses': openai_requests, 'system_prompt': system_prompt, 'sql': sql, 'schemas': schemas, 'responses-tools': responses_tools, 'slack-block-fallback': slack_block_fallback}


class RequestSnapshotTests(unittest.TestCase):
    actual: ClassVar[WireCaptures]
    expected: ClassVar["JSON"]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.actual = capture_requests()
        cls.expected = golden_json('requests.json')

    def test_all_requests_match_wire_snapshots(self) -> None:
        assert_golden(self, self.actual, self.expected)

    def test_snapshots_cover_pagination_forms_and_finalisation(self) -> None:
        self.assertEqual(len(self.actual['hogql']), 8)
        self.assertEqual(len(self.actual['shopify-full-day']), 4)
        self.assertIn('application/x-www-form-urlencoded', self.actual['shopify-full-day'][0]['headers'].values())
        self.assertEqual(object_value(loads(string_value(self.actual['responses'][1]['body'])))['tool_choice'], 'none')
        self.assertEqual(object_value(loads(string_value(self.actual['slack'][0]['body'])))['channel'], CHANNEL)
        self.assertIn('include_all_metadata=true', string_value(self.actual['slack'][2]['body']))
        self.assertEqual(set(self.actual['responses-tools']), {'measurement', 'order_outage', 'traffic', 'cvr'})
        first, retry = self.actual['slack-block-fallback']
        rejected = object_value(loads(string_value(first['body']))); fallback = object_value(loads(string_value(retry['body'])))
        self.assertIn('blocks', rejected)
        self.assertNotIn('blocks', fallback)
        self.assertEqual(fallback, {key: value for key, value in rejected.items() if key != 'blocks'})
        self.assertEqual(retry['url'], 'https://slack.com/api/chat.postMessage')
