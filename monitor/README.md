# Eye Gel monitor service

## What this is

The main program behind the Eye Gel conversion alerts. It runs every five minutes, checks how the Eye Gel sales pages are doing, and posts to Slack when something looks wrong.

**Key terms**

- **CVR (conversion rate):** the share of visitors who buy. Here it means: of the people who first reached an Eye Gel sales page in a three-hour window, how many bought Eye Gel.
- **Qualifying order:** a real website order (not a test or subscription renewal) that includes one of the three Eye Gel packs.
- **Order match rate:** the share of qualifying Shopify orders that also show up as a purchase in web analytics. If it drops, sales tracking is probably broken, even if sales are fine.
- **Incident:** one ongoing problem. The first alert opens it; updates and the "resolved" message go in the same Slack thread.

## Why it exists

The team needs to know the same day, ideally within the hour, when Eye Gel sales behave unusually. A daily report is too slow: a broken checkout or a bad ad can cost a full day of sales before anyone notices. The monitor also protects the team from false alarms. When the tracking data itself is broken, it says so instead of reporting a fake sales drop.

## What it produces

Messages in the `#performance-alerts` Slack channel, in three styles:

- **Loud** ("🚨 ACTION NEEDED", pings the channel): conversion rate much lower than usual, a possible checkout outage, or a serious sales-tracking failure. Each says what is wrong, one key fact, and who should act.
- **FYI** (two lines, no ping): conversion rate unusually high, traffic surges or collapses, and smaller tracking issues.
- **Technical** (🛠️, two lines): the monitor itself can't read its data. Only the technical owner is tagged.

Follow-ups and the "resolved" message go in the same thread. Each alert includes a Dashboard link. A separate AI [investigator](../investigator/README.md) adds a detailed reply a few minutes later.

## How it works

1. **Every five minutes**, it reads recent orders from Shopify and recent page visits and purchases from PostHog (web analytics).
2. **It checks the data first.** Are orders also showing up in analytics? Is the data fresh? If not, it raises a tracking alert and pauses conversion alerts, so broken data can't cause a false sales alarm.
3. **It checks for a checkout outage:** many people adding Eye Gel to their cart but zero orders in the last hour.
4. **Once an hour** (at 5 past), it compares the last three hours' conversion rate and traffic with the same hour on recent days. It alerts only when the gap is too big to be chance.
5. **It saves its state** in a database, so it remembers open incidents and what it has already posted.
6. **It posts to Slack**, retrying if Slack is down, and never posts the same message twice on purpose.
7. **It tells an outside watchdog it is alive.** If those check-ins stop, the [watchdog](../watchdog/README.md) raises its own alert.

## Alert rules in plain language

| Alert | Fires when |
|---|---|
| Conversion rate low or high | At least 30% off normal for that hour, with at least 300 people, and well beyond normal random variation |
| Traffic surge or collapse | At least 2.5× or at most 0.4× the usual visitors for that hour. Traffic notes join an open conversion alert; a collapse posts on its own only after two low daytime hours in a row |
| Possible checkout issue | 20 or more people added Eye Gel to the cart in 60 minutes, with zero orders |
| Low order match rate | Too few Shopify orders show up as purchases in analytics over three hours (allowing for small numbers) |
| Sales tracking down | Order or analytics data is missing or more than 10 minutes late |
| Page views low | Page views are far below normal (only checked when normally 200+ per 30 minutes). This could be the site, the ads or tracking |
| Monitor read issue | The monitor keeps failing to read PostHog or Shopify |

Tracking alerts clear after three healthy checks in a row. Conversion alerts clear after a normal check at least six hours later. There is no check at 00:05; the first hourly check of the day is at 01:05 Pacific.

---

## For developers

### Run it locally

From the repository root. These need no credentials and never touch the network or Neon:

```sh
python3 -m monitor dry-run --all
python3 -m monitor dry-run --scenario delivery-failure
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

The dry-run harness blocks sockets and urllib, even when credential variables exist. It uses aggregate replay inputs or synthetic counts, temporary SQLite files, the real coordinator, outbox and formatter, and fake Slack and watchdog ports. It prints each message as plain text plus per-scenario results; any failed assertion exits nonzero. There are 12 scenarios.

### Structure

- `core/`: pure detectors, incidents, civil time grids and versioned state. The replay imports this same code.
- `runner.py`: `run(now, services=None)`, the single coordinator. Injectable `Services` supply the source, store, notifier and watchdog.
- `shopify.py`, `sources.py`, `queries.py`, `queries/*.sql`: read-only live adapters and SQL templates. `ports.py` defines the source and delivery boundaries.
- `store.py`, `schema.sql`: Postgres (psycopg v3, loaded lazily) and SQLite with shared DDL. Leases, versioned checkpoints, aggregate cache, calibration freezes, run log, separate live and dry notification tables, delivery attempts.
- `outbox.py`, `slack.py`, `formatting.py`, `blocks.py`, `watchdog.py`: delivery, reconciliation, acknowledgement, message rendering, watchdog signals.
- `fixtures.py`, `dryrun.py`, `offline.py`: offline fixtures and fault injection.
- `backfill.py`, `warmup.py`: history cache filling.
- `../api/cron/tick.py`: the Vercel handler. Authorized GET only; no external calls at import time.

### Scheduling, storage and time budget

- The Vercel cron runs every five minutes; the investigator cron runs two minutes later. The invocation time is floored to the five-minute boundary.
- Hourly work runs at Pacific H:05 for H = 1…23. Measurement gates CVR when they coincide.
- Each five-minute window is evaluated once. Missed ticks are recorded as `missing_data` and reset the healthy streak. Repeat invocations only drain pending delivery.
- Up to six missed hourly checks are evaluated late, in order, at their original cutoff, and flagged `reconstructed`. Older ones are recorded missing. Missing history never counts as zero.
- **Lease and commit:** a database-clock lease lasts 240 seconds. State, checkpoint, check log, calibration freezes and notification intents commit together in one short transaction after ownership and version checks. No network call runs inside a transaction. SQLite is for local runs only.
- **Budget** (from handler entry, including cold start): source reads must finish by 150 s, commit by 210 s, delivery by 225 s. Vercel's limit is 240 s.
- **Late notifications:** a notification is `late` when its check is over two hours old, or an initial post is still undelivered after two hours. Late messages go into the incident's existing thread with a delayed label; they never open an outdated top-level post. Unposted late items expire after 24 hours.

### History cache

The monitor compares each check with matching windows on previous days. It caches **only aggregate snapshots** of those days in Postgres (`aggregate_cache`), keyed by tick, kind and a revision hash of the live SQL, warehouse definition and Meta prefixes. Changing any of these gives a new revision, so old snapshots are never mixed in. Incomplete snapshots are never cached. Until history loads, CVR and traffic report `insufficient_history`.

Prior Pacific days don't call the Shopify API. Their HogQL reads `eg_orders_warehouse`, a PostHog materialized view over `shopify.orders` ([queries/eg_orders_view.sql](queries/eg_orders_view.sql)), refreshed every 6 hours. Raw `shopify.orders` scans exceed PostHog's 10 s limit. If the view fails, history reads fail closed and nothing is cached.

#### Background warm-up

After a normal run commits and finishes delivery, warm-up fills missing H:05 history for the checks due in the next 24 hours.

- It skips any run with hourly work due, duplicates, locked or failed commits, and any run with read failures (to spare PostHog during trouble).
- Slots must be on an earlier Pacific date **and** at least 24 hours old, so the warehouse has caught up before the immutable insert.
- Order: per upcoming check, soonest first; health slots, then the latest seven hourly days, then the rest up to 14.
- One payload-free inventory query (`Store.cache_existing()`, capped at 512 ticks) finds missing keys. A full cache costs only that query.
- At most **two slots** per run, none starting after **65 seconds** from handler entry, within the 150 s source budget.
- Each run prints one aggregate-only JSON line with `tick` and `hourly_warmup` (`candidates`, `missing`, `attempted`, `cached`, `incomplete`, `skipped_reason`, `elapsed_s`, and `error_class` on errors). Skip reasons: `current_read_issues`, `hourly_due`, `elapsed_cap`, `source_deadline`, `slot_cap`, `cache_complete`, `attempts_incomplete`, `error`, `duplicate`, `locked`, `not_committed`, `delivery_incomplete`.
- Capacity: about 437 rows are eligible for background filling. After a full invalidation, a refill takes roughly 40 hours. Use the operator backfill below to go faster.

Failures in warm-up never change the committed evaluation or notifications.

#### Operator history backfill

The fast way to refill history after a SQL, view or prefix change. It writes **only `aggregate_cache` rows**. Set `BACKFILL_DATABASE_URL` (the Production connection string; never printed) and `POSTHOG_API_KEY`, confirm the local revision matches Production, then check the plan before running:

```sh
uv run --with 'psycopg[binary]>=3.2,<4' python3 -m monitor backfill-history --expect-revision <revision-prefix> --dry-run
uv run --with 'psycopg[binary]>=3.2,<4' python3 -m monitor backfill-history --expect-revision <revision-prefix>
```

The current six-page revision prefix is `a7fee7f9ffed8687`.

| Option | Meaning (default) |
|---|---|
| `--expect-revision` | Required; 12–64 lowercase hex characters |
| `--dry-run` | Print counts and the first five planned slots; no PostHog reads or writes |
| `--limit N` | Cap the number of slots attempted |
| `--horizon-days` | Pacific days ahead to cover (7) |
| `--start-date` | Earliest slot date (`2026-09-16`) |
| `--pause` | Seconds between slots (5) |
| `--retries` | Extra attempts after an incomplete read (1) |
| `--max-queries-per-hour` | Rolling PostHog query budget (300, minimum 4) |
| `--backoff` | Seconds to wait after HTTP 429/503 (120, or longer if Retry-After asks) |
| `--max-consecutive-failures` | Abort after this many failed slots (3) |

It avoids the cron's busy windows (the first 75 s after each five-minute boundary and :04:00–:08:30 each hour) and waits while the monitor's lease is held. It never takes the lease or touches checkpoints, calibration, incidents or notifications. Any remaining failure exits nonzero; rerun to fill gaps.

### Page-set changes

The funnel is defined by six pages (see the [metric contract](../docs/metric-contract.md)). `/eg41-redesign` was added on October 1 and `/eg41-bof-rd5` on October 16.

When the page set changes:

- The SQL changes, so the cache revision changes and history is recomputed automatically. No manual cache deletion or migration is needed.
- `PAGE_SET_REVISION` in `queries.py` labels new check results (`metric_revision`); it is now `six-pages-2026-10-16`. Older rows are `five-pages-2026-10-01`, or untagged (four pages).
- Calibration, traffic pairing and incident state are kept, because both additions moved pooled CVR only slightly. Hourly cohorts can shift more than daily totals, so check hourly results after deploying.
- Expect `insufficient_history` until history refills. Run the operator backfill with the new revision prefix (needs the owner's authorization).
- Replay data and investigator fixtures keep the page set of their own dates.

### Go-live calibration

Turning on posting switches the namespace from `shadow:strict` to `live:strict`. The live namespace starts fresh: shadow calibration, scores, incidents and dry notifications are not carried over. Cached history is shared, so baselines are available at once, but past z-scores are not rebuilt.

CVR can't alert until the first Pacific midnight with at least 20 eligible past scores from the previous 14 days (a bootstrap, or the Monday weekly freeze), then the next check at 01:05. Traffic, checkout and measurement alerts don't wait for this. Production bootstrapped on September 30.

### Data reads

**Shopify** (Admin GraphQL `2026-07`, scopes `read_orders` and `read_products`):

- Hourly reads cover three hours before the Pacific day starts through the cutoff; five-minute reads cover the trailing three hours.
- Any search warning, GraphQL error, failed page or broken cursor makes the read incomplete. `THROTTLED` waits for the cost bucket (up to three retries).
- Pages: 25 orders with 10 line items each, then 100 line items per extra page. Line items without a product are ignored.
- Canceled and refunded orders still count. Unknown placements are counted and excluded.

**PostHog** (project `194853`, fresh queries only, aggregates only):

- Today's qualifying orders are inlined into the HogQL as one validated typed tuple array (with a leading sentinel so it stays typed when empty). Order IDs exist only in memory and in the request; they are never stored or logged.
- Timestamp bounds are rendered as UTC second-precision literals to avoid PostHog error 407.
- The ingestion probe is bounded at Pacific day start minus two days to stay under the 10 s limit, so deliveries delayed more than 48–72 hours no longer count as lag evidence.
- A failed top-pages/campaigns query only drops message context; it doesn't hold CVR.

**Retries** (current tick only): up to three attempts per PostHog query or whole Shopify read, for timeouts, connection errors, HTTP 429/5xx, and PostHog errors 159 and 202. Waits are 10–20 s, then 15–20 s. Retry-After is honored up to 60 s (PostHog) or 30 s (Shopify); longer requests skip the retry. Every retry must fit the 150 s source budget. History and catch-up reads get one attempt.

**Read diagnostics:** each measurement row in `run_log` stores `read_failures` (all failed attempts, including recovered ones) and `failed_reads` (final failures, such as `posthog:hourly` or `shopify:orders`). Entries hold only fixed codes, classes, HTTP status, timings and retry decisions; never messages, URLs, bodies, credentials or order IDs.

### Read failures and the monitor read issue

- Any final failure of a required current read holds CVR immediately. It does **not** open a measurement incident on its own; the row is logged as measurement `held` with no severity.
- An isolated, single failure clears on the next fully successful evaluation. Two failed evaluations in a row, or any real measurement breach during the episode, require three healthy checks to clear.
- Notification belongs to the separate `monitor_read` detector. It alerts when:
  - `read_nontransient`: two failed evaluations in a row, with any non-transient failure;
  - `posthog_read_transient`: six failed evaluations in a row (30 minutes) of transient PostHog failures;
  - `cvr_checks_paused`: two hourly CVR checks in a row were held or skipped because of read failures, with no measurement incident open.
- It has no P label, never escalates, tags only the technical owner, and clears after three complete evaluations.

### Measurement rules

The order match rate rule uses the one-sided 90% upper Wilson bound on matched ÷ qualifying orders over three hours (`Adopted(capture_rule='wilson_upper', capture_confidence=.90, capture_floor=.75)`). It fires when that bound is below 75%. In practice: 9 of 13 matched stays quiet, 7 of 13 fires P2, 26 of 54 and 55 of 80 fire P1. Zero orders can't fire it. The older `ratio` and `wilson_lower` rules remain for offline comparison.

| Measurement condition | Severity |
|---|---|
| Match-rate bound below 75%, at least 1 order | P1 with 20+ orders; P2 with 1–19 |
| Match rate unavailable; source stale (over 10 minutes) or lagging | P1 |
| Linkage below 70% with 10+ matched buyers; severe page-view loss | P2 |
| Read failures alone | No measurement incident; `monitor_read` notice instead |
| Recovery | Three healthy five-minute checks in a row |

Severity labels are internal; Slack no longer shows them.

### Delivery and acknowledgement

| `MONITOR_MODE` | `MONITOR_POSTING_ENABLED` | Behavior |
|---|---|---|
| `live` | `true` | Live reads, Postgres, Slack posting (namespace `live:strict`) |
| `live` | anything else | **Shadow run:** live reads and Postgres; notifications go only to the dry table (namespace `shadow:strict`) |
| anything else | any | Handler returns 503 `{"state":"disabled"}` |

- **Routing:** `monitor.routing.CHANNEL` is `#performance-alerts` for every environment, with no override. **Local and Preview must keep posting disabled**, or they post to production.
- **No duplicates:** each intent has a unique incident/action/sequence key carried in Slack message metadata. A send is marked possibly ambiguous before it goes out; after a crash, the outbox searches channel history (top-level) or the thread (replies) before resending. A failed lookup never counts as proof a resend is safe.
- **Retries:** durable, at least five minutes apart, respecting longer Retry-After. A bad row never blocks later rows.
- **Watchdog signals:** a committed live evaluation pings `WATCHDOG_URL`. Three or more failed attempts on a row still being retried, spanning 15+ minutes, ping `WATCHDOG_FAIL_URL`. Signal errors are logged by exception class only (the URL holds a token) and never block delivery. Pings send the User-Agent `cvr-alert-monitor/1 (watchdog)`, because Cloudflare blocks Python's default. Shadow runs never ping.
- **Acknowledgement:** an 👀 or ✅ reaction on the first post acknowledges it. Further routine updates of that kind are suppressed; escalations and recoveries always post. Posted messages are never edited.

### Message format

- **Mentions:** `blocks.no_mentions` escapes every `<!…>` and user mention except the renderer's own technical-owner tag. The loud renderer adds `<!here>` afterwards (`blocks.loud_section`), so campaign names or model text can never ping the channel.
- **Who gets tagged:** initial tracking alerts, monitor read issues, watchdog alerts, suspected order outages, and investigator replies with a technical follow-up tag the technical owner. Other alerts and replies mention nobody.
- **Loud thread replies:** `formatting.is_loud` also makes an escalation into P1, and a conversion LOW joining an open traffic incident, loud. These are sent with `broadcast=True` (`reply_broadcast`). A delayed first post never pings.
- **Titles:** "Sales tracking down", "Page views low", "Low order match rate", "Sales reporting check", and "Possible checkout issue". Thread replies use a neutral subject, such as "✅ Order match rate resolved".
- **Caveats kept:** measurement alerts say conversion alerts are paused and that the alert is not evidence sales changed; page-view loss asks for a site, ads and tracking check.
- **Limits:** sections split at 2,900 characters, headers at 150, fewer than 50 blocks, no interactive elements. If rendering fails or Slack rejects the layout, the plain text is sent instead.
- **Golden tests** pin representative messages (see [tests/golden](../tests/golden/README.md)).
- **Bundle test:** an offline test applies `.vercelignore` to the working tree and checks that runtime files are present, `replay/`, `tests/` and `evidence/` are absent, and imports work with the network blocked.

### Investigator operations

`api/cron/investigate.py` runs separately. It reads delivered initial notifications and keeps its own state; it never takes the monitor lease, changes checkpoints or notifications, or signals the watchdog. Only it applies `investigator/schema.sql`. See [investigator operations](../investigator/README.md#production-operations).

### Credentials

The service has its own least-privilege credentials, separate from any tools people use for analysis. Production uses Vercel environment variables; local runs use Bitwarden Secrets Manager (BWS).

| Service | Credential |
|---|---|
| PostHog | Personal API key limited to query/read on project `194853` (also covers the warehouse history) |
| Shopify | Dev Dashboard app with `read_orders` and `read_products`. Uses the client-credentials grant for 24-hour tokens, cached in memory and refreshed five minutes before expiry |
| Slack | Dedicated bot token (`xoxb-`) that is a member of `#performance-alerts` and the staging channel |
| Neon | Pooled `DATABASE_URL` (Preview and Production share the production database). Local runs use the `dev` branch |
| Vercel cron | `CRON_SECRET`, sent by Vercel with each cron call |
| Watchdog | `cvr-watchdog` Cloudflare Worker ([operations](../watchdog/README.md)) |

### Environment variables

Names only; never save values in the repository.

| Name | Purpose |
|---|---|
| `MONITOR_MODE` | `live` enables live reads; anything else disables the deployment |
| `MONITOR_POSTING_ENABLED` | Exactly `true` enables Slack posting. Production only |
| `INVESTIGATOR_POSTING_ENABLED` | Investigator switch; see [operations](../investigator/README.md#production-operations) |
| `VERCEL_ENV` | Set by Vercel; used by the investigator gates |
| `OPENAI_API_KEY` | Investigator only |
| `INVESTIGATOR_MARKETING_CHANNELS` | Optional extra Slack channels for investigator context |
| `CRON_SECRET` | Cron authorization; unset rejects all requests |
| `DATABASE_URL` | Neon Postgres connection |
| `POSTHOG_API_KEY` | Read-only PostHog key |
| `SHOPIFY_CLIENT_ID` | Shopify app client ID (not secret) |
| `SHOPIFY_CLIENT_SECRET` | Shopify app client secret |
| `SLACK_BOT_TOKEN` | Slack bot token |
| `WATCHDOG_URL` | `https://cvr-watchdog.beautyco.workers.dev/<WATCHDOG_PING_TOKEN>/ping`. Production only |
| `WATCHDOG_FAIL_URL` | The same URL ending in `/fail`. Production only |
| `MONITOR_SQLITE_PATH` | Optional local SQLite path |

#### Local live runs

Secrets come from BWS: `DATABASE_URL` (the `dev` branch, never Production), `CRON_SECRET`, `SHOPIFY_CLIENT_SECRET`, `SLACK_BOT_TOKEN`, `POSTHOG_API_KEY`. Put non-secret settings in `.env.development.local` at the repository root: `MONITOR_MODE=live`, `SHOPIFY_CLIENT_ID`, and optionally `MONITOR_SQLITE_PATH`. Leave `MONITOR_POSTING_ENABLED` unset.

```sh
# First terminal
set -a; . ~/.config/bws/project.env; . ./.env.development.local; set +a
bws run -- vercel dev
# Second terminal
set -a; . ~/.config/bws/project.env; set +a
bws run -- sh -c 'curl -H "Authorization: Bearer $CRON_SECRET" http://localhost:3000/api/cron/tick'
```

- To reset local data, use Neon's **Reset from parent** on the `dev` branch.
- Don't put settings in `.env.local`: `vercel env pull` overwrites it.
- `PROD_DATABASE_URL` connects to Production with a write-capable role. Use it only inside READ ONLY transactions unless writes are explicitly authorized.

### Slack bot verification

The `cvr_alert` bot is a member of `#performance-alerts` and the staging channel. Required scopes: `chat:write`, `channels:history`, `reactions:read`, and `metadata.message:read` (for reconciliation). There is no `channels:read`, so the service doesn't call `conversations.info`. No `chat:write.public` or DM scope is used. Read methods (`conversations.history`, `conversations.replies`, `reactions.get`) are sent form-encoded; Slack accepts JSON only on write methods. An authorized posting test passed for top-level posts, threaded replies, metadata lookups and reactions.

### Go-live steps

The service is live in Production, posting to `#performance-alerts`, with the investigator and the outside watchdog enabled. The old daily PostHog alert was retired.

For a fresh setup:

1. Create the Slack bot with the scopes above and add it to the channel.
2. Provision Vercel and Neon. Keep production secrets in Vercel and local secrets in BWS.
3. Deploy. `vercel.json` sets `"framework": null`, because otherwise Vercel detects a Python app preset that skips `api/` functions. `PostgresStore` runs `schema.sql` idempotently on connect, so the database role needs DDL rights. Use a pooled Neon URL; prepared statements are disabled for PgBouncer.
4. Run in shadow mode first (`MONITOR_MODE=live`, posting off) and check `run_log` rows.
5. Set up the [watchdog](../watchdog/README.md) and its Production URLs.
6. Set `MONITOR_POSTING_ENABLED=true` in Production only and redeploy.

**Rollback:** first delete the watchdog's `POSTING_ENABLED` secret (shadow runs don't ping, so it would otherwise alert after about 15 minutes). Then remove `MONITOR_POSTING_ENABLED` and redeploy Production. This returns to `shadow:strict`; existing live state is kept.

### Deployed shadow verification

Before go-live, the service ran in shadow mode on Production from September 25 to 28, 2026. That run confirmed: one measurement row for every five-minute tick, history caching through the warehouse view, the midnight bootstrap and first Monday calibration freeze, and PostHog retry recovery. It also showed that PostHog timeouts and concurrency errors cluster near the top of the hour, which led to the three-attempt retry and the read-failure rules above.

Useful read-only checks (`run_log.result` is JSON text):

```sql
SELECT namespace, tick, version FROM checkpoints;
SELECT detector, result::json->>'state' AS state, count(*)
FROM run_log WHERE namespace='live:strict' GROUP BY 1,2 ORDER BY 1,2;
SELECT to_timestamp(tick) AT TIME ZONE 'America/Los_Angeles' AS pt,
       result::json->>'state' AS state, result::json->'read_failures' AS read_failures
FROM run_log WHERE namespace='live:strict' AND detector='measurement'
ORDER BY tick DESC LIMIT 24;
```

### PostHog history view

PostHog project `194853` has a saved query named exactly `eg_orders_warehouse`, created from [queries/eg_orders_view.sql](queries/eg_orders_view.sql) with `sync_frequency=6hour`.

To recreate it:

1. Create the saved query from the file. It is self-contained, with no parameters.
2. Set and verify `sync_frequency=6hour` with `view-update` **before** `view-materialize` (`view-create` stores null for the frequency).
3. After it materializes, check that `SELECT count() FROM eg_orders_warehouse` finishes well under 10 s.
4. Run a shadow tick and confirm prior-day snapshots appear in `aggregate_cache`.

### What this does not yet satisfy

- **Watchdog:** nothing watches the watchdog itself. A broken Slack bot also blocks the watchdog's Slack alert until its email fallback has a sender.
- **Daylight saving:** how baselines match the repeated fall-back hour is not decided.
- **Match rate:** zero orders in three hours can't show a match-rate problem.
- **Database tests:** the store suite runs on SQLite and a local PostgreSQL 16. Neon's PostgreSQL 18.6 and its pooled connection aren't covered locally.
- **Weak tests:** the late-CVR test checks the `reconstructed` flag, not the cutoff; the dry/live namespace test starts with an empty live table.
- **Cache freshness:** cached snapshots never expire within a revision. If the warehouse sync stalls for more than about 12 hours, an incomplete day could be cached as complete. Nothing checks for that.
- **Late checks** can't prove what a live run would have seen; they are labeled reconstructed.
- **Slack:** reconciliation is not an exactly-once guarantee. Real reaction acknowledgement, rate limits and ambiguous-delivery recovery are untested in Production.
- **Page-view expectations:** some five-minute slots lack an expected value and are then not checked for page-view loss.
- **No site availability probe:** messages ask a person to check the site.
