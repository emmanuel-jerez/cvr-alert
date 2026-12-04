import test from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';

// Fake only the Cloudflare runtime import; execute the real Worker entry in Node.
const hooks = registerHooks({resolve(specifier, context, nextResolve) {
  if (specifier === 'cloudflare:workers') return {
    url: 'data:text/javascript,export class DurableObject {}', shortCircuit: true,
  };
  return nextResolve(specifier, context);
}});
const {default: worker, WatchdogState} = await import('./worker.js');
hooks.deregister();

const request = (path, method = 'GET') => new Request(`https://watchdog.example${path}`, {method});

test('entry rejects invalid tokens, paths and methods without reaching the Durable Object or logging', async t => {
  const log = t.mock.method(console, 'log', () => {});
  const lookups = [];
  const env = {PING_TOKEN: 'dummy-ping-token', WATCHDOG: {getByName(...args) {
    lookups.push(args);
    return {fetch: () => new Response('unexpected DO fetch')};
  }}};
  for (const [path, method] of [
    ['/wrong/ping', 'GET'], ['/wrong/status', 'GET'], ['/wrong/test', 'POST'],
    ['/dummy-ping-tokenx/ping', 'GET'], ['/dummy-ping-toke/ping', 'GET'],
    ['/dummy-ping-token/ping', 'POST'], ['/dummy-ping-token/fail', 'POST'],
    ['/dummy-ping-token/status', 'POST'], ['/dummy-ping-token/test', 'GET'],
    ['/dummy-ping-token/nope', 'GET'], ['/dummy-ping-token/ping/more', 'GET'],
    ['/dummy-ping-token/ping/', 'GET'], ['/', 'GET'],
  ]) {
    const response = await worker.fetch(request(path, method), env);
    assert.equal(response.status, 404);
    assert.equal(await response.text(), '');
  }
  delete env.PING_TOKEN;
  assert.equal((await worker.fetch(request('/dummy-ping-token/ping'), env)).status, 404);
  env.PING_TOKEN = '';
  assert.equal((await worker.fetch(request('/dummy-ping-token/ping'), env)).status, 404);
  assert.equal(lookups.length, 0);
  assert.equal(log.mock.callCount(), 0);
});

test('authenticated entry and cron call URL-free RPC methods on the real Durable Object', async t => {
  const network = t.mock.method(globalThis, 'fetch', () => {throw new Error('unexpected network');});
  const logs = [];
  t.mock.method(console, 'log', line => logs.push(JSON.parse(line)));
  const values = new Map();
  const ctx = {storage: {
    async get(key) {return structuredClone(values.get(key));},
    async put(key, value) {values.set(key, structuredClone(value));},
  }};
  const env = {PING_TOKEN: 'dummy-ping-token', EMAIL_FROM: '', EMAIL_TO: 'ops@example.com'};
  const object = new WatchdogState(ctx, env);
  const calls = [], names = [];
  // The binding boundary forwards to the real DO, recording only RPC arguments.
  const stub = Object.fromEntries(['ping', 'fail', 'status', 'test', 'check'].map(action => [action, (...args) => {
    calls.push({action, args});
    return object[action](...args);
  }]));
  env.WATCHDOG = {getByName(name) {names.push(name); return stub;}};
  const ping = await worker.fetch(request('/dummy-ping-token/ping'), env);
  assert.equal(ping.status, 200);
  assert.equal(await ping.text(), 'ok');
  const fail = await worker.fetch(request('/dummy-ping-token/fail'), env);
  assert.equal(fail.status, 200);
  assert.equal(await fail.text(), 'ok');
  const statusResponse = await worker.fetch(request('/dummy-ping-token/status'), env);
  assert.equal(statusResponse.status, 200);
  const status = await statusResponse.json();
  assert.equal(status.armed, true);
  assert.deepEqual(status.reasons, ['persistent_delivery_failure']);
  assert.equal(status.posting_enabled, false);
  assert.equal(status.email_configured, false);
  const testResponse = await worker.fetch(request('/dummy-ping-token/test', 'POST'), env);
  assert.equal(testResponse.status, 403);
  assert.deepEqual(await testResponse.json(), {slack: 'disabled', email: 'disabled'});
  await worker.scheduled({}, env);
  assert.deepEqual(calls, ['ping', 'fail', 'status', 'test', 'check'].map(action => ({action, args: []})));
  assert.deepEqual(names, Array(5).fill('cvr-watchdog'));
  assert.equal(logs.length, 5, 'one outcome per RPC, no entry logging');
  assert.equal(logs.at(-1).action, 'would_initial');
  assert.doesNotMatch(JSON.stringify({logs, status}), /dummy-ping-token|https:|Next steps/);
  assert.equal(network.mock.callCount(), 0);
});
