# cvr-watchdog

## What this is

A small "watcher of the watcher". It checks that the Eye Gel monitor is still running, and posts to Slack if it isn't.

## Why it exists

If the monitor itself breaks, it can't send an alert about breaking. Silence would look like "everything is fine". The watchdog runs on a different service (Cloudflare) from the monitor (Vercel), so a broken deploy or a stopped schedule on Vercel can't silence it too.

## What it produces

A short 🛠️ "Monitor issue" note in `#performance-alerts` that tags the technical owner. It doesn't ping the whole channel. When the problem clears, it replies "recovered" in the same thread. It posts in two cases:

- **The monitor stopped checking:** no check-in for more than 15 minutes.
- **The monitor can't post to Slack:** it keeps failing to deliver an alert.

An email fallback is built in but switched off until an email sender is set up.

## How it works

1. Each time the monitor finishes a check (normally every five minutes), it calls the watchdog's "ping" address.
2. If the monitor keeps failing to post an alert, it calls the watchdog's "fail" address.
3. Every five minutes, the watchdog checks when it last heard from the monitor.
4. If the last ping is too old, or a recent failure signal arrived, it posts to Slack.
5. It stays quiet until it receives its first ping, so setting it up can't cause a false alarm.

---

## For developers

### Signals and rules

The monitor's watchdog port (`monitor/watchdog.py`) sends:

- a GET to `WATCHDOG_URL` after every committed evaluation in live posting mode;
- a GET to `WATCHDOG_FAIL_URL` on each outbox pass while an alert has failed at least 3 times over at least 15 minutes and is still being retried.

A cron in the Worker checks every five minutes:

| Reason | Fires when |
|---|---|
| `evaluation_stopped` | The last ping is more than 900 seconds old |
| `persistent_delivery_failure` | A failure signal arrived in the last 1,200 seconds |

- The first alert posts the monitor's own watchdog copy with the `cvr_alert` bot. `tests/golden/watchdog.json` pins that copy for both the monitor and the Worker. The incident is P1 internally.
- When every reason clears, the recovery posts in the same thread. There are no updates while a reason persists.
- A failed Slack post is retried on the next cron.
- If the initial Slack post fails and email is configured, it emails `EMAIL_TO` once, and once more on recovery. Email is best-effort: it never keeps an incident open. Only an unposted Slack recovery does.
- State lives in one SQLite-backed Durable Object (`WatchdogState`). Pings, crons and test posts run one at a time. The entry point checks the token, then calls the Durable Object by method (`ping`, `fail`, `status`, `test`, `check`), so the Durable Object never sees the URL.

### Endpoints

Every path starts with the ping token. A wrong token, unknown path or wrong method returns 404 with no body.

| Request | Effect |
|---|---|
| `GET /<token>/ping` | Records a successful evaluation and arms the watchdog |
| `GET /<token>/fail` | Records a delivery-failure signal |
| `GET /<token>/status` | JSON: armed, seconds since the last ping and failure, current reasons, open incident, whether posting and email are on. No secrets |
| `POST /<token>/test` | Posts one message labelled as a test (and emails it if configured) without touching incident state. Needs posting enabled and explicit authorization each time |

### Configuration

| Name | Where | Value |
|---|---|---|
| `account_id`, cron, Durable Object, `EMAIL_TO`, `EMAIL_FROM` | `wrangler.toml` | In the repository. `EMAIL_FROM` is empty and there is no `send_email` binding until a sender subdomain is set up |
| `PING_TOKEN` | Worker secret | Letters and digits only. BWS holds the same value as `WATCHDOG_PING_TOKEN` |
| `SLACK_BOT_TOKEN` | Worker secret | The same `cvr_alert` bot token the monitor uses |
| `POSTING_ENABLED` | Worker secret | `true` in Production. Absent means no Slack or email sends. Kept out of `wrangler.toml` so a deploy never resets it |
| `WATCHDOG_URL`, `WATCHDOG_FAIL_URL` | Vercel Production env | `https://cvr-watchdog.beautyco.workers.dev/<token>/ping` and `…/fail`. Production only |

- Deploys use a scoped `CLOUDFLARE_API_TOKEN` from BWS. Never print it.
- Workers invocation logs and traces are off, because they would record the token in the path. The entry point never logs; Durable Object methods log only outcome codes. Treat `wrangler tail` output as secret anyway.

### Setup from scratch

1. In `watchdog/`: `pnpm install --frozen-lockfile`, then `pnpm exec wrangler deploy`.
2. Set `PING_TOKEN`, `SLACK_BOT_TOKEN` and `POSTING_ENABLED` with `wrangler secret put`, piping each value so it is never printed.
3. Check `GET /<token>/status`: 200, `armed: false`, posting on. A request without the token returns 404.
4. With authorization, `POST /<token>/test` and confirm the test message in Slack.
5. Set `WATCHDOG_URL` and `WATCHDOG_FAIL_URL` in Vercel Production and redeploy.
6. Within ten minutes, `status` shows `armed: true` and a recent ping.

### Pausing

Delete the `POSTING_ENABLED` secret (`wrangler secret delete POSTING_ENABLED`). Do this **before** turning off the monitor's posting: shadow runs don't ping, so the watchdog would otherwise alert about 15 minutes later. When posting is back, restore `POSTING_ENABLED` only after `status` shows a fresh ping, or it alerts at once.

### Turning on email

1. In Cloudflare, onboard a sending subdomain such as `alerts.beautyco.example` under **Compute → Email Service → Email Sending**. Use a subdomain, because the root domain's mail runs elsewhere.
2. Add a binding named exactly `send_email`, restricted to `EMAIL_TO`, where the comment in `wrangler.toml` says.
3. Update `configuration.test.js`, which currently checks the binding is absent.
4. Set `EMAIL_FROM` to an address on the subdomain and deploy.

This path hasn't been tried yet, so check the deploy and a real send. If the deploy is refused, add an email-sending permission to the API token.

### Changing it

- Tests: `pnpm install --frozen-lockfile && node --test` in `watchdog/`. The repository's push checks include them.
- Check the bundle without deploying: `pnpm exec wrangler deploy --dry-run --outdir <tmp>`.
- When the monitor's watchdog copy changes, run `tests/regenerate_golden.py --only watchdog` and update `formatting.js` until the tests pass. Redeploy the Worker so it posts the new copy (needs authorization).
- Local run: `pnpm exec wrangler dev`, with a dummy `PING_TOKEN` in an untracked `.dev.vars`. Leave `POSTING_ENABLED` unset. Delete `.dev.vars` and `.wrangler/` afterwards.
- Rotating the ping token: change `WATCHDOG_PING_TOKEN` in BWS, put it to the Worker, update both Vercel URLs and redeploy Vercel, all in one sitting (pings fail in between and it alerts after 15 minutes).

### Troubleshooting

- **The monitor logs `Watchdog signal failed: HTTPError`, but `wrangler tail` shows no request.** Cloudflare refused it at the edge. Python's default User-Agent gets 403 `error code: 1010`, so `PingHTTP` sends `cvr-alert-monitor/1 (watchdog)`.
- **The Worker answers 404.** The token, path or method doesn't match. Compare the Vercel URLs with `WATCHDOG_PING_TOKEN`.
- **`armed` stays false after changing a Vercel variable.** Vercel applies variable changes only on the next deploy, so redeploy Production.

### Limits

- Nothing watches the Worker itself. Cloudflare cron triggers are reliable but not guaranteed.
- Until email has a sender, a broken `cvr_alert` bot silences the watchdog's Slack alert too.
- A Slack post that times out after Slack accepted it can post twice. The Worker doesn't check channel history the way the monitor does.
- Anything that stops the monitor committing (for example the database being unreachable, or a broken deploy) shows as "stopped checking". PostHog or Shopify read failures don't stop commits; the monitor's own read-issue alert covers those.
