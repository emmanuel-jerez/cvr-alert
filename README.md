# Beauty Co. Eye Gel conversion monitor

## What this is

An automatic watchdog for the Eye Gel sales funnel. It checks the funnel every five minutes and posts to Slack the same day when something important changes.

**Key terms**

- **Funnel:** the six Eye Gel sales pages on `deals.beautyco.example` that visitors move through before buying.
- **CVR (conversion rate):** the share of visitors who buy.
- **Qualifying order:** a real (non-test, non-subscription-renewal) website order that includes one of the three Eye Gel packs.

## Why it exists

Before this project, a drop in sales could go unnoticed until a daily report the next day. Problems such as a broken checkout, a bad ad, or broken sales tracking cost money every hour they go unseen. This monitor spots them within minutes or hours, whatever the cause.

## What it produces

Messages in the `#performance-alerts` Slack channel:

- **Loud alerts** (marked "🚨 ACTION NEEDED" and pinging the channel) for real problems: conversion rate much lower than usual, a possible checkout outage, or a serious sales-tracking failure.
- **FYI alerts** (short, two lines, no ping) for things worth knowing: conversion rate unusually high, traffic surges or collapses, smaller tracking issues.
- **Technical notes** (🛠️) for the technical owner when the monitor itself has trouble.
- **A follow-up reply** in the alert's thread a few minutes later, written by an AI "investigator". It summarizes what probably happened, what is still unclear, and suggested next steps.

When a problem clears, the monitor replies in the same thread to say so.

## How it works

1. Every five minutes, a scheduled job reads recent numbers: page visits and purchases from PostHog (web analytics) and orders from Shopify.
2. It compares those numbers with what is normal for the same hour on recent days.
3. If the gap is too large to be random noise, it opens an "incident" and posts to Slack.
4. A separate job asks an AI model to look into each new alert using read-only data and posts its findings in the thread.
5. An outside watchdog, running on a different service, posts an alert if the monitor itself stops working.

## What it checks

| Alert | How often | When it fires (plain language) |
|---|---|---|
| Conversion rate low or high | Every hour | Conversion rate is at least 30% off what is normal for that hour, with enough visitors (300+) to be sure it isn't chance |
| Traffic surge or collapse | Every hour | Visitors are at least 2.5× or at most 0.4× the usual for that hour. Collapses post on their own if they last two daytime hours; otherwise traffic notes are added to a conversion alert |
| Possible checkout issue | Every 5 minutes | At least 20 people added Eye Gel to their cart in the last hour, but there were zero orders |
| Sales tracking problem | Every 5 minutes | The data the monitor relies on looks broken or late, for example orders that don't show up in web analytics, or page views far below normal |
| Monitor read issue | Every 5 minutes | The monitor keeps failing to read its data sources |
| Monitor stopped | Every 5 minutes, from the outside watchdog | The monitor hasn't checked in for 15 minutes, or keeps failing to post to Slack |

## Where to read more

- [Plan](docs/plan.md): the rules, routing and rollout (the official reference)
- [Metric contract](docs/metric-contract.md): exact definitions of every number
- [Decisions](docs/decisions.md): decisions in force, with dates
- [Findings](docs/findings.md): background facts, including why the original design changed

Each folder has its own README:

- [monitor/](monitor/README.md): the main monitoring service
- [investigator/](investigator/README.md): the AI follow-up replies
- [watchdog/](watchdog/README.md): the outside watchdog
- [replay/](replay/README.md): a test of the alert rules against past data
- [tests/golden/](tests/golden/README.md): saved outputs that protect against accidental changes

---

## For developers

### Project layout

| Path | Purpose |
|---|---|
| `monitor/` | Detection rules, scheduling, storage, Slack delivery and offline dry-runs |
| `investigator/` | AI follow-up: read-only tools, analysis, thread replies and offline evaluation |
| `watchdog/` | `cvr-watchdog`, the outside watchdog (Cloudflare Worker) |
| `replay/` | Offline replay of the rules on saved historical aggregates |
| `api/cron/tick.py`, `api/cron/investigate.py`, `vercel.json` | The two Vercel cron entry points (monitor every 5 minutes; investigator 2 minutes later) |
| `queries/` | Daily reconciliation SQL, including the Eye Gel order qualification |
| `config/`, `src/meta_prefixes.py` | Meta network prefix list used to exclude automated traffic |
| `tests/` | Offline tests; `tests/golden/` pins outputs |
| `devtools/` | Development-only checks used by the Git hooks; not deployed |
| `.githooks/` | Git hooks that run the checks |
| `docs/` | Plan, metric contract, decisions and findings |

Hosting: Vercel (Python functions and crons) with a Neon Postgres database. Preview and Production share the production database, so **local and Preview runs must keep Slack posting disabled**.

Agent rules for this project are in [AGENTS.md](AGENTS.md).

### Common commands

Run from the repository root. None of these need credentials or network.

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'   # offline tests
python3 -m monitor dry-run --all                          # service acceptance run, network blocked
python3 replay/replay.py                                  # replay (needs replay/data/, not included in this copy)
python3 -m investigator packet --case sep22-meta-surge
python3 -m investigator run --case sep22-meta-surge --transport scripted
python3 -m investigator evaluate --transport codex        # real model, fixture tools only
```

### Git hooks and verification

There is no CI. Git hooks in `.githooks/` run the checks before a commit or push. Install them once per clone:

```sh
python3 devtools/verify.py install-hooks          # sets core.hooksPath to .githooks
(cd watchdog && pnpm install --frozen-lockfile)   # fills the pnpm store the hooks use offline
```

Each hook checks a temporary checkout of exactly the staged or pushed tree, so unstaged edits can't hide a failure.

| Hook | Checks | Time |
|---|---|---|
| `pre-commit`, `pre-merge-commit` | Whitespace errors, ruff, `ignore_check`, watchdog tests, clean tree | Seconds |
| `commit-msg` | Capitalized subject of at most 100 characters, no trailing period, no Conventional Commit prefix, no `WIP`/`fixup!`/`squash!`/`amend!`, blank second line | Instant |
| `pre-push` | Every gate in [AGENTS.md](AGENTS.md#gates-before-every-push); refuses pushes to `main` | About 7 minutes |

- Ruff is pinned in `requirements-dev.txt`. Run `uvx ruff@<pin> --version` once so commits work offline.
- The push gates include store tests on a throwaway local PostgreSQL, so they need the PostgreSQL server binaries. Without them the push fails rather than skipping those tests.
- Run every gate by hand with `python3 devtools/verify.py` (working tree), `--tree <ref>`, or `--merged-with origin/main`. A failure prints the command that reproduces it.
- For a branch stacked on another open merge request, set `CVR_VERIFY_BASE=origin/<parent-branch>`.
