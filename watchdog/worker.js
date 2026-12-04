import { DurableObject } from 'cloudflare:workers';
import { Watchdog, tokenMatches } from './logic.js';

export class WatchdogState extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.watchdog = new Watchdog({storage: ctx.storage, env,
      fetch: (url, init) => fetch(url, init), email: env.send_email,
      clock: () => Date.now() / 1000, log: outcome => console.log(JSON.stringify(outcome))});
  }

  ping() { return this.watchdog.ping(); }
  fail() { return this.watchdog.fail(); }
  status() { return this.watchdog.status(); }
  test() { return this.watchdog.test(); }
  async check() { await this.watchdog.check(); }
}

// Authenticated requests and crons reach the same instance without forwarding URLs.
const instance = env => env.WATCHDOG.getByName('cvr-watchdog');

export default {
  async fetch(request, env) {
    const match = /^\/([^/]+)\/(ping|fail|status|test)$/.exec(new URL(request.url).pathname);
    if (!match || request.method !== (match[2] === 'test' ? 'POST' : 'GET') ||
        !await tokenMatches(env.PING_TOKEN, match[1])) return new Response(null, {status: 404});
    return instance(env)[match[2]]();
  },
  async scheduled(_controller, env) { await instance(env).check(); },
};
