# cvr-watchdog

The monitor's external watchdog. It is a Cloudflare Worker that runs outside Vercel, so a stopped Vercel cron or a broken deploy can't silence it ([October 16 decision](../docs/decisions.md#october-16-2026-an-external-watchdog-on-cloudflare-workers)).

**Status (October 16, 2026, 16:32 PT):** live. Deployed from `main` at about 15:19 PT, test message delivered to `#performance-alerts` at 15:24 PT, armed by Production pings at 16:16 PT ([evidence](../evidence/watchdog-rollout-2026-10-16.json)). Email is off until a sender subdomain is onboarded. No real alert or recovery has fired yet.

## What it does

The monitor already signals its watchdog port (`monitor/watchdog.py`):

- After every committed evaluation in live posting mode, it sends a GET to `WATCHDOG_URL`. When healthy, that happens every five minutes.
- On every outbox pass while an alert has failed at least 3 times over at least 15 minutes and is still being retried, it sends a GET to `WATCHDOG_FAIL_URL`.

The Worker records those signals, and a cron checks every five minutes:

| Reason | Fires when |
|---|---|
| `evaluation_stopped` | The last ping is more than 900 seconds old. |
| `persistent_delivery_failure` | A failure signal arrived in the last 1,200 seconds. |

The first alert posts a short technical "Monitor issue" note (🛠️, two lines, no channel ping) to `#performance-alerts` (`C0EXAMPLE01`) with the `cvr_alert` bot and tags Emi; the incident is still P1 internally. The Worker deployed on Oct 16 still posts the earlier P1 layout until it is redeployed from `main` with the October 20 copy (pending; needs authorization). When every reason has cleared, the recovery posts as a reply in that thread. A failed Slack post is retried on the next cron. While a reason persists there are no thread updates. The copy is the monitor's own watchdog copy; `tests/golden/watchdog.json` pins it for both.

The watchdog stays quiet until it has received its first ping ("armed"), so deploying it before the monitor's URLs are set can't raise a false alarm.

If the watchdog's initial Slack post for an incident fails and email is configured, it emails `EMAIL_TO` once for that incident, then tries the recovery email once when the incident closes. That covers the case where the bot itself is broken, which is also the likeliest cause of a persistent delivery failure. Email is best-effort: a failed or unconfigured email never keeps an incident open. Only an unposted Slack recovery does, because an incident stuck open would hide every later outage.

State lives in one SQLite-backed Durable Object (`WatchdogState`). Pings, crons and test posts run one at a time through it. The Worker's entry point checks the token and then calls the Durable Object by method (`ping`, `fail`, `status`, `test`, `check`), so the Durable Object never sees the URL.

## Endpoints

Every path starts with the ping token. A wrong token, an unknown path or the wrong method returns 404 with no body, before the request reaches the Durable Object.

| Request | Effect |
|---|---|
| `GET /<token>/ping` | Records a successful evaluation and arms the watchdog. |
| `GET /<token>/fail` | Records a delivery-failure signal. |
| `GET /<token>/status` | JSON: armed, seconds since the last ping and failure signal, current reasons, the open incident, whether posting and email are on. No secrets. |
| `POST /<token>/test` | Posts one message labelled as a test to Slack, and emails it when email is configured, without touching incident state. Returns each channel's outcome. Needs posting enabled and explicit authorization each time. |

## Configuration

| Name | Where | Value |
|---|---|---|
| `account_id`, cron, Durable Object, `EMAIL_TO`, `EMAIL_FROM` | `wrangler.toml` | In the repository. `EMAIL_FROM` is empty and there is no `send_email` binding until a sending subdomain is onboarded. |
| `PING_TOKEN` | Worker secret | Letters and digits only. BWS holds the same value as `WATCHDOG_PING_TOKEN`. |
| `SLACK_BOT_TOKEN` | Worker secret | The `cvr_alert` bot token, the same one the monitor uses (BWS `SLACK_BOT_TOKEN`). |
| `POSTING_ENABLED` | Worker secret | `true` in Production. Absent means no Slack or email sends of any kind. It stays out of `wrangler.toml` so a deploy never resets it. |
| `WATCHDOG_URL`, `WATCHDOG_FAIL_URL` | Vercel Production env | `https://cvr-watchdog.beautyco.workers.dev/<token>/ping` and `…/fail`. Production only. |

Deploys use `CLOUDFLARE_API_TOKEN` from BWS (`cvr-watchdog-deploy`: Workers Scripts edit, Workers Tail read, Workers Observability edit and Account Settings read on the Beauty Co. account; it expires January 15, 2027). Agents run Wrangler through `bws-secret-run` with a wrapper script, as in the `bws-env` skill, and never print the token.

Workers invocation logs and traces are off, because they would record the token-bearing path. The entry point never logs. Only the Durable Object's methods log, one line of outcome codes each, and they never receive the URL, so their log lines can't carry the token. `wrangler tail` showed the token's path segment as `REDACTED` when tested on October 16, but treat its output as secret anyway.

## Rollout

Completed October 16. Repeat these steps for a fresh setup.

1. Deploy from `main`: `pnpm install --frozen-lockfile`, then `pnpm exec wrangler deploy` in `watchdog/`.
2. Set the secrets with `wrangler secret put PING_TOKEN`, `SLACK_BOT_TOKEN` and `POSTING_ENABLED`, piping each value from the BWS environment so it is never printed.
3. Check `GET /<token>/status`: 200, `armed: false`, posting on. A request without the token returns 404.
4. With the user's authorization, `POST /<token>/test` and confirm the test message in `#performance-alerts`.
5. The user sets `WATCHDOG_URL` and `WATCHDOG_FAIL_URL` in Vercel Production and redeploys.
6. Within ten minutes, `status` shows `armed: true` and a ping under five minutes old. Run the usual post-deploy Neon check on the monitor.
7. Record the verified state in the plan and READMEs.

To pause the watchdog, delete its `POSTING_ENABLED` secret (`wrangler secret delete POSTING_ENABLED`). Do that before deliberately turning off the monitor's posting: shadow runs don't ping, so the watchdog would otherwise post a P1 about 15 minutes later. When posting is back, put `POSTING_ENABLED` again only after `status` shows a fresh ping. The watchdog stays armed, so restoring it while pings are still stale posts a P1 at once.

To turn email on: in Cloudflare, onboard a subdomain such as `alerts.beautyco.example` under **Compute → Email Service → Email Sending**. Use a subdomain: the root domain's mail runs on Google Workspace. Once it's verified, add a binding named exactly `send_email` (the Worker reads `env.send_email`), restricted to `EMAIL_TO`, where the comment in `wrangler.toml` marks, and update `configuration.test.js`, which checks the binding is absent. Then set `EMAIL_FROM` to an address on the subdomain and deploy. Neither the first deploy nor a real email send has been tried with the binding, so check both then. If the deploy is refused for permissions, add an email-sending permission to the API token.

## Changing it

- Run the tests with `pnpm install --frozen-lockfile && node --test` in `watchdog/`. `pnpm exec wrangler deploy --dry-run --outdir <tmp>` checks the bundle without deploying. The repository's gates include the tests.
- When the monitor's watchdog copy changes, regenerate `tests/golden/watchdog.json` with `tests/regenerate_golden.py --only watchdog` and update `formatting.js` until the tests pass.
- For a local run: `pnpm exec wrangler dev`, with a dummy `PING_TOKEN` in an untracked `.dev.vars`. Leave `POSTING_ENABLED` unset there. Delete `.dev.vars` and `.wrangler/` afterwards.
- To rotate the ping token: change `WATCHDOG_PING_TOKEN` in BWS, put it to the Worker, update both Vercel URLs and redeploy Vercel. Pings fail in between and the watchdog will alert after 15 minutes, so do it in one sitting.

## Troubleshooting

- **The monitor logs `Watchdog signal failed: HTTPError`, but `wrangler tail` shows no request.** Cloudflare refused the request at its edge. Python's default `urllib` User-Agent gets 403 `error code: 1010`, so `PingHTTP` sends its own (`cvr-alert-monitor/1 (watchdog)`).
- **The Worker answers 404.** The token, path or method doesn't match: compare the Vercel URLs with `WATCHDOG_PING_TOKEN`. `wrangler tail` masks the token segment either way, so it can't tell a right token from a wrong one.
- **`armed` stays false after a Vercel variable change.** Vercel applies variable changes only on the next deploy, so redeploy Production.

## Limits

- Nothing watches the Worker itself. Cloudflare cron triggers are reliable but not guaranteed.
- Until email has a sender, a broken `cvr_alert` bot silences the watchdog's Slack alert as well.
- A Slack post that times out after Slack accepted it can post twice. The Worker doesn't reconcile through `conversations.history` the way the monitor's outbox does.
- Anything that stops the monitor committing, such as Neon being unreachable or a broken deploy, is reported as "stopped checking". PostHog or Shopify read failures don't stop commits; the monitor's own read-issue alert covers those.
