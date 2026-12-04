# Incident investigator

## What this is

An AI assistant that follows up on each new Eye Gel alert. A few minutes after an alert posts in Slack, it looks into the cause and replies in the alert's thread.

**Key terms**

- **CVR (conversion rate):** the share of visitors who buy.
- **Incident:** one ongoing problem the monitor has alerted on.
- **Entry page:** the first page a visitor lands on. It may not be one of the six monitored Eye Gel pages.
- **Order match rate:** the share of Shopify orders that also show up as purchases in web analytics. A low rate usually means tracking is broken, not that sales dropped.

## Why it exists

An alert says *what* changed, not *why*. Finding out means checking several tools: web analytics, Shopify, campaign data and team chat. That takes time. The investigator does the first round of digging automatically, so the team starts from a summary instead of a blank page.

## What it produces

One reply per alert, in the alert's Slack thread in `#performance-alerts`:

- **🔎 What we found:** a one-line summary.
- **What it likely means:** likely explanations, each marked "Likely" or "Possibly". It never claims a confirmed cause.
- **Still checking:** open questions.
- **Next steps:** suggested actions, with an owner such as "Media buyer" or "Funnel owner". Technical follow-ups tag the technical owner.

It does not reply to "monitor read issue" notes, because those are about the monitor itself, not the funnel.

## How it works

1. A scheduled job runs every five minutes, two minutes after the monitor.
2. It picks up new alerts that were posted to Slack in the last two hours.
3. It gives an AI model the alert's details and a small set of **read-only** tools: visitor and buyer breakdowns, entry pages, traffic sources, order mix, order matching, past monitor checks, and recent Slack context.
4. The model can make up to 10 reads. It must back each finding with evidence from those reads.
5. The answer is checked for evidence, privacy and wording, then translated into plain language.
6. The reply is posted in the alert's thread. If posting fails, it retries without ever posting twice on purpose.

The tools can only read. They never change anything in PostHog, Shopify or Slack, and they never return personal data.

---

## For developers

### Production operations

`api/cron/investigate.py` runs every five minutes at minutes 2, 7, …, 57 (`2-59/5 * * * *`), with the same `CRON_SECRET` bearer authentication as the monitor. Importing the handler does no work. All four exact values are required before any database access, claim, model call or send:

| Name | Required value |
|---|---|
| `MONITOR_MODE` | `live` |
| `VERCEL_ENV` | `production` (set by Vercel) |
| `MONITOR_POSTING_ENABLED` | `true` |
| `INVESTIGATOR_POSTING_ENABLED` | `true` (separate kill switch; absent means off) |

It also uses `DATABASE_URL`, `OPENAI_API_KEY`, `POSTHOG_API_KEY`, `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET`, `SLACK_BOT_TOKEN` and optional `INVESTIGATOR_MARKETING_CHANNELS`. Disabled calls return 503 with `state=disabled`, so Preview can't claim Production's shared state.

**Enable:** deploy the reviewed code, set `INVESTIGATOR_POSTING_ENABLED=true` for Production only, and redeploy. The first enabled run stores an activation cutoff in `investigator_activation`, which later redeploys keep. `Investigations.migrate()` applies `investigator/schema.sql` idempotently, only after all gates pass. The monitor's migration never applies investigator tables.

**Disable:** set `INVESTIGATOR_POSTING_ENABLED=false` in Production and redeploy. The monitor keeps running. Running invocations may finish. Re-enabling resumes admitted retries. Don't delete activation or deduplication rows to reset it.

**Admission:** only live `notifications` rows with `action=initial`, `status=sent`, no `parent_ts` and a `message_ts`. The Slack timestamp must be at or after activation and at most two hours old. `incident_id` is unique. `monitor_read` notices are skipped. There is no backfill of old incidents.

**Analysis:** states go `pending → analyzing → ready`, or `failed`. At most three analyses per incident and one per run. Database-clock leases last 330 seconds. Network calls run outside transactions. A failed answer validation is final; transient failures retry after five minutes.

**Delivery:** `ready → delivering → sent`. Text and blocks are rebuilt from the stored validated answer at send time; if that fails, the stored text is sent alone.

- Uncertainty is recorded before sending. After a crash or ambiguous error, it searches the thread (`conversations.replies` metadata) before any resend. A failed lookup never proves absence.
- Slack `internal_error`, `fatal_error` and unknown errors are ambiguous. Explicit rejections (`channel_not_found`, `not_in_channel`, `invalid_auth`, `msg_too_long`, `ratelimited`) are definite failures.
- Retries back off from 5 to 80 minutes, or longer if Retry-After asks. Up to three deliveries per run.
- **Six-hour limit:** if the parent post is more than six hours old and no send is uncertain, the row becomes `failed` with `error_code=stale`. Past 24 hours, an unresolved lookup ends as `failed/unreconciled` without sending.

**Budget:** 270 seconds per run. Analysis ends at 240 s, delivery by 265 s. Each model request uses `min(120, remaining)` seconds and at most 16,384 output tokens. Ten reads, including one required Slack-context read. Shopify reads can stop after 90 seconds. Packets and results are capped at 32,000 characters, replies at 16,000. Deadline failures retry; partial output is never posted.

There is no separate watchdog for the investigator. Handler errors log only the exception class and return 500.

### Reply format and wording

- Model text is escaped, so it can never mention people or ping the channel. Only the renderer adds the technical-owner tag.
- Evidence IDs, tool names and read counts stay in the stored answer and execution log, not in Slack. Only the checked Pacific time appears in the footer.
- `jargon.py` rewrites technical terms (capture, linkage, cohort, ingestion, query, order references and so on) into plain language. Sentences that can't be rewritten are removed as a last resort, and one technical follow-up line is added instead. At least one open question always remains.
- The prompt explains that visitors arriving through an unmonitored page count in the monitored conversion rate only once they reach a monitored page. A growing share from such a page can move the rate without a real change in conversion. The model may name unmonitored pages only from `posthog_entry_pages` or `posthog_entry_sources` evidence.
- Low match-rate explanations include the matched/total sample. Outage evidence takes precedence.

### Run offline

From the repository root:

```sh
python3 -m investigator packet --case sep22-meta-surge
python3 -m investigator run --case sep22-meta-surge --transport scripted
python3 -m investigator run --case sep22-meta-surge --transport responses
python3 -m investigator evaluate --transport codex
python3 -m investigator evaluate --transport codex --case oct15-cvr-high
python3 -B -m unittest discover -s tests -p 'test_investigator.py'
```

Recording live fixtures (needs read credentials):

```sh
python3 -m investigator record --case sep22-meta-surge
python3 -m investigator record --case sep22-meta-surge --tools order_reconciliation
python3 -m investigator record --case sep22-meta-surge --tools posthog_errors,posthog_ingestion
# monitor_rows from an exported production run_log (intent cases only; no credentials needed for this tool alone)
python3 -m investigator record --case oct15-cvr-high --tools monitor_rows --run-log-file <path-to-run_log.json>
```

**Cases:** `sep22-meta-surge`, `sep10-11-diversion`, `sep15-invalid-order-ids` (built from replay output files) and `oct15-cvr-high` (built from a stored production alert). This copy of the repository doesn't include `replay/output/`, so only `oct15-cvr-high` has all its inputs here. `run` and `evaluate` always use fixture tools, even when credentials exist.

- **Production-alert cases:** a case with `intent_file` builds its packet with the same `packet.live()` path production uses. The path must name a regular file inside the repository.
- **Known gaps:** `"expect": "fail"` marks a case today's tools can't solve. A rubric miss reports `XFAIL`; a pass reports `XPASS` and fails the run, so the expectation gets removed. Validation and transport failures still report `FAIL`.
- **Scripted runs** grade production-alert cases on validation only.
- **Codex transport and PATH:** put the runtime venv's `bin` first on `PATH` (for example `PATH=/tmp/cvr-runtime/bin:$PATH python3 -m investigator evaluate --transport codex`). Otherwise tool calls fail silently and the model answers with no evidence.
- **New cases:** give each a neutral name (the model sees it). Test grading logic on synthetic cases, never on a real case's `expect` value.

`run` and `evaluate` write `output/<case>-answer.json`, `<case>-execution.jsonl` and `<case>-reply.txt`; `evaluate` also writes `output/report.md` and exits nonzero on any failure. `tests/test_slack_blocks.py` pins phrases in the saved `sep15-invalid-order-ids` answer, so commit refreshed replay-case outputs only with a matching test update.

### Transports

- **Responses** (production path): needs `OPENAI_API_KEY`. Uses urllib, model `gpt-6-astra` with medium reasoning, strict function tools and strict JSON output. 120-second timeout, 16,384 output tokens, continues with `previous_response_id`. Incomplete responses and refusals fail the run. Saves the actual model name.
- **Codex** (local evaluation only): defaults to `gpt-6-astra`, medium. Runs non-interactively with a 900-second timeout in a temporary session under `output/`, with `--sandbox workspace-write`, `-c approval_policy="never"`, `--ignore-rules` and `--no-daemon`. Network access is off and writes are limited to the session directory. `HOME` and `CODEX_HOME` point at the session, with only a copy of the login and a minimal config (no personal config, skills, plugins, MCP servers or web search). Credentials for APIs, the store and Slack are not passed in. Transcripts are deleted on exit.
- **Scripted:** deterministic smoke-test transport with canned answers; no model call.

**Residual risk (Codex):** the sandbox doesn't restrict file reads. Only run the evaluator on a machine whose readable files you would show the model.

The Codex evaluator calls tools through:

```sh
python3 -m investigator tool --session <session-directory> --name posthog_breakdown --args '<JSON arguments>'
```

The CLI writes `requests/<uuid>.json` and waits up to 120 seconds for `responses/<uuid>.json`. The parent process runs each call through its own fixture toolbox and keeps the budget and execution log in memory, so session files can't fake accounting. The model can't request arbitrary SQL, API methods or credentials.

### Evidence and privacy

- `schema.py` validates every answer: field types, limits, owners, banned wording, and that each cited evidence ID is a successful read. It checks that citations exist, not that they are correct.
- The execution log records every attempted read with status `ok`, `error` or `not_recorded`, plus arguments, duration and a result digest. Failed reads carry a fixed `error_code`; provider and exception text never enter it.
- A live read that times out, loses its connection or gets HTTP 5xx is retried once, immediately, if at least 60 seconds remain. HTTP 429 and PostHog concurrency limits are not retried.
- Results are reduced to aggregates and redacted twice: mentions, emails, IPs, identifier fields, secret-like `key=value` pairs, long numbers and URL query strings are removed. Slack authors become `teammate`, and text is capped at 300 characters. Regex redaction is not a general personal-data filter, so review new providers carefully.
- Packets use `monitor.formatting.format_message`, so `alert_text` is the short delivered alert; full numbers stay in `values` and `context`.

### Tools

All live tools are read-only, use Pacific time, and return aggregates only. Order IDs stay in memory and never enter results, logs or recordings.

| Tool | What it reads |
|---|---|
| `posthog_breakdown` | The monitored cohort split by a dimension (including campaign, source/medium, `utm_content` ad, and `new_vs_returning`) |
| `posthog_series` | Time series such as visitors and page views |
| `posthog_entry_pages` | Where visitors land on `deals.beautyco.example`, including unmonitored pages |
| `posthog_entry_sources` | Entry pages split by campaign or ad |
| `posthog_errors`, `posthog_ingestion` | Exception counts and event delivery lag |
| `order_reconciliation` | Matched vs unmatched Shopify Eye Gel orders by checkout surface, payment method, device or new vs returning |
| `shopify_order_mix` | Order count, averages, discount share, pack mix and discount codes, compared with a day and a week earlier |
| `shopify_changes` | Discount changes and updates to the three Eye Gel packs |
| `monitor_rows` | The monitor's own past checks from `run_log` |
| `slack_context` | Recent messages in known marketing channels |
| `vercel_deployments`, `gitlab_merges` | Stubs that return `not_recorded` |

**Breakdowns:**

- On the alert day, buyers come from a live Shopify order read, using the monitor's own adapter and counting rules. The six-hour warehouse view is only a fallback. Each result's `buyer_source` and `live_order_read` (`ok`, `failed`, `not_attempted`) say which was used.
- The live read also applies to the previous day when the alert is within three hours after midnight. At most two day reads per investigation, sharing a 90-second Shopify budget.
- `new_vs_returning` counts a person as returning if they viewed a monitored page in the 30 days before the window. That bound keeps the query under PostHog's timeout.
- Campaign and ad labels are cleaned (control and zero-width characters removed, cut to 120 characters, `(none)` for empty) and grouped as `(other source)` unless at least 5 people share them in the window.

**Entry pages and entry sources:**

- Take a window of at most 24 hours. One query covers the window plus the same clock hours a day and a week earlier.
- A path keeps its own label only if it is a single lowercase segment of 1–48 characters, has a letter, isn't ID-shaped, and at least 5 people entered on it in one window. Everything else becomes `(other path)`. The visitor threshold is what stops per-visitor tokens from leaking.
- Figures per page: people, how many later reached a monitored page, buyers (any product, any host), and whether the page is monitored.
- Only page views are filtered to `deals.beautyco.example`. Purchases come from the checkout host, so filtering them by host would show zero buyers.
- Traffic here is unfiltered, and buyers are not the monitor's Eye Gel definition. It shows where visitors land, not the monitor's metric.
- Entry pages return the top ten plus a remainder; entry sources return the top 15 (page, source) pairs plus a remainder. `split` is `campaign` or `ad`.

**`order_reconciliation`:** reads Eye Gel orders in the window (excluding tests and subscription renewals) and matches their IDs with PostHog purchases. Device is known only from a matching purchase event; unmatched orders show `(no browser event)`. Up to 20 rows. Failed reads return an error, never partial counts.

**`shopify_order_mix`:** compares the window with the same hours a day and a week earlier. Money figures cover whole orders, including free gifts and stacked codes, so they're only for comparing windows, not product prices. Codes used by fewer than 5 orders become `(other codes)`.

**`monitor_rows`:** takes a window of at most 24 hours. Up to three hours returns every check; longer windows sample hourly. Rows carry the page-set revision (`legacy-four-pages`, `five-pages-2026-10-01`, `six-pages-2026-10-16`) so old checks aren't compared with current ones. Measurement totals cover overlapping three-hour windows and must never be summed. Histories over 30,000 characters use a shared `reason_legend` and rounded numbers.

**`slack_context`:** read-only `conversations.history` for `cro-test`, plus channels listed as `INVESTIGATOR_MARKETING_CHANNELS=C…:channel-name,C…:another-channel`. The bot must be a member of each channel. `search.messages` isn't used, because it needs a user token.

### Fixtures

Each fixture file is a list of `{args, result, source, recorded}` entries, matched by exact canonical JSON. Entries derived from replay aggregates have `recorded: false`; live recordings have `recorded: true`. Missing files or arguments return `not_recorded`, never healthy or zero. Rubrics never reach the model.

`record` needs `POSTHOG_API_KEY`, `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET` and `SLACK_BOT_TOKEN` (only names are printed if missing). It saves redacted results and prints `ok`, `error`, `not_recorded` and `kept_existing` counts. Failed reads keep an existing entry. With `--run-log-file`, `monitor_rows` reads an exported `run_log` (a JSON list of `{tick, detector, result}`, optional `namespace`) through an in-memory store; an invalid export writes nothing.

Case notes:

- **Sep 15:** the default `posthog_breakdown` fixture contains invalid zero totals from an old midnight scan bug. Re-record it before relying on it: `python3 -m investigator record --case sep15-invalid-order-ids --tools posthog_breakdown`.
- **Sep 10:** buyer matching before September 15 is unavailable, so zero matches don't mean zero sales.
- **Oct 15 (`oct15-cvr-high`):** a real CVR HIGH alert. Its rubric expects the unmonitored entry page `/eg41-flip-game` and the campaign behind it. With `posthog_entry_sources`, the investigator found both in three runs out of three.
- `slack_context` fixtures record a failed read (the bot wasn't in `#cro-test`) or `not_recorded`, so teammates' messages stay out of the repository.

### Known gaps

- Exact Shopify price changes, theme publishes and app installs aren't available; they return `not_recorded`.
- Meta Ads, Klaviyo and GTM aren't connected. Vercel and GitLab tools are stubs.
- Successful Slack reads, and delivery retry or reconciliation under a real failure, are unverified.
- The answer validator can flag a landing-page URL followed immediately by "?" as unsafe text (a false positive). Not fixed yet.
- Validation proves citations exist, not that the explanation is right. Human review still matters.
