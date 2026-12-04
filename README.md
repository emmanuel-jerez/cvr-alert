# Beauty Co. Eye Gel conversion monitor

A small monitoring service that tells the team, the same day, when the Eye Gel funnel's conversion moves materially, whatever the cause. It also flags order outages and broken measurement. All runtime alerts use `#performance-alerts` (`C0EXAMPLE01`) in every environment, without an observation label. Routing is global; local and Preview must keep posting disabled. Only initial tracking, monitor read issue, watchdog and suspected order-outage alerts, plus investigator replies with technical follow-up, tag Emi (`<@U0EXAMPLE01>`). Loud posts (first posts of a suspected order outage, a P1 measurement alert or conversion LOW, plus escalations into P1 and conversion LOW joining an open traffic incident) also start their owner line with a renderer-added `<!here>` ([October 20 decision](docs/decisions.md#october-20-2026-short-routine-alerts-loud-real-problems)). Other CVR/traffic monitor alerts and all other thread replies mention nobody; every other mention, including `<!here>` in labels or model prose, is escaped. Messages post to `#performance-alerts` (`C0EXAMPLE01`) only. Preview and Production intentionally share the production Neon database.

**Status (October 1, 2026, through ~16:25 PT; Oct 2 Neon/Slack read ~08:51 PT, no Vercel re-read; Oct 16 watchdog rollout):** Steps 1–2 are complete; all 12 offline dry-runs pass. Step 3 is complete; its external watchdog, skipped Sep 28, has run since Oct 16 as the `cvr-watchdog` Cloudflare Worker, armed by Production pings at 16:16 PT ([evidence](evidence/watchdog-rollout-2026-10-16.json)); step 4 observation is skipped. All detectors operate in `#performance-alerts` (`C0EXAMPLE01`) under the September 30 mention rule, amended October 20 for `<!here>` on loud alerts. **Agent-verified:** Production on Oct 1 was `7e44290`, `dpl_5pRax1oWgw`, READY/PROMOTED since Oct 1 15:25 PT; Neon at 13:01 PT has `live:strict` version 844 / 12:55, with 528/528 ticks since Sep 29 17:00 and no gaps. Shadow remains version 886 / Sep 28 14:35. **Step 5: delivery and recovery verified:** the Sep 29 P1 recovered at 18:25:50 PT; both Sep 29–30 incidents and investigator replies are sent. CVR calibration bootstrapped Sep 30; no CVR alert has fired. Five-page/Wilson-upper results and retry/isolated-hold behavior are verified live. Authorized backfill plus background warm-up filled all 437 planned targets; CVR at 14:05–16:05 is `ok` with 14 baseline days. Background warm-up runtime is verified. **Oct 2 (Neon read ~08:51 PT):** 16 `ok` five-page hourly CVR checks since Oct 1 14:05 show no systematic residual bias (max |z| 1.71, none ≥3); PostHog 20 s timeouts stopped after Oct 1 17:30 (cause not established). P2 page-view-loss incident `strict-003` (initial 08:01:48 PT) exercised the new measurement copy and the live `monitor_rows` tool (`order_reconciliation` was not called) and was still open at 08:50; a user-posted thread follow-up, not independently verified, attributes the drop to Meta ad traffic. See [Oct 2 evidence](evidence/production-verification-2026-10-02.json). Step 6 is done: the legacy daily alert was disabled Sep 30 ~10:46 PT. See [Production verification](evidence/production-verification-2026-10-01.json).

- [Plan](docs/plan.md): rules, routing, rollout, acceptance tests (authoritative)
- [Metric contract](docs/metric-contract.md): exact definitions (observed three-hour CVR, Eye Gel qualifying orders, exclusions)
- [Decisions](docs/decisions.md): user decisions in force
- [Findings](docs/findings.md): verified facts, including the Sep 22 incident, why the original spec changed, the service inventory, and an evidence index
- [Service operations](monitor/README.md): local dry-runs, environment names, step 3 setup and remaining gaps
- [Agent guide](AGENTS.md): how to work in this project

Step 2 implementation choices were adopted in the user's step 2 review ("for point 1 go with your recommendation"). See [decisions](docs/decisions.md).

## At a glance

| Signal | Schedule | Fires when |
|---|---|---|
| CVR low or high | Hourly at :05 | 3-hour first-view cohort CVR is ≥30% off expected, \|z\| ≥ 3, ≥300 people |
| Traffic surge or collapse | Hourly at :05 | ≥2.5× or ≤0.4× the 7-day median for that hour; attached to CVR incidents, or posted alone for a 2-hour daytime collapse |
| Suspected order outage | Every 5 min | ≥20 Eye Gel cart adders and 0 qualifying Shopify orders in 60 minutes |
| Measurement failure | Every 5 min | Stale sources, capture upper90 bound below 75% (≥1 order; P1 with ≥20), linkage below 70%, or pageview loss (≥200 expected) |
| Monitor read issue | Every 5 min | The monitor's own reads keep failing: 30 minutes of PostHog timeouts/5xx, 10 minutes of other read errors, or two hourly CVR checks in a row skipped. No P label; only Emi is tagged |
| Monitor failure | Every 5 min, from a Cloudflare Worker | The monitor stopped checking for over 15 minutes, or it keeps failing to post to Slack. Live since Oct 16; see [watchdog operations](watchdog/README.md) |

## Tests

The additive [incident investigator](investigator/README.md) uses `gpt-6-astra` with medium reasoning to explain one incident from read-only aggregate tools. Its first build evaluates three historical cases from repository fixtures, with cited likely explanations, open questions and actions by owner. It changes no detector rules. Independent runtime wiring and gated thread replies are implemented; Production activation at Sep 29 12:27:12 PT is agent-verified. The first investigator thread reply was delivered at Sep 29 17:32 PT, verifying live execution and delivery after the 13:27 redeploy. Model/reasoning metadata (`gpt-6-astra`, medium) is verified by the Oct 2 `strict-003` investigation ([evidence](evidence/production-verification-2026-10-02.json)). See [investigator operations](investigator/README.md#production-operations).

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
python3 replay/replay.py
python3 -m monitor dry-run --all
python3 -m investigator packet --case sep22-meta-surge
python3 -m investigator run --case sep22-meta-surge --transport scripted
python3 -m investigator evaluate --transport codex
```

### Git hooks and verification

The project has no CI. Git hooks in `.githooks/` run the checks before a commit or push reaches GitLab. Install them once per clone; every worktree of the clone shares the setting:

```sh
python3 devtools/verify.py install-hooks          # sets core.hooksPath to .githooks
(cd watchdog && pnpm install --frozen-lockfile)   # fills the pnpm store the hooks install from offline
```

Each hook checks a temporary checkout of exactly the staged or pushed tree under `~/.cache/cvr-alert/verify/`, so unstaged edits can't hide a failure. Full runs build fresh `uv` venvs and delete them afterwards; `pre-commit` needs none.

| Hook | Checks | Time |
|---|---|---|
| `pre-commit`, `pre-merge-commit` | whitespace errors in the staged diff, ruff, `ignore_check`, the watchdog tests, clean tree | seconds |
| `commit-msg` | capitalized subject of at most 100 characters (`Merge `, `Revert "` and `Reapply "` subjects exempt), no trailing period, no Conventional Commit prefix, `WIP`, `fixup!`, `squash!` or `amend!`, blank second line | instant |
| `pre-push` | every gate in [AGENTS.md](AGENTS.md#gates-before-every-push); refuses pushes to `main` | about 7 minutes |

`pre-commit` and `pre-push` also run ruff, pinned in `requirements-dev.txt`, for bug patterns and forbidden imports; see [AGENTS.md](AGENTS.md#lint). Run `uvx ruff@<pin> --version` once so commits work offline.

The unit tests include store contracts on a throwaway local PostgreSQL, so the push gates need the PostgreSQL server binaries (`sudo apt install postgresql` on Ubuntu); without them the push fails rather than skipping those tests.

Run the full set by hand with `python3 devtools/verify.py` (working tree, including untracked files), `--tree <ref>` or `--merged-with origin/main`. Each check prints `PASS` or `FAIL`; a failure prints the command that reproduces it in the repo. Set `CVR_VERIFY_BASE=origin/<parent-branch>` for a branch stacked on another open MR.
