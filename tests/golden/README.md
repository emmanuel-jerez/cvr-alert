# Golden outputs

These files pin what the service persists, posts and sends today, so that a refactor that should change nothing can prove it. The `test_golden_*.py` modules capture each output again offline and compare it with these files byte for byte.

| File | What it pins |
|---|---|
| `dryruns.json` | `checkpoints`, `calibration_freezes`, `dry_notifications` and `run_log` rows, plus Slack text and blocks, for every case in `monitor.dryrun.NAMES` |
| `extra-store.json` | `aggregate_cache` rows written and read back through `LiveSource.historical`, and a live `notifications` outbox row with its delivery |
| `investigations.json` | Investigator admission, analysis and thread-reply delivery rows |
| `scripted/` | The scripted `sep22-meta-surge` answer, execution log and reply |
| `legacy-*.json`, `continued-*.json` | Checkpoints written by the commits before `4c613e5` and `cd488be`, and what today's runner does after loading them |
| `requests.json` | HogQL for every kind, Shopify token and GraphQL bodies, Slack JSON and form bodies, OpenAI Responses bodies, the system prompt, and the SQL text and schemas |
| `executed-sql.json` | Every distinct SQL statement that production code executes during the captures above, as SQLite runs it. Postgres-only SQL is pinned as source text in `requests.json`. |
| `watchdog.json` | The monitor's watchdog Slack text and blocks for 24 initial, late, update, escalation and recovery cases. The Cloudflare Worker's tests (`watchdog/formatting.test.js`) read the same file and must render it exactly |
| `diagnostics.json` | The exception class and message, diagnostic entry and log line for each malformed PostHog, Shopify and `current_read` input |

JSON database columns and Slack messages are stored as the exact strings the code produced, so key order and number formatting are pinned too. The tests compare the rest as JSON text without sorting keys, so a key-order change or an `int` that becomes a `float` also fails. `run_log` histories are about 22 MB, so they are pinned by a SHA-256 of the sorted rows plus the first, middle and last rows. All data is synthetic or aggregate. The IP ranges in the HogQL are Meta's public network prefixes, not visitor addresses.

Nothing is stripped from a capture. Two clocks are fixed instead: the investigator's `checked_at` and the tool-call `duration_ms`, the only values that varied between runs.

## When a golden test fails

The service's output changed. If the change wasn't intended, fix the code. If it was, regenerate and explain the changed outputs in the merge request:

```sh
/tmp/cvr-runtime/bin/python -B tests/regenerate_golden.py                  # everything
/tmp/cvr-runtime/bin/python -B tests/regenerate_golden.py --only requests  # or persistence, diagnostics, legacy, watchdog
```

Use a Python 3.12 venv outside the checkout with only `requirements.txt` installed, such as `/tmp/cvr-runtime` above. The system `python3` has extra packages that Vercel doesn't install. Regeneration captures every group twice and refuses to write if the two runs differ. The `legacy` group checks out the two historical commits in temporary worktrees under `/tmp` and removes them afterwards. Run it from a git checkout with full history.
