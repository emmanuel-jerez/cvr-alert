// No Cloudflare imports: the Durable Object supplies storage and delivery ports.
import { render, renderTest } from './formatting.js';
const BLOCK_ERRORS = new Set(['invalid_blocks', 'invalid_blocks_format', 'msg_blocks_too_long']);
const emptyState = () => ({armed: false, last_ping: null, last_fail: null, sequence: 0, incident: null});
const encoder = new TextEncoder();

export async function tokenMatches(expected, presented) {
  // WebCrypto HMAC verification compares fixed-size MACs in constant time;
  // avoid JavaScript string equality and length-dependent comparison loops.
  const key = await crypto.subtle.importKey('raw', encoder.encode('cvr-watchdog token comparison'),
    {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
  const signature = await crypto.subtle.sign('HMAC', key, encoder.encode(expected || ''));
  const valid = await crypto.subtle.verify('HMAC', key, signature, encoder.encode(presented));
  return Boolean(expected) && valid;
}

function reasonsAt(state, now) {
  const reasons = [];
  if (state.armed && now - state.last_ping > 900) reasons.push('evaluation_stopped');
  if (state.last_fail !== null && now - state.last_fail <= 1200) reasons.push('persistent_delivery_failure');
  return reasons;
}

export class Watchdog {
  #tail = Promise.resolve();

  constructor({storage, env, fetch, email, clock, log}) {
    Object.assign(this, {storage, env, fetch, email, clock, log});
  }

  postingEnabled() { return this.env.POSTING_ENABLED === 'true'; }
  emailConfigured() { return Boolean(this.env.EMAIL_FROM?.trim() && this.email?.send); }

  ping() { return this.command('ping'); }
  fail() { return this.command('fail'); }
  status() { return this.command('status'); }
  test() { return this.command('test'); }

  command(action) {
    return this.serialize(() => this.observe('rpc', (state, now, outcome) => this.handleAction(action, state, now, outcome)));
  }

  check() {
    return this.serialize(() => this.observe('cron', (state, now, outcome) => this.evaluate(state, now, outcome)));
  }

  serialize(run) {
    // A single DO instance owns this queue. Keep network awaits inside it so
    // pings, overlapping crons and test posts cannot overwrite each other's state.
    const result = this.#tail.then(run);
    this.#tail = result.catch(() => {});
    return result;
  }

  async observe(kind, run) {
    const now = Math.floor(this.clock());
    const outcome = {kind, at: now, reasons: [], action: 'none', slack: 'not_needed',
      email: this.emailConfigured() ? 'not_needed' : 'not_configured'};
    try {
      const state = await this.storage.get('state') ?? emptyState();
      outcome.reasons = reasonsAt(state, now);
      const result = await run(state, now, outcome);
      outcome.reasons = reasonsAt(state, now);
      if (kind === 'rpc') outcome.status = result.status;
      return result;
    } catch (error) {
      outcome.action = 'internal_error';
      if (kind === 'rpc') {
        outcome.status = 500;
        return new Response(null, {status: 500});
      }
      throw error;
    } finally {
      // Only allowlisted codes and aggregate state; never exception text or URLs.
      this.log(outcome);
    }
  }

  async handleAction(action, state, now, outcome) {
    outcome.action = action;
    if (action === 'status') return Response.json(this.snapshot(state, now));
    if (action === 'test') {
      if (!this.postingEnabled()) {
        outcome.slack = outcome.email = 'disabled';
        return Response.json({slack: 'disabled', email: 'disabled'}, {status: 403});
      }
      const document = renderTest();
      const slack = await this.sendSlack(document, `test-${now}`);
      const email = await this.sendEmail(document);
      outcome.slack = slack.code;
      outcome.email = email.code;
      return Response.json({slack: slack.code, email: email.code});
    }
    if (action === 'ping' || action === 'fail') {
      state[action === 'ping' ? 'last_ping' : 'last_fail'] = now;
      if (action === 'ping') state.armed = true;
      await this.storage.put('state', state);
      return new Response('ok');
    }
    return new Response(null, {status: 404});
  }

  snapshot(state, now) {
    return {armed: state.armed,
      seconds_since_last_ping: state.last_ping === null ? null : now - state.last_ping,
      seconds_since_last_fail: state.last_fail === null ? null : now - state.last_fail,
      reasons: reasonsAt(state, now), incident: state.incident ? {
        id: state.incident.id, reasons: state.incident.intent.values.reasons,
        started: state.incident.started, slack_initial_posted: Boolean(state.incident.slack_ts),
        email_sent: state.incident.email_sent,
      } : null,
      posting_enabled: this.postingEnabled(), email_configured: this.emailConfigured()};
  }

  async sendSlack(document, id, parent) {
    const body = {channel: 'C0EXAMPLE01', ...document,
      metadata: {event_type: 'cvr_watchdog', event_payload: {incident_id: id}}};
    if (parent) body.thread_ts = parent;
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await this.fetch('https://slack.com/api/chat.postMessage', {
          method: 'POST', headers: {'Authorization': `Bearer ${this.env.SLACK_BOT_TOKEN}`, 'Content-Type': 'application/json'},
          body: JSON.stringify(body), signal: AbortSignal.timeout(5000),
        });
        if (!response.ok) return {code: 'http_error'};
        const result = await response.json();
        if (result?.ok !== true) {
          if (attempt === 0 && result?.ok === false && BLOCK_ERRORS.has(result.error)) {
            delete body.blocks;
            continue;
          }
          return {code: 'rejected'};
        }
        if (typeof result.ts !== 'string' || !result.ts) return {code: 'missing_ts'};
        return {code: attempt ? 'sent_text_only' : 'sent', ts: result.ts};
      } catch {
        return {code: 'network_error'};
      }
    }
  }

  async sendEmail(document) {
    if (!this.emailConfigured()) return {code: 'not_configured'};
    if (!this.postingEnabled()) return {code: 'disabled'};
    try {
      // Cloudflare's recommended structured send() builder; no MIME dependency.
      await this.email.send({from: this.env.EMAIL_FROM, to: this.env.EMAIL_TO,
        subject: document.text.split('\n')[0], text: document.text});
      return {code: 'sent'};
    } catch {
      return {code: 'failed'};
    }
  }

  async evaluate(state, now, outcome) {
    const reasons = reasonsAt(state, now);
    if (!state.armed) {
      outcome.action = 'unarmed';
      return;
    }
    if (!this.postingEnabled()) {
      outcome.slack = 'disabled';
      if (this.emailConfigured()) outcome.email = 'disabled';
      outcome.action = reasons.length ? (!state.incident ? 'would_initial' :
        !state.incident.slack_ts ? 'would_retry_initial' : 'none') :
        state.incident ? 'would_recover' : 'none';
      return;
    }
    if (!reasons.length) {
      const incident = state.incident;
      if (!incident) return;
      outcome.action = 'recovery';
      incident.recovery_at ??= now;
      await this.storage.put('state', state);
      const intent = {detector: 'watchdog', action: 'recovery', severity: 'P1',
        time: incident.recovery_at, incident_start: incident.started, values: {}};
      if (incident.slack_ts && !incident.recovery_slack_ts) {
        const sent = await this.sendSlack(render(intent), incident.id, incident.slack_ts);
        outcome.slack = sent.code;
        incident.recovery_slack_ts = sent.ts;
        await this.storage.put('state', state);
      }
      if (incident.slack_ts && !incident.recovery_slack_ts) return;
      state.incident = null;
      await this.storage.put('state', state);
      if (incident.email_sent) {
        // Email is best-effort. Persist closure before attempting it so a
        // delivery failure cannot suppress a later incident or trigger retries.
        const sent = await this.sendEmail(render(intent));
        outcome.email = sent.code;
      }
      return;
    }
    if (!state.incident) {
      outcome.action = 'initial';
      state.sequence++;
      state.incident = {id: `watchdog-${now}-${state.sequence}`, started: now,
        intent: {detector: 'watchdog', action: 'initial', severity: 'P1', time: now,
          values: {reasons, seconds_since_evaluation: reasons.includes('evaluation_stopped') ? now - state.last_ping : null}},
        slack_ts: null, email_sent: false};
      await this.storage.put('state', state);
    }
    if (state.incident.recovery_at !== undefined && !state.incident.recovery_slack_ts) {
      // A relapse cancels a recovery whose Slack reply has not posted yet.
      delete state.incident.recovery_at;
      await this.storage.put('state', state);
    }
    if (!state.incident.slack_ts) {
      if (outcome.action === 'none') outcome.action = 'retry_initial';
      const sent = await this.sendSlack(render(state.incident.intent), state.incident.id);
      outcome.slack = sent.code;
      state.incident.slack_ts = sent.ts;
      await this.storage.put('state', state);
      if (!sent.ts && !state.incident.email_sent) {
        const email = await this.sendEmail(render(state.incident.intent));
        outcome.email = email.code;
        state.incident.email_sent = email.code === 'sent';
        await this.storage.put('state', state);
      }
    }
  }
}
