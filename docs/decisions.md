# Decisions

User decisions in force, newest first. Quotes are the user's words. Add new decisions here, then update [the plan](plan.md) and [metric contract](metric-contract.md).

## October 21, 2026: force-push rebased MR branches with a lease

Asked how to publish an MR branch rebased onto `main`, the user chose: **"force push with lease and record this approach for this project for future decisions"**.

Agents force-push their own rebased MR branches without asking, always with `git push --force-with-lease=<branch>:<last-pushed-sha>`, so a push never overwrites commits someone else added. A refused lease stops the push for a look at what changed. This replaces the rule that a rebased, pushed branch needs the user's approval before each force-push. Branches the agent didn't create still wait for the user, plain `--force` stays off-limits, and the pre-push gates still run. Metrics and history are unchanged.

## October 20, 2026: short routine alerts, loud real problems

User: **"simplify what they say so we don't go "blind" to them. Too much info causes us to overlook the channel when something goes wrong. And when there is something wrong it should be super clear and visible, definitely differentiated from the normal alerts"**. Asked which alerts get the loud treatment, the user chose **"P1s + conversion LOW (Recommended)"**. Asked whether loud alerts ping the channel, the user chose **"Yes, @here on loud initials (Recommended)"**.

| Topic | Decision |
|---|---|
| Loud alerts | First posts of a suspected order outage, a P1 measurement alert, and a conversion-rate LOW alert. Each has a `🚨 ACTION NEEDED: <title> · Eye Gel` header, one bold sentence saying what is wrong, one fact line, and an owner line that starts with `<!here>`. Conversion LOW stays P2 in the plan; it is loud by this decision. |
| FYI alerts | Every other first post (conversion HIGH, traffic, P2 measurement) is one two-line section: icon, title, the key numbers and window, then a short note and the Dashboard link. |
| Monitor health | Monitor read issues and watchdog alerts are a two-line technical note (🛠️) that tags only Emi. |
| Thread replies | Updates and recoveries are one line and never ping. A real problem that arrives as a thread reply is the incident's first loud post, so it uses the loud layout with `<!here>` and is also shown in the channel (`reply_broadcast`): an escalation into P1, and a conversion LOW that joins an already open traffic incident. |
| Removed from Slack | Top pages and campaigns (loud conversion LOW keeps one "Top campaign" line, because its owner is told to check campaigns), add-to-cart and order lines, the before-automated-visits count, the cohort footnote, P1/P2 labels and dividers. The investigator's thread reply covers the detail; its packet keeps the same `values` and `context`, and only its `alert_text` becomes the new short text. |
| Mentions | `<!here>` is added by the loud renderer only, after escaping, so labels and investigator prose can never ping the channel. All other mention rules are unchanged. |

Agent's choices under this decision: the monitor read issue note no longer says whether visitor events were arriving normally, because the two-line technical note keeps only the cause and the pause; the October 7 rule that it say so only when a same-check ingestion read shows it lapses with that line. Page-view loss is titled "Page views low" instead of "Tracking outage", because the plan says it must not presume broken tracking. Thread updates stay one line: the "not evidence that sales changed" caveat appears on measurement first posts, not on every hourly update under them, while the page-view check repeats wherever page-view loss appears. A traffic thread reply attached to a CVR incident keeps its one-line campaign hypothesis, the second exception to the no-breakdowns rule. Measurement thread replies use a neutral subject ("Sales tracking resolved", "Page views update"). Escalations into P1 and conversion LOW joining a traffic incident count as the first loud post, because a real problem hidden in a thread is what this decision exists to stop; the Slack adapter gained a `broadcast` flag for them. A delayed escalation or conversion LOW still pings. A delayed first post is threaded under a fresh one that already pinged, so it keeps the loud layout without `<!here>`, and every delayed note gives the time of the check. The watchdog Worker renders the same new copy and needs a redeploy (authorization required) to match. Detection, thresholds, severities, routing and persisted data are unchanged; no history recomputation is needed.

## October 16, 2026: watch the Eye Gel split-test page

User: **"git proceed with this"**, linking Wren's Slack message that lists the live split-URL tests: Eye Gel `https://deals.beautyco.example/eg41-bof-rd5` tested against the control `/eg41-bof`, and three Neck Cream pages (`/nc41-redesign`, `/nc41-bof-rd5`, `/nc41-og`). Asked how to treat the Neck Cream pages, given that this monitor counts Eye Gel orders only, the user chose **"Eye Gel + separate NC monitor"**: add the Eye Gel page here, and build Neck Cream as a separate monitor instead of adding its pages to the Eye Gel metric.

Add `/eg41-bof-rd5` as the sixth exact HTTPS funnel page, with the existing optional trailing slash and query/fragment suffix rules. Count each person once across all six pages. Eye Gel product qualification, exclusions, windows, thresholds and routing remain as adopted. This supersedes the October 1 five-page set. Neck Cream pages stay out of the Eye Gel metric; their monitor is separate work.

Implementation interpretation (agent recommendation, not a separate user decision): the same handling as October 1. Live/reconciliation SQL, investigator reads and prompt and alert links are updated; new run-log results carry page-set revision `six-pages-2026-10-16`; baselines recompute through the SQL revision cache key; checkpoint calibration and previous traffic pairing are retained. Calibration is retained because pooled reconciliation CVR over the two completed days since the page launched moves only 4.5536% → 4.5974%, although the added scope (1,130 of 29,735 retained viewer person-days, 3.8%) is larger than October 1's. Hourly first-view cohorts can shift more than daily totals, so check post-deploy hourly residuals. See the [page evidence](../evidence/eg41-bof-rd5-page-2026-10-16.json).

## October 16, 2026: an external watchdog on Cloudflare Workers

User: **"instead of signing up for a cron monitoring service, cant we use a workflow that fits us minimally anyways with slack alerts?"** After comparing GitLab CI schedules, PostHog alerts and Cloudflare Workers: **"we do alrady have a cloduflair account and we have a pro plan and workders compute sub"**. Approval to build, deploy, store its secrets and post, including one test alert: **"git proceed, email fallback is "emmanuel.jerez@beautyco.example""**.

| Topic | Decision |
|---|---|
| Watchdog | Restores step 3's external watchdog, which the [September 28 go-live](#september-28-2026-production-go-live) skipped. `cvr-watchdog` runs on the company's existing Cloudflare Workers Paid account, outside Vercel, and receives the monitor's existing `WATCHDOG_URL` / `WATCHDOG_FAIL_URL` pings. |
| Alerts | Same rules and copy as the monitor's watchdog port: a P1 "Monitor issue" in `#performance-alerts` (`C0EXAMPLE01`) from the `cvr_alert` bot when no evaluation has arrived for over 15 minutes, or while failure signals keep arriving; only the initial alert tags Emi; the recovery is a thread reply. |
| Email fallback | When the watchdog's own Slack post fails, it emails `emmanuel.jerez@beautyco.example` once per incident, plus the recovery. It stays off until a sending subdomain is onboarded to Cloudflare Email Sending. |
| Agent's choices under this approval | Push pings rather than reading Neon, so the Worker holds no database credential; state in one Durable Object; the monitor fixes in MR !154 first (pings only from live posting, ping errors can't skip delivery, the failure signal counts only rows still being retried). |

## October 7, 2026: monitor read failures are a monitor issue, not a P1 tracking outage

Context: the monitor's own PostHog reads timed out or returned HTTP 503 on Oct 3 at 22:30–22:40 and 23:00–23:10 PT, and on Oct 4 at 19:25–19:35 PT. Each episode posted a "P1 · Tracking outage" alert that tagged Emi and drew an investigator reply asking the media buyer to check ads. The reads that did succeed showed events arriving normally and 92–94% of orders matched. Every PostHog timeout/5xx episode from Sep 29 to Oct 7 lasted at most three failed evaluations (15 minutes). The only longer one was the Sep 29 HTTP 400 caused by a bug in the monitor's own SQL.

User: **"look at changing the alert wording for PostHog read failures, or making recovery wait longer before it can re-alert. We don't want to bother the team with this situation and produce alert spamming"** and **"We don't want to also falsely label this as a P1 when it isn't"**. Asked how transient PostHog read failures should surface, the user chose **"Post after 30 min (Recommended)"**. Asked whether to proceed with the full proposal, the user chose **"Yes, full proposal (Recommended)"**.

| Topic | Decision |
|---|---|
| Classification | A failed current read with no independent measurement breach is a **monitor read issue**: the new `monitor_read` detector, with its own incidents. It carries **no P1/P2 label**, tags only Emi on the initial post, and gets no investigator reply. Its copy says the monitor can't read its data and that this is not evidence of a tracking, sales or funnel problem. It says events are arriving normally only when a successful ingestion read in the same check shows it. |
| Transient failures | PostHog timeouts, connection errors, HTTP 429 and 5xx post after **6 consecutive failed evaluations (30 minutes)** instead of 2. |
| Non-transient failures | Other HTTP 4xx, decode or validation errors, incomplete snapshots and Shopify read failures still post after **2 consecutive failed evaluations**, as a monitor read issue. |
| Intermittent failures | A monitor read issue also posts once when **two live hourly CVR checks in a row** are held or skipped only because of read failures, so stop-start failures can't silently pause CVR for hours. |
| Recovery and re-alerts | A monitor read issue recovers after **3 consecutive complete evaluations**. Failures while it is open stay in its thread. No separate cooldown is added: a new post needs another full episode. |
| Unchanged | CVR is still held from the first failed evaluation, with the September 25 and September 30 hold and recovery rules. Real measurement breaches (capture, linkage, page-view loss, staleness, ingestion lag) keep their P1/P2 Tracking outage alerts and investigator replies. Routing, the other detectors, thresholds, SQL and HogQL are unchanged. The historical replay has no runtime read-failure inputs and stays byte-identical. No metric or history recomputation is needed. |

This supersedes the posting rule of the September 25 "two-tick source notification" decision for read-failure-only episodes. It also supersedes the September 30 (later) vocabulary entry that counted read failures as a Tracking outage, and the plan's P1 rule for an unavailable source.

## October 6, 2026: how strict typing reaches zero errors

Asked how the type errors left after the test typing should reach zero without the baseline, the user chose **"Guards + design + ignores (Recommended)"**: fix production contract mismatches with design MRs, replace natural-failure reads of optional fields with explicit checks that raise the same exception and message, and give the rest a reasoned `# pyright: ignore`. Asked whether those ignores could be approved by category instead of one by one, the user answered **"proceed with your own judgement and decision making"**, so the agent approved them by category.

Asked how to handle 19 errors from two contract mismatches that no clean, behavior-preserving design had fixed (the warm-up/live-source store capability and the runner checkpoint), the user chose **"Reasoned ignores (Recommended)"**: a known-contract-mismatch category pointing at the parked redesign !138.

The approved categories and the lasting typing rules are in `AGENTS.md` (Type safety).

## October 6, 2026: don't post a NULL stored investigator reply

Asked **"The investigator's stored fallback reply can be NULL in the database. If it ever is, the investigator would post the literal text "null" to the Slack thread. There's no Python error, and it has never happened. What should the type fix do?"**, the user chose **"Skip posting a null reply (Recommended)"**.

A NULL stored reply is no longer posted to the incident thread. Every non-NULL reply is delivered exactly as before. (Code review later found the old behavior would have sent a JSON `null` text, which Slack most likely rejects, rather than posting the word "null"; either way no useful reply was delivered.) Implemented in !146, part of the strict-typing migration.

## October 6, 2026: standing approval to read production data

User: **"you are authorized to always read production data"**

Agents may read Production without asking each time, using only the read-only tools: `neon-read-only` (with `READ ONLY` transactions) and `vercel-read-only`, through the `bws-secret-run` runner. This covers the post-merge checks in `AGENTS.md`. It doesn't authorize any write, Slack post, or export of person-level rows; evidence files still hold aggregates only.

## October 5, 2026: merge ready MRs without a fresh request

User: **"merge them when ready. create another mr that changes the instructions. mr's are mergeable when ready unless explicitly stopped or pre-emtively denied."**

Agents merge MRs once the gates in `AGENTS.md` pass and review is done. A stop or denial from the user, in the conversation or on the MR itself, blocks the merge until the user lifts it. This supersedes the merge clause of the September 24 "Changes go through GitLab MRs" decision. Existing unmerged branches such as `replay-adopted-settings` still wait for the user, and deploy-affecting MRs still merge alone. Every merge to `main` still deploys to Production, so the agent tells the user after each merge so the post-merge tick check runs. Metrics and history are unchanged.

## October 5, 2026: typing decisions

- **No CI:** **"lets remove the gitlab pipelines completely, and instead have yourself run the tests before finalizing 'git-proceed' everytime."** The agent that publishes an MR runs the gates in `AGENTS.md` before every push.
- **Casts in checkpoint decoding:** the user approved treating checkpoint decoding in `monitor/core/state.py` (`decode` and `Stateful.from_state`) as part of the database-row boundary, where `typing.cast` is allowed with a reason; malformed checkpoints keep raising the exceptions Python raises.
- **Packet shape guard:** asked how the investigator packet should be typed when redaction returns an untyped dict, the user chose **"Add a guard that rejects"**: a structural guard raises on malformed intents or `cases.json` entries that previously passed (for example `windows: null`). Valid packets are byte-identical; only malformed input changed behavior.

## Strict typing: decisions adopted from the type-safety audit

Adopted by the user from the type-safety audit at the start of the strict-typing migration (recorded in its plan on October 5, 2026):

- **Language:** stay on Python 3.12, no rewrite; `.python-version` pins `3.12`.
- **Gate:** basedpyright `all` is the only blocking checker; mypy is advisory and never blocks.
- **Strictness:** the same `all` configuration everywhere, tests included; no rule overrides or warning downgrades.
- **Validation library:** `msgspec` at external boundaries only. No Effect-style library: typed exceptions, `TypedDict` discriminated unions with `match`/`assert_never`, and `Protocol` ports. Why msgspec and not Pydantic (audit, verified): msgspec decodes into `TypedDict`s that stay plain dicts and keep input key order, while Pydantic reorders `TypedDict` keys to declaration order, which would change the JSON stored in Neon; msgspec's wheel is also far smaller.

## October 2, 2026: remove the investigator's internal coverage list

Asked **"Remove ReplyDocument.coverage, the investigator's internal checked/failed/not-checked list?"**, the user chose **"Remove it (Recommended)"**.

The reply renderer no longer builds a checked/failed/not-checked list. Slack has not shown it since the September 30 marketer-friendly copy decision, and nothing stored it. The stored execution log still records every attempted read with its status, and citations still must refer to successful reads. Slack text and blocks, the model prompt, validation and storage are unchanged. Metrics and history are unchanged; no recomputation is needed.

## October 1, 2026: watch the Eye Gel redesign page

User: **"add this link for the alert to watch and create mr: https://deals.beautyco.example/eg41-redesign"**.

Add `/eg41-redesign` as the fifth exact HTTPS funnel page, with the existing optional trailing slash and query/fragment suffix rules. Count each person once across all five pages. Eye Gel product qualification, exclusions, windows, thresholds and routing remain as adopted. This supersedes the September 22 four-page set.

Implementation interpretation (agent recommendation, not a separate user decision): live/reconciliation SQL, investigator reads/prompt and alert links are updated; [aggregate evidence](../evidence/eg41-redesign-page-2026-10-01.json) includes daily scope-impact recomputation. Immutable replay/evidence/fixtures retain their historical four-page scope. Baselines recompute via the SQL revision cache key; checkpoint calibration and previous traffic pairing are retained, and new run-log results carry the page-set revision. Calibration is retained because the added scope is 704/173,720 viewer person-days (0.405%) and pooled CVR moves 3.8384% → 3.8573%. Hourly first-view cohorts can shift more than daily totals, so check post-deploy hourly residuals. Warm-up of five-page history can still cause `insufficient_history` until baselines load. See [history operations](../monitor/README.md#page-set-changes). Production application and Neon history recomputation await deployment and are not verified in this change.

## September 30, 2026: PostHog retries and isolated source-hold recovery

User: **"git proceed"**, after quoting the recommendation to ship the budget-aware retry fix and clear isolated source-only holds on the next healthy evaluation. This authorizes both steps in one MR.

- Current PostHog reads honor Retry-After values up to **60 seconds** instead of 30. Shopify retains its 30-second cap. The wait plus the existing 30-second retry allowance must fit the **150-second source deadline from handler entry**, and the allowance is checked again after sleep. Above-cap requests are skipped rather than retried early. Each failed attempt records the requested Retry-After, chosen sleep and remaining source budget as sanitized numeric diagnostics.
- An isolated, unconfirmed `source_unavailable` hold clears on the next evaluation with all required current reads successful and no independent measurement breach. It creates neither an initial incident nor a recovery reply. A source failure confirmed by two actual failed evaluations, or any independent capture, linkage, lag, pageview or freshness breach during the same episode, retains **three consecutive healthy checks**. A later isolated read failure cannot shorten a real incident's recovery.
- Missed ticks preserve the hold and failure counter without confirming or clearing them; only an actual healthy evaluation can clear an isolated hold. Duplicate invocations and reconstructed hourly checks do not advance the current failure gate. Older checkpoints without explicit source-only eligibility conservatively retain three-check recovery; no database migration is needed.
- The five-minute cron and hourly **:05** schedule stay as adopted. Re-running previously held hourly checks is deferred; this change makes the next healthy scheduled check eligible, without backfilling already held checks.

Context supplied in this conversation: isolated PostHog concurrency 503s at :00 and :15, with `retry_after_exceeds_cap` since 08:00, held the morning hourly checks. The exact production header value was not recorded. Offline tests reproduce both the old cap rejection and the healthy :05 check being held, and exercise the reported 11:00–11:30 sequence. The historical aggregate replay has no runtime retry/failure-gate inputs; it was regenerated and all tracked outputs remain unchanged. Implementation and offline verification are complete on this branch; deployment and Production read-log validation remain pending.

## September 30, 2026 follow-up: upper-bound daytime sensitivity

User: **"Your upper-bound comparator U95 < 70% is the right direction"**; **"Please evaluate upper-bound variants with higher floors so that daytime sensitivity stays close to the current 70% ratio rule while small samples keep their protection"**. Requested comparisons: upper95-floor75, upper95-floor78, upper95-floor80 and upper90-floor75. The proposal must suppress both 9/13 false alarms, fire at the first evaluable September 15 tick and at 26/54, and at n=80 fire at a ratio no lower than about 66%.

The [updated offline report](../replay/match-rate-bound-report.md) recommends upper90-floor75, satisfying all three constraints without relaxation. The initial evaluation kept the defaults and replay of record unchanged. The subsequent approval is recorded in the amendment below: upper90-floor75 is now the adopted code default and the replay of record has been regenerated. Production deployment is not verified in this change.

## September 30, 2026 (later): "order match rate" replaces "tracking issue"

Context: the first capture alert (01:35 PT, 9 of 13 Eye Gel orders matched) was a small overnight sample with four ordinary thank-you-page misses, not a tracking defect. The investigator reached the right partial conclusion but its Slack reply lost all content to the jargon filter. User: **"displaying this as a tracking issue can confuse marketers into thinking that there is an issue with our tracking scripts or tracking tags with Google Tag Manager"**; **"I can confirm that this is the direction that we need to go."**

| Topic | Decision |
|---|---|
| Vocabulary | The capture metric is the **order match rate**: the share of qualifying Shopify orders with a matching browser purchase event. Orders without one are **unmatched orders**. "Tracking issue" names a cause and is reserved for real outages. |
| Two alert states | **Tracking outage** (events stopped or stalled, ingestion lag, read failures; P1 cases) versus **low order match rate** (some orders lack a browser purchase event while event flow is normal). Low match-rate copy states the sample size and that order events are still flowing; recovery copy says the rate is back above the threshold as new orders arrived. |
| To-dos | 1. Rename the copy and the investigator's fixed measurement summary to the new vocabulary. 2. Give the investigator an aggregate-safe order reconciliation tool (matched vs unmatched by checkout surface, payment method, device, new vs returning; no identifiers) and connect `monitor_rows` so it can cite rule history and same-hour baselines. 3. Change the jargon filter to rewrite or allow-list instead of deleting, and never drop open questions entirely. 4. Evaluate a volume-aware lower bound for the match-rate rule instead of the raw 70% ratio, validated by replay, before changing thresholds. Item 1 is complete offline: monitor labels/copy distinguish low order match rate from tracking outage, including explicit outage precedence, neutral wording for reduced purchase-to-visit matching or unknown reasons, and recovery; the investigator fixed summary and prompt use the new vocabulary. Item 3 is complete offline: an explicit presentation rewrite map and plain-term allow-list preserve useful conclusions; unresolved sentences use a last-resort fallback, and validated open questions always keep at least one plain question even if a statement survives removal of the question. Production deployment is not verified. Item 2 is implemented offline in this change (tests); deployment and live reads are not verified. Item 4 is complete: the [bound report](../replay/match-rate-bound-report.md) corrected the direction error and its recommended rule is adopted by the amendment below, implemented as the default and validated in the regenerated replay of record. |
| Match-rate rule direction | User first said **"let's keep the volume-aware lower bound."** **Amendment:** after the replay showed that the lower-bound direction was wrong and recommended upper90-floor75, the user said **"pull latest main from origin and proceed with MR"**, approving adoption of the recommended rule and parameters. The original **"lower bound" wording was a direction error corrected by replay**. The adopted rule fires when the **one-sided 90% UPPER Wilson bound on matched/orders is below 0.75** over the trailing three hours; equivalently the 90% lower bound on the unmatched share exceeds 0.25. Minimum **1 qualifying order**; **P1 at ≥20 orders, P2 otherwise**; recovery remains **3 consecutive healthy five-minute ticks**. The old raw 70% / 10-order rule and lower-bound variants remain available only for historical comparisons. The code default and replay of record adopt this rule; production deployment is not verified here. |
| Unchanged | Routing, unavailable-capture/source severity, other detectors and the three-healthy-tick recovery stay as decided. Vocabulary (to-do 1) and jargon-filter changes (to-do 3) are complete offline; Production deployment is not verified. Investigator tools (to-do 2) are implemented offline (tests); deployment and live reads are not verified. No metric/history recomputation is needed for these presentation and read-only tool changes. |

## September 30, 2026: retire the legacy PostHog CVR alert

User: **"retire the posthog cvr alert"**. Follow-up choices: **"Disable (Recommended)"** and **"Proceed on my call"**.

The legacy "Eye Gel CVR below 3% (daily)" alert was disabled Sep 30 ~10:46 PT (`enabled=false`, state `Not firing`), not deleted. Its config, Slack destination HogFunction, insight and dashboard tile were left intact; setting `enabled=true` reverses retirement. The user's instruction authorized retirement on the user's call. This supersedes the earlier plan to keep it running until separately authorized retirement and completes plan step 6. [Retirement evidence](../evidence/legacy-posthog-alert-retirement-2026-09-30.json) records the supplied agent-session PostHog MCP results; no external checks were rerun for this documentation update. Metrics and history are unchanged; no recomputation is needed.

## September 30, 2026: marketer-friendly Slack copy and technical follow-up

User: **'Copy needs to be non-dev, marketer friendly. Technical details is managed by the agent regardless. Anything technical that needs follow up can tag "Emi" (Emi Jerez). But the front facing messaging cannot be geared towards agents and devs. Agents and devs will follow up as needed in the backend.'**

| Topic | Decision |
|---|---|
| Slack copy | Use short, marketer-friendly language in every message and fallback. Keep useful visitor, order and conversion numbers, Pacific windows, comparison notes and Dashboard links. Tracking alerts first distinguish reporting trouble from evidence of a sales/funnel change and explain the pause in conversion alerts. |
| Technical contact | Tag Emi (`<@U0EXAMPLE01>`) only on initial measurement/tracking, watchdog and suspected order-outage alerts, and investigator replies with technical follow-up (analytics, storefront on-call or monitor on-call). Collapse technical owners into one renderer-added tag. |
| Other messages | CVR/traffic monitor messages, thread updates, escalations and recoveries mention nobody. Escape every other mention, including all model-written mentions and campaign labels. Keep Slack user ID redaction in model/stored source text. |
| Investigator | Short summary, likely explanations, open questions and next steps. Keep citations, coverage, tool details and read counts in the stored answer/execution log; omit them from Slack. |
| Rendering follow-up | User: "do NOT make jargon a validation failure"; "when rendering succeeds, send freshly rendered plain text". Rewrite jargon in visible prose with explicit plain-language mappings and allow plain terms (September 30 later amendment). Remove only unresolved sentences; use fixed plain copy if a summary cannot be retained, preserve validated open questions with a generic question when necessary, and assign Emi whenever content is removed. Rebuild text and blocks together; stored text is used only on rendering failure. Preserve stored answers and execution logs. |
| Scope | Channel stays `#performance-alerts` (`C0EXAMPLE01`). Detectors, metrics, thresholds, posting gates, storage and delivery behavior stay unchanged. No history recomputation is needed. This worktree change is offline only; deployment is not verified. |

## September 29, 2026: investigator reply cleanup

User: **"Lets remove the ai model and reasoning level, as well as some clean up here. There are empty parts in this thread"**

The reply title is now `🔎 What we found` under the September 30 copy decision; model and effort remain recorded in transport metadata for storage/evaluation. Investigator replies never state a confirmed cause and omit empty sections, coverage lines and optional rationale/blocker suffixes. Monitor alerts and metrics are unchanged; no history recomputation is needed.

## September 29, 2026: incident investigator runtime and replies

User: **"We can enable posting with the data sources that we have, while still working on the missing connections incrementally."**

The user also reports **"I already added the api key to vercel prod envs."** and **"and redeployed prod deployment on vercel"**. This refers to `OPENAI_API_KEY` in Vercel Production; the agent did not verify the environment or deployment. Runtime wiring and one investigator reply per delivered incident in `#performance-alerts` (`C0EXAMPLE01`) are authorized, with technical contact mentions governed by the September 30 decision. Current model remains Responses `gpt-6-astra` / `medium`.

- Own `api/cron/investigate.py` cron and `investigations` table. Under the user's authorization, the agent chose independent reply delivery instead of the previously planned distinct monitor outbox action: an investigator defect must never stall or trip the live alert outbox or watchdog. The worker reuses Slack send/lookup and the pooled Postgres adapter; monitor checkpoints, lease and notification rows are untouched.
- All four gates must match: `MONITOR_MODE=live`, `VERCEL_ENV=production`, `MONITOR_POSTING_ENABLED=true`, `INVESTIGATOR_POSTING_ENABLED=true`. Otherwise no database or model work. Preview cannot claim Production incidents.
- Persist the first enabled-run cutoff in `investigator_activation`. Admit only sent top-level live initial notifications whose Slack timestamp is both at/after that cutoff and at most two hours old. No backfill. Admitted work keeps retrying after two hours. One analysis per invocation, at most three analysis claims, ten reads including Slack context; validated replies persist independently of delivery retries. Agent choice: no first send when the parent alert is older than six hours (the reply fails as `stale`); an uncertain earlier send still reconciles by lookup, and a stale miss fails rather than resending. Unknown Slack write errors count as uncertain, and uncertain rows whose parent is over 24 hours old stop as `unreconciled` without sending. The investigator applies its own schema only after its gates pass; the monitor schema is unchanged.
- Production PostHog and Shopify read tools are available. Slack context fails until the bot joins `#cro-test`; live monitor rows were connected to runtime check history on September 30 (offline tests; deployment not verified), while Vercel/GitLab remain `not_recorded` stubs; Meta Ads, Klaviyo and GTM remain deferred. Current-window buyer completeness is not established with the six-hour warehouse feed.
- **Implemented; Production enablement agent-verified (activation Sep 29 12:27:12 PT); delivery verification pending** ([verification](../evidence/production-verification-2026-09-29.json)). No metric/history change or recomputation.

## September 29, 2026: incident investigator model

User: **"Proceed with astra medium"**.

Use `gpt-6-astra` with `medium` reasoning for both investigator transports. This supersedes the September 28 Sol/high decision below; detector rules, metrics and runtime wiring are unchanged.

On the Sep 22 Meta-surge fixture, `gpt-6-sol`/high failed validation ("personal data or unsafe text") in 3 of 6 attempts. One captured failure had a landing-page URL immediately followed by "?" in an undetermined question: the redaction URL regex treats it as an empty query string and strips it, changing the answer and triggering rejection. This was a validator false positive, not personal data. `gpt-6-astra`/medium passed Sep 22 in 3 of 3 attempts with all rubric items (11–12 reads, 96–125 s).

Follow-up: fix the trailing-"?" URL validator false positive separately; validation is unchanged for now.

## September 28, 2026: incident investigator model

User: **"change the model to gpt 6 SOL. keep the same reasoning level."**

**Superseded by the [September 29 model decision](#september-29-2026-incident-investigator-model).** This previously amended only the model in the [incident investigator decision](#september-28-2026-later-incident-investigator) to `gpt-6-sol`, reasoning `high`.

## September 28, 2026: production go-live

User: **"Let's skip the modern monitoring service setup, and turn on the cvr alert now for production use"**. Follow-up choices: **"#performance-alerts (go-live)"** and **"All detectors"**.

- Runtime CVR, traffic, suspected order outage and measurement P1/P2 alerts route to `C0EXAMPLE01`, without the `[Observation]` label. This amends the earlier September 28 observation-channel decision below and skips step 4's observation period, including its strict-metric actionability assessment. Thresholds, detectors, metric logic and posting gates stay unchanged.
- "modern monitoring service setup" means the external off-Vercel watchdog, step 3's only remaining blocker. It is skipped; no external watchdog is configured. Leave `WATCHDOG_URL` / `WATCHDOG_FAIL_URL` unset, preserving the existing no-op heartbeat behavior and watchdog code/port. Consequently a stopped Vercel cron or persistent delivery failure goes unnoticed. This amends step 3's watchdog requirement. Superseded for the watchdog by the [October 16 decision](#october-16-2026-an-external-watchdog-on-cloudflare-workers).
- Follow-up user decision: **"No need to tag anyone in the Slack messages. Just post to the actual performance alerts channel."** The mention restriction is superseded by the September 30 decision above; messages post to `#performance-alerts` (`C0EXAMPLE01`) only. The earlier continuation of the legacy PostHog daily alert is superseded by the [September 30 retirement decision](#september-30-2026-retire-the-legacy-posthog-cvr-alert); step 6 is done.
- Routing is one global constant, with no environment override. Local/Preview runs with posting enabled would also post to production; keep posting disabled there. `C0EXAMPLE04` remains the test/staging channel, but this runtime cannot select it for one-off tests or local experiments.
- The user enables posting by setting `MONITOR_POSTING_ENABLED=true` for Vercel Production only, then redeploying after the routing change is merged. The fresh `live:strict` namespace must bootstrap its own calibration ([operations](../monitor/README.md#go-live-calibration)).

## September 28, 2026 (later): incident investigator

User wording:

- "I would like to have an AI agent actually look at different pieces of the ecosystem that generates these alerts and also any other resources to further explain and to provide recommended courses of action"
- "set up some agent work with what we already have, but still work on the connections that we are missing"
- "use the GPT-6 Astra AI model on high reasoning"
- "proceed with the first build"

The investigator is additive; detector rules and metrics stay unchanged. It prepares one in-thread reply per incident with likely explanations, cited evidence, undetermined questions and actions by owner. Its tools are read-only and aggregate-only. The investigator reply never states a confirmed cause and omits empty sections. Original model/effort: `gpt-6-astra`/`high`, superseded by the [September 29 model decision](#september-29-2026-incident-investigator-model): current model/effort is `gpt-6-astra`/`medium`.

The first build was an offline harness against Sep 22's Meta surge, Sep 10's traffic collapse and Sep 15's invalid purchase IDs. The [September 29 runtime decision](#september-29-2026-incident-investigator-runtime-and-replies) now authorizes wiring and replies, and replaces the distinct monitor outbox action with independent delivery. Meta Ads, Klaviyo and GTM remain deferred. This parallel track does not block rollout steps 3–6.

## September 28, 2026

| Decision | Detail |
|---|---|
| **Test/staging Slack channel** | "I made a new channel where we can post test/staging alerts/messages to instead of poluting the production one. C0EXAMPLE04". The `cvr_alert` bot's membership in this channel was verified September 28, 2026 via [Slack members list](../evidence/slack-test-channel-membership-2026-09-28.json). |
| **Observation alerts use the test channel until go-live** (superseded by production go-live above) | "the test channel is for local dev and observation primarily". This previously routed every runtime environment to `C0EXAMPLE04` during observation. The later September 28 decision skips observation and switches runtime routing to `C0EXAMPLE01`. Historical replay retains its production destination. |
| **Preview intentionally shares the production database** | "leaving the prod database for prod and preview is fine since preview needs to be a  preview of prod." Preview and Production share the production Neon database; existing namespaces and dedupe keys are unchanged. |

## September 25, 2026 (latest): PostHog read failures and two-tick source notification

The user answered **"yes to both"** to these agent proposals (quoted below):

- **"Should I start the fix MR"** — longer retry with backoff for 504/429/concurrency errors, a cheaper health query, and recording the diagnosis in evidence and the monitor README.
- **"the 2-tick P1 rule"**: **"send the P1 only if the source failure lasts 2 consecutive ticks (10 min). CVR alerts would still be held from the first failed tick. This matches the existing '>10 min stale' threshold."**

Implementation interpretation: only runtime measurement `source_unavailable` notifications wait for two successive actual five-minute evaluations with that reason. The first is `held`, P1, `notification_pending=true`, and holds CVR immediately. Normally a failure at 13:00 followed by one at 13:05 alerts at 13:05: two evaluation slots, not an additional ten-minute timer. Missing ticks neither confirm nor clear the pending failure; the next actual failed evaluation confirms it even across a gap, so missed cron deliveries cannot repeatedly reset a persistent failure. Duplicate runs and reconstructed hourly checks do not advance it. A complete aggregate read clears this counter even while measurement is still recovering; other measurement causes retain their rules. Recovery still needs three consecutive healthy checks. An isolated source failure creates neither an initial notification nor its recovery reply.

The query optimization is conditional on identical live aggregates across at least six Sep 23–25 ticks and a ≥30% memory or duration gain. The one-sample narrower-viewer candidate did not meet the gain threshold, so monitor SQL is unchanged; no cache revision change or history recomputation is needed. The corrected replay remains byte-identical. Runtime retry/gating changes are tested offline and deployed in `21aae12` (MR !11) since Sep 27 10:10 PT; single-failure pending/reset was exercised live on Sep 29 at 08:00 and 10:00 PT; successive-failure notification is not yet exercised in Production ([verification](../evidence/production-verification-2026-09-29.json)).

## September 25, 2026: history query fixes

User, on the shadow-run report (ingestion query bound: "A cap like that ignores any event ingested more than 2 days after it happened, so the cap length is your call"; warehouse history: Codex recommended a PostHog materialized view of qualifying Eye Gel orders): **"production branch has schema already. proceed with fixes."**

| Decision | Detail |
|---|---|
| **Ingestion lag population is bounded** | The ingestion probe only considers deliveries of events whose own timestamp is at or after Pacific day start minus 2 days (the events sort key; needed for PostHog's 10 s HogQL limit). Deliveries delayed by more than 48 to 72 hours, depending on the time of day, are no longer lag evidence. Cap length chosen by the agent under the user's delegation; delivery counts were unchanged on the three days measured (`evidence/history-query-limits-2026-09-25.*`). No stored history was recomputed: nothing had ever been cached, and the SQL revision change invalidates any cache. |
| **History reads a materialized view** | Prior-day history reads `eg_orders_warehouse`, a PostHog materialized view over `shopify.orders` with the replay's qualification, refreshed every 6 hours. Definition in `monitor/queries/eg_orders_view.sql`. The Shopify Admin API was not used for past days because the metric contract requires the warehouse for history. |
| **View created with the user's authorization** | The user authorized the PostHog write and the view was created on Sep 25 (project `194853`, id `01a0d9e6-bfad-0000-2981-9e1a00166808`, materialized every 6 hours). If it is ever missing or failing, prior-day reads fail closed as `insufficient_history`. |
| **Production schema** | Applied by the user ("production branch has schema already"). |

## September 24, 2026: Slack posting test

User: **"you may test posting. the channel is still in beta"**. This authorized the one-off Slack adapter test only, which passed ([verification](../monitor/README.md#slack-bot-verification)); the service then ran in shadow before the September 28 go-live. Production enablement and redeploy are user-reported; Neon verifies the first live tick at 14:40 PT ([provenance](../monitor/README.md#go-live-steps)).

## September 24, 2026: step 3 ownership and credentials

| Decision | Detail |
|---|---|
| **Changes go through GitLab MRs** | "from now on, we will create MRs." Changes go through GitLab MRs targeting `main` in `beauty-co/cvr-alert`; merging needed the user's request in the current conversation until the [October 5 decision](#october-5-2026-merge-ready-mrs-without-a-fresh-request) superseded that clause. The agent's workflow convention is a separate git worktree and a `<type>/<kebab-slug>` branch for each change. Creating the branch, pushing it and opening/updating its MR are part of that workflow. |
| **The user sets up step 3's accounts and secrets** | "I will take care of points 2 - 7": the PostHog key, Shopify Dev Dashboard app, Slack bot, Neon attachment, watchdog provider, and entering the secrets into Vercel. |
| **Service credentials are separate from agent MCP connections** | The user asked whether the Vercel service needs API connections isolated from agentic workflows; the agent confirmed. The service never uses the claude.ai/Codex MCP connectors, which act as the user with write access. It uses its own least-privilege credentials: production credentials in Vercel environment variables, local-run secrets in Bitwarden Secrets Manager (BWS), never in the repository. Local runs use the Neon `dev` branch URL, never production. Agents keep using MCP for analysis. |
| **Vercel project created** | The user authorized "run step 1 only": `vercel link` created project `cvr-alert` under the Beauty Co. team (Pro). Current state is in the [rollout status](plan.md#rollout). |

## September 24, 2026: step 2 review

User, on the agent's step 2 review items: **"for point 1 go with your recommendation."**

| Decision | Detail |
|---|---|
| **Step 2 implementation choices adopted** | The implementation choices in the step 2 table below are adopted as built. They add no thresholds and don't redefine the metric. |
| **Invalid order IDs at runtime: no new rule** | Capture is `unavailable` only when the order read or purchase-event read fails or is incomplete. Invalid purchase IDs lower matched capture. The original rule, superseded by the September 30 capture amendment above, fired below 70% (P1 with ≥20 qualifying orders in 3h, P2 with 10–19). Reason: an ID defect at meaningful volume already alerts (the Sep 15 defect gave 46.9% capture). Under that original rule, below 10 orders in 3h capture could not fire; in the replay that happened in 15 of 552 hourly checks, and only 2 of them (Sep 3 4:05am, Sep 22 3:05am) had the 300 people a CVR check needs. There a defect could surface as a CVR-low alert instead of a measurement alert, and that message's orders-vs-purchase-events line still exposes it. Revisit if observation shows a defect slipping through. The replay keeps its documented pre-Sep 15 `unavailable` assumption for history. |

## September 24, 2026: step 2 go-ahead

User: **"proceed with step 2"**. Build the service for Vercel + Neon, runnable locally, with mocked zero orders and delivery failures. Done when dry-runs pass. **Python** is selected; the user did not choose TypeScript. This authorizes the local build. Service API calls, Slack posts, hosting, storing secrets, and merging require further authorization (merging is now covered by the [October 5 decision](#october-5-2026-merge-ready-mrs-without-a-fresh-request)). Routine commits follow AGENTS.md. Real orders remain prohibited.

The choices below are the agent's, made within step 2 scope, and were adopted in the step 2 review above. They add no thresholds and don't redefine the metric.

| Area | Implementation choice (adopted) |
|---|---|
| Coordinator | One five-minute Vercel cron, `api/cron/tick.py` exposing `handler(BaseHTTPRequestHandler)`, calling `monitor.runner.run(now)`. Internal Pacific H:05 checks, H=1…23; no 00:05 check. Measurement gates CVR. Reject missing/wrong cron authorization. |
| Concurrency | Database-clock lease row plus checkpoint version compare-and-set. No session advisory locks. State/checkpoint/intents commit atomically; network outside transactions. |
| Catch-up | Last six missed hourly checks at scheduled event/ingestion and order-creation cutoffs; older checks explicitly missing. Five-minute detectors evaluate only current windows; missed ticks reset recovery. Actual poll timestamps remain actual. |
| Late notifications | More than two hours old at evaluation or at delivery: thread with late label when a parent exists; otherwise no top-level post. A fresh continuing breach can establish the parent. Unposted late intents expire after 24h. |
| Orders/numerator | Admin GraphQL version 2026-07, `read_orders` and `read_products` (for `lineItems.product.legacyResourceId`), day-start minus 3h through cutoff; paginate orders and line items. Five-minute reads cover the trailing 3h. Shared Eye Gel qualification, unclassified excluded/reported, validated order tuples inlined into one distinct-person HogQL query. Prior-day history reads the `shopify.orders` warehouse with the replay's CTE (including the Sep 21 controlled-test exclusion), as the metric contract requires. |
| Runtime capture | Unavailable only for failed/incomplete order or purchase-event reads. Invalid IDs use the capture rule; no separate defect threshold (capture parameters amended September 30 above). |
| Slack | Bot Web API, metadata dedupe key, history reconciliation before ambiguous retries, parent-before-reply with persisted timestamps. Parent eyes/white-check-mark reaction suppresses repeated updates of a detector kind, never escalation/recovery. Routing, labels and P1 mentions follow the current go-live decision above. |
| Posting gate | `MONITOR_MODE=live` reads real sources; Slack additionally needs `MONITOR_POSTING_ENABLED=true`, otherwise it is a shadow run recording notifications in the dry table only. Any other mode returns 503 `disabled`; fixtures never run on a host. |
| Watchdog | Success ping after committed evaluation, separate fail signal after at least three failed delivery attempts spanning at least 15 minutes. External provider owns its delivery path; local simulation only in step 2. |
| Storage/core | Lazy psycopg v3 Postgres adapter plus SQLite and shared SQL schema. Versioned JSON preserves timezone/fold. Shared pure logic in monitor/core, imported by replay; immutable replay SQL. Baseline cache and adopted midnight/bootstrap/Monday calibration. |
| Messages | Plan notification fields, observed/likely/confirmed separation, owner and first check, cart-activity proxy and availability-check wording; no unsupported sales/spend claims. |
| Verification | Network-blocked full runner/store/outbox/formatter dry-runs and mocked API tests; no system packages. Optional local Postgres test skips with a reason if unavailable. Hosting and bot setup are complete; watchdog setup and step 4 were later skipped by the September 28 decision; the watchdog was restored by the October 16 decision. |

Operational details and remaining integration prerequisites are in [monitor/README.md](../monitor/README.md).

## September 24, 2026: hosting

| Decision | Detail |
|---|---|
| **Host: Vercel (Pro) with Neon Postgres** | "I would like to use Vercel." "we have pro plan and neon." Vercel Cron runs the 5-minute and hourly :05 checks (Pro invokes within the scheduled minute; Hobby would allow only daily runs). Neon Postgres, attached through the Vercel Marketplace, holds checkpoints, incident state, delivery retries and calibration. |
| **Consequences from Vercel's cron docs** | Delivery is best effort, with no retries, and a run can be missed or repeated. Each run reconciles everything since the last successful run, takes a Postgres lock so runs don't overlap, and deduplicates Slack posts by incident. An Instant Rollback doesn't update cron jobs. |
| **Watchdog stays off Vercel** | Follows from "independent watchdog": a Vercel cron outage must not silence it. Skipped by the September 28 go-live decision; restored off-Vercel on Cloudflare Workers by the [October 16 decision](#october-16-2026-an-external-watchdog-on-cloudflare-workers). |
| **Language** | Python (agent recommendation; the user can still choose TypeScript before step 2 starts). Reuses the replay's tested detectors and incident grouping on Vercel's Python runtime. |
| **Step 2** | Still not started; waits for the user's go-ahead. |

## September 24, 2026 (later): step 1 acceptance and settings

The user accepted the agent's recommendations: "record them but dont start" (step 2 is **not** started).

| Decision | Detail |
|---|---|
| **Sep 22 historical acceptance** | Accepted on the any-purchase comparison run and the strict six-day counterfactual, which both open a CVR incident at Sep 22 13:05 with the traffic cause attached (numerators differ by ≤2 buyers per check). Strict Eye Gel acceptance was assigned **going forward** to step 4, not historically; that observation acceptance was later skipped by the September 28 go-live decision. Sep 22 can never have 7 prior Eye Gel days. |
| **Startup calibration bootstrap** | Adopted: calibration starts at the first midnight with ≥20 eligible past raw z-scores, before the first qualifying Monday freeze, and holds until the next Monday. Also applies after restarts or baseline resets. |
| **Measurement values** | Adopted as observation starting values: linkage <70% with ≥10 matched buyers over 3h; source/read stale if failed, incomplete or >10 min old; ingestion lag stale if the median of trailing-15-minute deliveries is >10 min (needs ≥5 deliveries per source, otherwise "latency unavailable", not failure); recovery after 3 consecutive healthy 5-minute checks; persistent delivery failure = ≥3 failed attempts over ≥15 min; thread updates on changed reasons/direction or CVR \|z\| worsening by ≥1. |
| **Capture severity** | Original September 24 rule, superseded by the September 30 amendment above: capture <70% is **P1 only with ≥20 qualifying orders in 3h**; with 10–19 orders it is P2. Capture unavailable (for example, invalid order IDs) and unavailable or lagging sources stay P1. Linkage and pageview loss are P2. |
| **Pageview-loss minimum** | Raised to **≥200 expected pageviews per 30 minutes** (proposal was 100). Ratio ≤15% unchanged. |
| **Standalone traffic collapses** | Kept as P2 at go-live under the September 28 all-detectors decision. Any later change requires a user decision. |
| **P1 mentions** | Technical contact mentions follow the September 30 decision above; messages post to `#performance-alerts` (`C0EXAMPLE01`) only, under the September 30 copy decision above. |
| **Legacy PostHog alert** | Superseded by the [September 30 retirement decision](#september-30-2026-retire-the-legacy-posthog-cvr-alert): disabled on the user's call. The earlier decision was to keep it running through go-live. |
| **DST fold matching** | Not decided. It doesn't affect the extracted dates; the replay's proposed rule stays proposed. |

## September 24, 2026

| Decision | Detail |
|---|---|
| **The plan in [plan.md](plan.md) is the plan going forward** | "Document all of this. agents should know that this is the plan moving forward." Earlier approaches were removed from the project (see [findings](findings.md#archive)). |
| **Original routing to `C0EXAMPLE01`** (`#performance-alerts`; amended September 28) | "All alerts will go to C0EXAMPLE01 for now." Covers P1, P2, measurement and watchdog alerts; temporarily amended September 28 for observation in `C0EXAMPLE04`, then restored by the production go-live decision above. Replaces the earlier `#cro-test` / Wren routing. P1 mentions follow the go-live decision above. |
| **Slack bot install** | "This will be done." Installed by the user for `C0EXAMPLE01`; see [verification](../monitor/README.md#slack-bot-verification. |
| **Hosting** (scheduler, storage, watchdog) | "This will be done after this plan is fulfilled." Provisioned after the replay and build steps; the service is built host-agnostic. |
| **Eye Gel orders only** | "Eye gel only for now." Qualifying orders (outage tripwire, capture) and the CVR numerator count only website orders containing one of the three funnel Eye Gel packs. Numerator history restarts Sep 16. |
| **Legacy PostHog retirement** (resolved) | The earlier open question is superseded by the [September 30 retirement decision](#september-30-2026-retire-the-legacy-posthog-cvr-alert); disabled on the user's call. |

## September 22, 2026 (still in force)

| Decision | Detail |
|---|---|
| **Pacific time** | America/Los_Angeles replaces the digest's America/Denver for this project. |
| **Four-page set (historical; superseded October 1 by five pages including `/eg41-redesign`)** | `/eg41-bof-gifts` added to the digest's three pages "for now" (revisitable). |
| **Exclude automated traffic** | "Proceed to exclude the bots and scanners and meta servers": rules A–C in the [metric contract](metric-contract.md#common-rules). |
| **Never exclude purchasers** | "If they actually made a purchase, we want to count it." |
| **Person-based counting** | Distinct `person_id`, same identity grouping as the digest's Query A. |

Earlier decisions for the superseded approaches (session denominators, journey CVR, Flow transport, staff-browsing policy for journeys) no longer apply.
