import test from 'node:test';
import assert from 'node:assert/strict';
import { Watchdog } from './logic.js';

function harness(options = {}) {
  let now = 1784138400;
  const values = new Map();
  const requests = [], emails = [], logs = [], responses = [], emailResponses = [];
  const env = {PING_TOKEN: 'dummy-ping-token', SLACK_BOT_TOKEN: 'dummy-slack-token',
    POSTING_ENABLED: 'true', EMAIL_FROM: '', EMAIL_TO: 'ops@example.com', ...options.env};
  const storage = {
    async get(key) { return structuredClone(values.get(key)); },
    async put(key, value) { values.set(key, structuredClone(value)); },
  };
  const dependencies = {storage, env, clock: () => now, log: entry => logs.push(entry),
    fetch: async (url, init) => {
      requests.push({url, ...init, body: JSON.parse(init.body)});
      const result = responses.shift() ?? {ok: true, ts: `${requests.length}.000001`};
      if (result instanceof Error) throw result;
      if (typeof result === 'function') return result();
      return Response.json(result.body ?? result, {status: result.status ?? 200});
    },
    email: options.email === false ? undefined : {async send(message) {
      emails.push(message);
      const result = emailResponses.shift();
      if (result instanceof Error) throw result;
      return {messageId: 'email-id'};
    }},
  };
  let app = new Watchdog(dependencies);
  return {
    env, requests, emails, logs, responses, emailResponses,
    advance: seconds => { now += seconds; },
    restart: () => { app = new Watchdog(dependencies); },
    ping: () => app.ping(),
    fail: () => app.fail(),
    status: async () => (await app.status()).json(),
    test: () => app.test(),
    check: () => app.check(),
  };
}

test('status starts disarmed and contains no secrets', async () => {
  const h = harness();
  const status = await h.status();
  assert.equal(status.armed, false);
  assert.equal(status.seconds_since_last_ping, null);
  assert.equal(status.seconds_since_last_fail, null);
  assert.deepEqual(status.reasons, []);
  assert.equal(status.incident, null);
  assert.equal(status.posting_enabled, true);
  assert.equal(status.email_configured, false);
  assert.equal(h.requests.length, 0);
  assert.equal(JSON.stringify(status).includes(h.env.PING_TOKEN), false);
});

test('success ping arms and persists, fail ping records time without arming', async () => {
  const h = harness();
  assert.equal(await (await h.fail()).text(), 'ok');
  h.advance(50);
  assert.equal((await h.status()).armed, false);
  assert.equal((await h.status()).seconds_since_last_fail, 50);
  assert.equal(await (await h.ping()).text(), 'ok');
  h.advance(20);
  h.restart();
  assert.equal((await h.status()).armed, true);
  assert.equal((await h.status()).seconds_since_last_ping, 20);
  assert.equal((await h.status()).seconds_since_last_fail, 70);
  assert.equal(h.requests.length, 0);
});

test('evaluation reason requires arming and strictly more than 900 seconds', async () => {
  const h = harness();
  h.advance(10000);
  assert.deepEqual((await h.status()).reasons, []);
  await h.ping();
  h.advance(900);
  assert.deepEqual((await h.status()).reasons, []);
  h.advance(1);
  assert.deepEqual((await h.status()).reasons, ['evaluation_stopped']);
});

test('fail reason lasts through 1200 seconds, including before arming', async () => {
  const h = harness();
  await h.fail();
  assert.deepEqual((await h.status()).reasons, ['persistent_delivery_failure']);
  h.advance(1200);
  assert.deepEqual((await h.status()).reasons, ['persistent_delivery_failure']);
  h.advance(1);
  assert.deepEqual((await h.status()).reasons, []);
  await h.ping();
  await h.fail();
  h.advance(901);
  assert.deepEqual((await h.status()).reasons, ['evaluation_stopped', 'persistent_delivery_failure']);
});

test('cron is quiet before arming and posts one initial incident with monitor copy and metadata', async () => {
  const h = harness();
  await h.check();
  assert.equal(h.requests.length, 0);
  await h.ping();
  h.advance(900);
  await h.check();
  assert.equal(h.requests.length, 0);
  h.advance(1);
  await h.check();
  const status = await h.status();
  assert.equal(status.incident.slack_initial_posted, true);
  assert.equal(status.incident.email_sent, false);
  assert.deepEqual(status.incident.reasons, ['evaluation_stopped']);
  assert.equal(h.requests.length, 1);
  const sent = h.requests[0];
  assert.equal(sent.url, 'https://slack.com/api/chat.postMessage');
  assert.equal(sent.method, 'POST');
  assert.equal(sent.headers.Authorization, 'Bearer dummy-slack-token');
  assert.equal(sent.headers['Content-Type'], 'application/json');
  assert.equal(sent.body.channel, 'C0EXAMPLE01');
  assert.deepEqual(sent.body.metadata, {event_type: 'cvr_watchdog', event_payload: {incident_id: status.incident.id}});
  assert.ok(sent.body.text.includes('stopped checking for 15 min 1 s'));
  assert.equal(sent.body.blocks.length, 1);
  assert.equal(sent.body.thread_ts, undefined);
  await h.ping();
  await h.fail();
  h.restart();
  await h.check();
  assert.equal(h.requests.length, 1, 'changing reasons does not post an update');
});

test('failed initial posts retry the same incident after restart on each check', async () => {
  for (const failure of [new Error('secret network detail'), {ok: false, error: 'not_authed'},
    {ok: true}, {status: 503, body: {ok: true, ts: 'invalid-success'}}]) {
    const h = harness();
    await h.ping();
    await h.fail();
    h.responses.push(failure);
    await h.check();
    const first = await h.status();
    assert.equal(first.incident.slack_initial_posted, false);
    h.restart();
    h.advance(300);
    await h.check();
    const second = await h.status();
    assert.equal(second.incident.id, first.incident.id);
    assert.equal(second.incident.slack_initial_posted, true);
    assert.deepEqual(h.requests[1].body, h.requests[0].body);
  }
});

test('only definite block rejections authorize one text-only retry', async () => {
  for (const error of ['invalid_blocks', 'invalid_blocks_format', 'msg_blocks_too_long']) {
    const h = harness();
    await h.ping();
    await h.fail();
    h.responses.push({ok: false, error}, {ok: false, error});
    await h.check();
    assert.equal(h.requests.length, 2);
    const {blocks, ...textOnly} = h.requests[0].body;
    assert.ok(blocks);
    assert.deepEqual(h.requests[1].body, textOnly);
    assert.equal((await h.status()).incident.slack_initial_posted, false);
    h.responses.push({ok: false, error});
    await h.check();
    assert.equal((await h.status()).incident.slack_initial_posted, true);
    assert.equal(h.requests.length, 4);
  }
  for (const failure of [{ok: false, error: 'blocks_maybe'},
    {status: 500, body: {ok: false, error: 'invalid_blocks'}}, new Error('invalid_blocks')]) {
    const h = harness();
    await h.ping();
    await h.fail();
    h.responses.push(failure);
    await h.check();
    assert.equal(h.requests.length, 1);
  }
});

test('recovery replies in the initial thread and retries without closing early', async () => {
  const h = harness();
  await h.ping();
  h.advance(901);
  await h.check();
  const id = (await h.status()).incident.id;
  await h.ping();
  h.responses.push({ok: false, error: 'ratelimited'});
  await h.check();
  assert.equal((await h.status()).incident.id, id);
  assert.equal(h.requests[1].body.thread_ts, '1.000001');
  assert.ok(h.requests[1].body.text.includes('Monitor issue resolved'));
  assert.equal(h.requests[1].body.text.includes('<@'), false);
  h.advance(300);
  h.restart();
  await h.check();
  assert.equal((await h.status()).incident, null);
  assert.deepEqual(h.requests[2].body, h.requests[1].body);
  h.advance(601);
  await h.check();
  assert.notEqual((await h.status()).incident.id, id, 'next incident gets a new id');
});

test('an undelivered incident clears silently, and returning reasons cancel pending recovery', async () => {
  const h = harness();
  await h.ping();
  await h.fail();
  h.responses.push(new Error('offline'));
  await h.check();
  h.advance(1201);
  await h.ping();
  await h.check();
  assert.equal((await h.status()).incident, null);
  assert.equal(h.requests.length, 1);
  await h.ping();
  h.advance(901);
  await h.check();
  const id = (await h.status()).incident.id;
  await h.ping();
  h.responses.push(new Error('offline'));
  await h.check();
  h.advance(901);
  await h.check();
  assert.equal(h.requests.length, 3, 'no recovery when reasons have returned');
  assert.equal((await h.status()).incident.id, id);
  await h.ping();
  await h.check();
  assert.equal((await h.status()).incident, null);
  assert.notEqual(h.requests[3].body.text, h.requests[2].body.text, 'new recovery time after relapse');
});

test('posting gate, including an absent setting, sends nothing and preserves pending deliveries', async () => {
  for (const gate of ['false', 'TRUE', '', undefined]) {
    const h = harness({env: {POSTING_ENABLED: gate, EMAIL_FROM: 'sender@example.com'}});
    if (gate === undefined) delete h.env.POSTING_ENABLED;
    await h.ping();
    await h.fail();
    await h.check();
    assert.equal(h.requests.length, 0);
    assert.equal(h.emails.length, 0);
    assert.equal((await h.status()).incident, null);
    assert.equal((await h.status()).posting_enabled, false);
    assert.equal((await h.test()).status, 403);
    assert.equal(h.requests.length, 0);
    assert.equal(h.emails.length, 0);
  }
  const h = harness();
  await h.ping();
  await h.fail();
  await h.check();
  const incident = (await h.status()).incident;
  h.env.POSTING_ENABLED = 'false';
  h.advance(1201);
  await h.ping();
  await h.check();
  assert.deepEqual((await h.status()).incident, incident);
  assert.equal(h.requests.length, 1);
  h.env.POSTING_ENABLED = 'true';
  await h.check();
  assert.equal((await h.status()).incident, null);
  assert.equal(h.requests.length, 2);
});

test('email fallback sends the initial once per incident and its recovery, with identical plain text', async () => {
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  assert.equal((await h.status()).email_configured, true);
  await h.ping();
  await h.fail();
  h.responses.push(new Error('offline'), {ok: false});
  await h.check();
  assert.equal(h.emails.length, 1);
  assert.deepEqual(h.emails[0], {from: 'sender@example.com', to: 'ops@example.com',
    subject: "🛠️ *Monitor issue · Eye Gel* · can't post alerts to Slack (15+ min)", text: h.requests[0].body.text});
  assert.equal((await h.status()).incident.email_sent, true);
  h.restart();
  h.advance(300);
  await h.check();
  assert.equal(h.emails.length, 1);
  h.advance(901);
  await h.ping();
  await h.check();
  assert.equal(h.requests.length, 2, 'no Slack recovery for an initial that never posted');
  assert.equal(h.emails.length, 2);
  assert.ok(h.emails[1].text.includes('Monitor issue resolved'));
  assert.equal(h.emails[1].text.includes('<@'), false);
  assert.equal((await h.status()).incident, null);
  await h.check();
  assert.equal(h.emails.length, 2);
});

test('failed or unconfigured recovery email closes the incident and a later outage posts anew', async () => {
  for (const emailOutcome of ['failed', 'not_configured']) {
    const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
    await h.ping();
    await h.fail();
    h.responses.push({ok: false});
    await h.check(); // email initial
    await h.check(); // Slack initial succeeds on retry
    const firstId = (await h.status()).incident.id;
    h.advance(1201);
    await h.ping();
    if (emailOutcome === 'failed') h.emailResponses.push(new Error('email unavailable'));
    else h.env.EMAIL_FROM = '';
    await h.check();
    assert.equal(h.logs.at(-1).email, emailOutcome);
    assert.equal((await h.status()).incident, null);
    assert.equal(h.requests[2].body.thread_ts, '2.000001');
    const emailAttempts = h.emails.length;
    h.restart();
    await h.check();
    assert.equal(h.requests.length, 3, 'acknowledged recovery is never repeated');
    assert.equal(h.emails.length, emailAttempts, 'recovery email is best-effort, without retries');
    await h.fail();
    await h.check();
    assert.notEqual((await h.status()).incident.id, firstId);
    assert.equal(h.requests.length, 4);
    assert.equal(h.requests[3].body.thread_ts, undefined);
    assert.ok(h.requests[3].body.text.startsWith('🛠️ *Monitor issue · Eye Gel*'));
  }
});

test('an emailed incident survives a relapse before Slack recovery and emails recovery only at close', async () => {
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  await h.ping();
  await h.fail();
  h.responses.push({ok: false});
  await h.check();
  await h.check();
  const id = (await h.status()).incident.id;
  h.advance(1201);
  await h.ping();
  h.responses.push({ok: false});
  await h.check();
  assert.equal(h.emails.length, 1, 'no recovery email before closing');
  assert.equal((await h.status()).incident.id, id);
  await h.fail();
  h.restart();
  await h.check();
  assert.equal((await h.status()).incident.id, id);
  assert.equal(h.requests.length, 3, 'relapse cancels pending recovery without reposting initial');
  h.advance(1201);
  await h.ping();
  await h.check();
  assert.equal(h.requests[3].body.thread_ts, '2.000001');
  assert.equal(h.emails.length, 2);
  assert.equal(h.emails[1].text, h.requests[3].body.text);
  assert.equal((await h.status()).incident, null);
});

test('Slack recovery failure never emails the initial copy for an incident that was not emailed', async () => {
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  await h.ping();
  await h.fail();
  await h.check();
  h.advance(1201);
  await h.ping();
  h.responses.push({ok: false});
  await h.check();
  assert.equal(h.emails.length, 0);
  assert.ok((await h.status()).incident);
  await h.check();
  assert.equal(h.emails.length, 0);
  assert.equal((await h.status()).incident, null);
});

test('test endpoint sends labelled, mention-free Slack and email without changing incident state', async () => {
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  await h.ping();
  await h.fail();
  await h.check();
  const before = await h.status();
  const response = await h.test();
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {slack: 'sent', email: 'sent'});
  assert.equal(h.requests.length, 2);
  assert.equal(h.emails.length, 1);
  const message = h.requests[1].body;
  assert.equal(message.thread_ts, undefined);
  assert.match(message.text, /^TEST:.*test of the separate monitor check.*No action is needed\.$/);
  assert.doesNotMatch(JSON.stringify(message), /<[@!]|P1/);
  assert.equal(h.emails[0].text, message.text);
  assert.deepEqual(await h.status(), before);
  h.responses.push({ok: false});
  h.emailResponses.push(new Error('secret detail'));
  assert.deepEqual(await (await h.test()).json(), {slack: 'rejected', email: 'failed'});
  h.env.EMAIL_FROM = '';
  assert.deepEqual(await (await h.test()).json(), {slack: 'sent', email: 'not_configured'});
  h.env.POSTING_ENABLED = 'false';
  const count = h.requests.length;
  const disabled = await h.test();
  assert.equal(disabled.status, 403);
  assert.deepEqual(await disabled.json(), {slack: 'disabled', email: 'disabled'});
  assert.equal(h.requests.length, count);
});

test('email is disabled with an empty sender or absent binding, and failures can retry', async () => {
  const disabled = harness();
  await disabled.ping();
  await disabled.fail();
  disabled.responses.push({ok: false});
  await disabled.check();
  assert.equal(disabled.emails.length, 0);
  assert.equal((await disabled.status()).email_configured, false);
  const missing = harness({env: {EMAIL_FROM: 'sender@example.com'}, email: false});
  await missing.ping();
  await missing.fail();
  missing.responses.push({ok: false});
  await missing.check();
  assert.equal((await missing.status()).email_configured, false);
  assert.equal(missing.emails.length, 0);
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  await h.ping();
  await h.fail();
  h.responses.push({ok: false}, {ok: false});
  h.emailResponses.push(new Error('email unavailable'));
  await h.check();
  assert.equal((await h.status()).incident.email_sent, false);
  await h.check();
  assert.equal((await h.status()).incident.email_sent, true);
  assert.equal(h.emails.length, 2);
});

test('each RPC and check logs one structured, sanitized outcome including disabled previews', async () => {
  const h = harness({env: {POSTING_ENABLED: 'false'}});
  await h.ping();
  h.logs.length = 0;
  await h.fail();
  assert.equal(h.logs.length, 1);
  assert.equal(h.logs[0].kind, 'rpc');
  assert.equal(h.logs[0].action, 'fail');
  await h.check();
  assert.equal(h.logs.length, 2);
  assert.deepEqual(h.logs[1].reasons, ['persistent_delivery_failure']);
  assert.equal(h.logs[1].action, 'would_initial');
  assert.equal(h.logs[1].slack, 'disabled');
  assert.equal(h.logs[1].email, 'not_configured');
  h.env.POSTING_ENABLED = 'true';
  h.responses.push(new Error(`sensitive ${h.env.SLACK_BOT_TOKEN}`));
  await h.check();
  assert.equal(h.logs.length, 3);
  assert.equal(h.logs[2].slack, 'network_error');
  assert.equal(h.logs[2].email, 'not_configured');
  assert.doesNotMatch(JSON.stringify(h.logs), /dummy-ping-token|dummy-slack-token|wrong-token|https:|sensitive|Next steps/);
});

test('concurrent checks and pings serialize across network awaits', async () => {
  const h = harness();
  await h.ping();
  h.advance(901);
  let release;
  let entered;
  const waiting = new Promise(resolve => { entered = resolve; });
  const response = new Promise(resolve => { release = resolve; });
  h.responses.push(() => { entered(); return response; });
  const first = h.check();
  await waiting;
  const ping = h.ping();
  const second = h.check();
  release(Response.json({ok: true, ts: 'parent.1'}));
  await Promise.all([first, ping, second]);
  assert.equal(h.requests.length, 2, 'one initial followed by one recovery');
  assert.equal(h.requests[1].body.thread_ts, 'parent.1');
  assert.equal((await h.status()).incident, null);
  assert.equal((await h.status()).seconds_since_last_ping, 0);
});

test('an incident never posted to Slack closes even when its recovery email fails', async () => {
  const h = harness({env: {EMAIL_FROM: 'sender@example.com'}});
  await h.ping();
  await h.fail();
  h.responses.push({ok: false});
  await h.check();
  h.advance(1201);
  await h.ping();
  h.emailResponses.push(new Error('email unavailable'));
  await h.check();
  assert.equal(h.logs.at(-1).email, 'failed');
  assert.equal((await h.status()).incident, null);
  assert.equal(h.requests.length, 1, 'no Slack recovery for an undelivered initial');
  assert.equal(h.emails.length, 2);
  assert.ok(h.emails[1].text.includes('Monitor issue resolved'));
  h.restart();
  await h.check();
  assert.equal(h.emails.length, 2, 'no recovery email retry');
});

test('fail pings before the first success ping never open an incident', async () => {
  const h = harness();
  await h.fail();
  await h.check();
  assert.equal((await h.status()).armed, false);
  assert.equal((await h.status()).incident, null);
  assert.equal(h.requests.length, 0);
  assert.equal(h.emails.length, 0);
  await h.ping();
  await h.check();
  assert.deepEqual((await h.status()).incident.reasons, ['persistent_delivery_failure']);
  assert.equal(h.requests.length, 1);
});
