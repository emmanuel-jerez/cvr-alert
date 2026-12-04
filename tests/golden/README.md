# Golden outputs

## What this is

A set of saved "known good" outputs from the monitor: the Slack messages it posts, the data it saves, and the requests it sends to other services.

## Why it exists

When developers tidy up code, the monitor's behavior should not change. These files make that provable. Tests regenerate every output and compare it with the saved copy, character for character. Any difference, even a reordered field, fails the test.

## What it produces

Nothing anyone sees day to day. It is a safety net: a failing test tells a developer that a change altered what the monitor says or does.

## How it works

1. The saved files capture today's outputs from offline test runs, using synthetic or aggregate data only.
2. The tests run the same scenarios again.
3. They compare the new output with the saved file, byte for byte.
4. If a change is intended, a developer regenerates the files and explains the differences in the merge request.

---

## For developers

The `test_golden_*.py` modules capture each output again offline and compare it with these files.

| File | What it pins |
|---|---|
| `dryruns.json` | `checkpoints`, `calibration_freezes`, `dry_notifications` and `run_log` rows, plus Slack text and blocks, for every case in `monitor.dryrun.NAMES` |
| `extra-store.json` | `aggregate_cache` rows written and read back through `LiveSource.historical`, and a live `notifications` outbox row with its delivery |
| `investigations.json` | Investigator admission, analysis and thread-reply delivery rows |
| `scripted/` | The scripted `sep22-meta-surge` answer, execution log and reply |
| `legacy-*.json`, `continued-*.json` | Checkpoints written by the commits before `4c613e5` and `cd488be`, and what today's runner does after loading them |
| `requests.json` | HogQL for every kind, Shopify token and GraphQL bodies, Slack JSON and form bodies, OpenAI Responses bodies, the system prompt, and the SQL text and schemas |
| `executed-sql.json` | Every distinct SQL statement production code runs during these captures, as SQLite runs it. Postgres-only SQL is pinned as text in `requests.json` |
| `watchdog.json` | The monitor's watchdog Slack text and blocks for 24 cases. The Cloudflare Worker's tests (`watchdog/formatting.test.js`) read the same file and must render it exactly |
| `diagnostics.json` | The exception class and message, diagnostic entry and log line for each malformed PostHog, Shopify and `current_read` input |

- Database JSON columns and Slack messages are stored as the exact strings the code produced, so key order and number formatting are pinned. The rest is compared as JSON text without sorting keys, so an `int` that becomes a `float` also fails.
- `run_log` histories (about 22 MB) are pinned by a SHA-256 of the sorted rows plus the first, middle and last rows.
- Nothing is stripped. Two clocks are fixed instead: the investigator's `checked_at` and the tool-call `duration_ms`.
- All data is synthetic or aggregate. The IP ranges in the HogQL are Meta's public network prefixes, not visitor addresses.

### When a golden test fails

The service's output changed. If that wasn't intended, fix the code. If it was, regenerate and explain the changed outputs in the merge request:

```sh
/tmp/cvr-runtime/bin/python -B tests/regenerate_golden.py                  # everything
/tmp/cvr-runtime/bin/python -B tests/regenerate_golden.py --only requests  # or persistence, diagnostics, legacy, watchdog
```

- Use a Python 3.12 venv outside the checkout with only `requirements.txt` installed, such as `/tmp/cvr-runtime`. The system `python3` may have extra packages that Vercel doesn't install. Delete the venv when done.
- Regeneration captures every group twice and refuses to write if the runs differ.
- The `legacy` group checks out two historical commits in temporary worktrees under `/tmp` and removes them afterwards. Run it from a git checkout with full history.
