# Agent guide: Beauty Co. Eye Gel conversion monitor

## The plan is fixed; follow it

[`docs/plan.md`](docs/plan.md) is the only current plan (adopted September 24, 2026). Read it first. When documents disagree, this order wins:

1. `docs/plan.md`: what is being built, rules, routing, rollout, current step.
2. `docs/metric-contract.md`: exact definitions.
3. `docs/decisions.md`: user decisions and their wording.
4. `docs/findings.md`: verified facts, service inventory, evidence index.

**Current step (Oct 1, through ~16:25 PT; Oct 2 Neon/Slack read ~08:51 PT, no Vercel re-read; Oct 16 watchdog rollout):** Steps 1–2 are complete; all 12 offline dry-runs pass. Step 3 is complete; its external watchdog, skipped Sep 28, has run since Oct 16 as the `cvr-watchdog` Cloudflare Worker, armed by Production pings at 16:16 PT ([evidence](evidence/watchdog-rollout-2026-10-16.json)); step 4 observation is skipped. All detectors operate in `#performance-alerts` (`C0EXAMPLE01`) under the September 30 mention rule, amended October 20 for `<!here>` on loud alerts. **Agent-verified:** Production on Oct 1 was `7e44290`, `dpl_5pRax1oWgw`, READY/PROMOTED since Oct 1 15:25 PT; Neon at 13:01 PT has `live:strict` version 844 / 12:55, with 528/528 ticks since Sep 29 17:00 and no gaps. Shadow remains version 886 / Sep 28 14:35. **Step 5: delivery and recovery verified:** the Sep 29 P1 recovered at 18:25:50 PT; both Sep 29–30 incidents and investigator replies are sent. CVR calibration bootstrapped Sep 30; no CVR alert has fired. Five-page/Wilson-upper results and retry/isolated-hold behavior are verified live. Authorized backfill plus background warm-up filled all 437 planned targets; CVR at 14:05–16:05 is `ok` with 14 baseline days. Background warm-up runtime is verified. **Oct 2 (Neon read ~08:51 PT):** 16 `ok` five-page hourly CVR checks since Oct 1 14:05 show no systematic residual bias (max |z| 1.71, none ≥3); PostHog 20 s timeouts stopped after Oct 1 17:30 (cause not established). P2 page-view-loss incident `strict-003` (initial 08:01:48 PT) exercised the new measurement copy and the live `monitor_rows` tool (`order_reconciliation` was not called) and was still open at 08:50; a user-posted thread follow-up, not independently verified, attributes the drop to Meta ad traffic. See [Oct 2 evidence](evidence/production-verification-2026-10-02.json). Step 6 is done: the legacy daily alert was disabled Sep 30 ~10:46 PT. See [Production verification](evidence/production-verification-2026-10-01.json).

**Investigator (Sep 29):** Runtime wiring and thread replies are implemented and authorized. **Enabled: agent-verified** by the Sep 29 12:27:12 PT activation row on `dpl_8BVwFvDW…`, which requires all four gates to pass; values were not read. **Delivery-verified:** the first thread reply arrived at Sep 29 17:32 PT, after the 13:27 redeploy. The live reply verifies execution and delivery; model/reasoning metadata is verified by the Oct 2 `strict-003` transport metadata (`gpt-6-astra`, medium) ([evidence](evidence/production-verification-2026-10-02.json)). See [investigator operations](investigator/README.md#production-operations).

Step 2 implementation choices were adopted in the user's step 2 review ("for point 1 go with your recommendation"). See [decisions](docs/decisions.md).

## Don't reintroduce superseded approaches

The spec's *goals* stand. These mechanics were replaced for evidence-based reasons ([findings](docs/findings.md#why-the-original-spec-mechanics-changed)):
- Per-page CVR, session denominators, same-weekday-and-hour 4–8-week baselines, isolated one-hour windows.
- 24-hour journeys, original-entry attribution, a daily-only alert.
- A Shopify Flow order feed, PostHog native alerts, Slack incoming webhooks.
- Routing to `#cro-test` or DMing Wren. **All runtime alerts use `#performance-alerts` (`C0EXAMPLE01`) in every environment, without an observation label. Routing is global; local and Preview must keep posting disabled. Only initial tracking, monitor read issue, watchdog and suspected order-outage alerts, plus investigator replies with technical follow-up, tag Emi (`<@U0EXAMPLE01>`). Loud posts (first posts of a suspected order outage, a P1 measurement alert or conversion LOW, plus escalations into P1 and conversion LOW joining an open traffic incident) also start their owner line with a renderer-added `<!here>` ([October 20 decision](docs/decisions.md#october-20-2026-short-routine-alerts-loud-real-problems)). Other CVR/traffic monitor alerts and all other thread replies mention nobody; every other mention, including `<!here>` in labels or model prose, is escaped. Messages post to `#performance-alerts` (`C0EXAMPLE01`) only.**
- Any-purchase numerators. **Eye Gel orders only.**

Deferred work (listed in the plan) stays deferred unless the user asks for it.

## Authorization

- **Read-only is the default.** You may read PostHog (HogQL, aggregates only), Shopify, and Slack. You may also read Production data at any time with the read-only `neon-read-only` and `vercel-read-only` tools (user decision, 2026-10-06).
- **Needs explicit user authorization in the current conversation:**
  - Posting or replying in Slack, including test messages.
  - Creating, editing or deleting PostHog alerts, insights, dashboards or destinations.
  - Touching Shopify Flow, GTM (including the unpublished workspace 76 edit), orders or payments.
  - Installing apps, provisioning hosting, or storing secrets.
- **Never:** activate the inactive Flow draft, publish GTM, create purchases, or edit the marketer digest.
- **Secrets:** never write tokens or keys into this repo.
- **Investigator:** read tools remain read-only. The September 29 decision authorizes runtime replies only in incident threads in `#performance-alerts` (`C0EXAMPLE01`), with only renderer-added Emi tags for technical follow-up under the September 30 decision. All four gates are required: `MONITOR_MODE=live`, `VERCEL_ENV=production`, `MONITOR_POSTING_ENABLED=true`, `INVESTIGATOR_POSTING_ENABLED=true`. Implemented; enabled at Sep 29 12:27:12 PT (agent-verified activation); delivery verified by the first real incident thread reply at Sep 29 17:32 PT after the 13:27 redeploy. Test posts and other writes still require explicit authorization. Respect any narrower session instruction.
- **Watchdog:** deploying `cvr-watchdog`, changing its secrets or `POSTING_ENABLED`, and posting through its `/test` endpoint need explicit authorization. The October 16 decision authorized the initial rollout and one test alert.
- **Personal data:** don't export IPs, emails or person-level rows into files. Evidence holds aggregates only.

## Git workflow

- Every change goes on its own branch (`<type>/<kebab-slug>`, e.g. `fix/`, `feat/`, `docs/`, `chore/`) in a separate git worktree and is published as a GitLab merge request targeting `main` in `beauty-co/cvr-alert`. Don't commit directly to `main`.
- Creating the branch, pushing it, opening/updating its MR and merging it are part of this workflow. An MR is merged once it is ready (its gates pass and its review is done) unless the user has stopped it or denied merging in advance, in the conversation or in the MR itself. User decision, 2026-10-05: "mr's are mergeable when ready unless explicitly stopped or pre-emtively denied."
- After a merge: every merge to `main` auto-deploys to Production. The agent that merged tells the user right away. The merging agent checks the next three or four five-minute ticks with the read-only Neon tool and confirms the Production deployment is READY with `vercel-read-only` (standing approval, 2026-10-06): `run_log` has continuous ticks with no new `failed` or `missing_data` from code errors, the outbox drains, the `hourly_warmup` summary looks normal, and there are no new error logs. The `hourly_warmup` summary and error logs are Vercel runtime logs, which `vercel-read-only` can't read; check them in the Vercel dashboard or ask the user. If anything is off, revert the MR.
- Deploy-affecting MRs (changes to `requirements.txt`, `.python-version`, `vercel.json` or `.vercelignore`) merge alone, so a regression is attributable: merge no other MR after one until its post-merge check passes or the user clears it.
- Existing unmerged branches (for example `replay-adopted-settings`) stay as they are until the user asks to merge them.

## Gates before every push

There is no CI. The Git hooks in `.githooks/` run the gates, through `devtools/verify.py`, on the exact tree being committed or pushed. A failing gate blocks the commit or push. README's [Git hooks and verification](README.md#git-hooks-and-verification) describes what each hook checks.

- **Install the hooks once per clone.** Run `python3 devtools/verify.py install-hooks` from the top level of a checkout on a branch that has `.githooks/` (it fails anywhere else); worktrees of the clone share it. If `git config core.hooksPath` doesn't print `.githooks`, run it again. Run `(cd watchdog && pnpm install --frozen-lockfile)` in the clone before the first commit, so the hooks can install the Worker's packages offline.
- **Never bypass a hook.** Don't use `git commit --no-verify` or `-n`, `git push --no-verify`, or a `core.hooksPath` override. When a hook fails, fix the cause and run the commit or push again. `pre-push` refuses any update to `main`; set `ALLOW_PUSH_TO_MAIN=1` only when the user explicitly asks for a direct push. In Claude Code, `.claude/settings.json` runs guards (the machine's `~/.claude/hooks/git-guard.mjs` when it exists, and the project's `.claude/hooks/hook-bypass-guard.ts`) that refuse the common bypass forms and any mention of `ALLOW_PUSH_TO_MAIN`, so the user runs such a push themselves. The guards are a backstop: a form they miss is still forbidden. They also refuse a command that only mentions a guarded flag, such as in a `-m` message; write the message to a file and use `git commit -F <file>`.
- **Stage everything a commit needs.** The hooks check only the staged or pushed tree, never the working copy, because unstaged files can hide a failure the commit would ship. A file you created but didn't `git add` fails the commit.
- **`pre-commit` is quick; `pre-push` runs every gate.** `pre-commit` checks whitespace, ruff, `ignore_check`, the watchdog tests and a clean tree in seconds. `pre-push` runs the full block below, about 7 minutes, on each pushed tree. Run `git push` in the background: it can come close to a 10-minute tool timeout. Run `python3 devtools/verify.py` first to see every failure at once, including untracked files.
- **Commit messages:** a capitalized, imperative subject of at most 100 characters (`Merge `, `Revert "` and `Reapply "` subjects are exempt from the length limit, so a revert is never blocked), with no trailing period, Conventional Commit prefix, `WIP`, or `fixup!`, `squash!` or `amend!`. Leave a blank line before the body. To change the last commit, use `git commit --amend`.
- **Record the evidence in the MR description.** Quote the final `PASS Verified pre-push ...` line from the push of the MR's current tip, plus the advisory `NOTE` lines (typing_noop, mypy count). Replace them after every push.

Rebase onto `origin/main` before the final push whenever `main` has moved since the branch was created, so the gates check what `main` will contain after the merge. Rebasing a pushed branch needs a force-push. Force-push your own rebased MR branch without asking, always with a lease on the commit you last pushed: `git push --force-with-lease=<branch>:<last-pushed-sha> origin <branch>` (user decision, 2026-10-21). The lease refuses the push if anyone else updated the branch since; never use plain `--force` or a bare `--force-with-lease`, which a background fetch can make pass anyway. If the lease refuses, stop and look at what changed instead of overwriting it. Branches you didn't create (for example `replay-adopted-settings`) still wait for the user. The pre-push gates run on a force-push as on any push. `python3 devtools/verify.py --merged-with origin/main` checks the merge result without rebasing, as a preview; it doesn't replace the rebase, because MRs land on `main` without a merge commit.

For a branch stacked on another open MR, set `CVR_VERIFY_BASE=origin/<parent-branch>` for commits and pushes until the parent merges. Otherwise verify compares `ignore_check` and `typing_noop` against the merge base of the verified commit with `origin/main`, or against the `--merged-with` ref itself, whose changes the merged tree already contains. A base taken from `HEAD` instead of the verified commit would charge `main`'s new ignores to the branch.

The hooks run only in worktrees whose branch contains `.githooks/`: `core.hooksPath` is relative, so a worktree on a branch older than the hooks runs none. Verify such a branch with `python3 devtools/verify.py` before pushing it, or rebase it.

**Keep credentials out of the checks.** verify strips Git's hook variables (`GIT_*`) and every variable that looks like a credential or a secret-bearing URL (database URLs, `*_URL`, tokens, secrets, passwords, keys) from the commands it runs in the snapshot. The checks are offline, so they need none; a leaked `GIT_INDEX_FILE` would point a test's own Git commands at the real repository, and a leaked database URL could let a test reach a real database. Package-index settings (`UV_INDEX_URL`, `PIP_INDEX_URL` and similar) are kept so installs still use a configured mirror, and any variable whose value holds a URL with a username or password is stripped, whatever its name. Extend the filter rather than passing a secret through.

The block below is what `pre-push` and `devtools/verify.py` run, in a temporary checkout with fresh venvs (`rt` runtime, `tc` checkers) that are deleted afterwards. verify also fetches `origin/main` first, with your own environment (minus Git's repository-location variables), a 60-second limit and no printed output (best-effort; a `NOTE` says when it couldn't), installs both venvs with `--upgrade`, and installs the Worker's packages with `--offline` from the local pnpm store. The fresh installs matter: `requirements.txt` is mostly unpinned (msgspec is pinned), so a reused venv can drift from what Vercel installs. Use the block to reproduce a single check by hand; a failing check also prints its own command.

```sh
rt=/tmp/cvr-runtime tc=/tmp/cvr-typecheck                                   # use task-specific paths when agents run concurrently
[ -x "$rt/bin/python" ] || uv venv "$rt" --python 3.12
[ -x "$tc/bin/python" ] || uv venv "$tc" --python 3.12
uv pip install --upgrade --python "$rt/bin/python" -r requirements.txt     # runtime-only, latest releases, like Vercel's install
uv pip install --python "$tc/bin/python" -r requirements-dev.txt
git fetch origin main
base="$(git merge-base origin/main HEAD)"
"$rt/bin/python" -B -m unittest discover -s tests -p 'test_*.py'            # all pass, including the goldens
test -z "$(git status --porcelain)"
"$rt/bin/python" -m monitor dry-run --all                                   # 12/12 scenarios pass
test -z "$(git status --porcelain)"
"$rt/bin/python" replay/replay.py && git diff --exit-code -- replay evidence
test -z "$(git status --porcelain)"
uvx ruff@"$(sed -n 's/^ruff==//p' requirements-dev.txt)" check --ignore-noqa --no-cache   # correctness lint and import layering
"$tc/bin/basedpyright" --pythonpath "$tc/bin/python"                        # 0 errors, 0 warnings (no baseline)
python3 devtools/ignore_check.py --base "$base"                              # every pyright ignore has a rule and a reason; the count doesn't grow
python3 devtools/typing_noop.py --base "$base"                              # must pass for annotation-only MRs; report it otherwise
"$tc/bin/mypy" --python-executable "$tc/bin/python"                         # advisory: report the count, never blocks
(cd watchdog && pnpm install --frozen-lockfile && node --test)              # Worker tests, including copy parity with the monitor
test -z "$(git status --porcelain)"
```

## Type safety

The code is strictly typed: basedpyright with the `all` rule set reports 0 errors and 0 warnings, tests included, with no baseline. The strict-typing migration that got it there finished on 2026-10-06; its plan document was retired then, and the user decisions it relied on are in `docs/decisions.md`.

- **Gate.** basedpyright `all` is the only blocking checker; mypy is advisory (report its count, never block). Always pass `--pythonpath` to the checker venv's Python: basedpyright doesn't use the venv it's installed in, and without psycopg the results change. Keep the checkers out of the runtime venv.
- **No relaxation.** Never add rule overrides, warning downgrades or a baseline. The only allowed suppression is `# pyright: ignore[rule]  <one-line reason>` in an approved category (below). Never `# type: ignore`. `devtools/ignore_check.py` enforces the format, rejects any other `# pyright:` or `# mypy:` directive, and fails on any net increase in the number of ignores (it has no override). So a new ignore, even in an approved category, needs the user's approval; otherwise fix the error or remove an ignore it replaces.
- **Preserve behavior.** Typing changes don't change outputs, persisted JSON (key order, int vs float), Slack text and blocks, outgoing queries or read diagnostics. A golden diff is a failure unless the MR exists to make that change and says so.
- **Exact exceptions.** Keep the exception class and message on every read path, including natural `KeyError`/`TypeError`/`ValueError`. `READ_ERRORS` and `DETAIL_CODES` (`monitor/http.py`) classify read failures by class and message. Never introduce a new exception type or subclass on a read path. Never use `assert` for runtime narrowing (`AssertionError` would fail the whole tick). Never replace `type(x) is int` checks with `isinstance` (that accepts `bool`).
- **Records stay dicts.** Persisted and rendered records are `TypedDict`s, not dataclasses. `Stateful` attributes that old checkpoints lack are class-level annotated defaults, never set in `__init__`.
- **Python 3.12 `typing` only.** Allowed: `TypedDict`, `NotRequired`, `Required`, `Protocol`, `Literal`, `override`, `Self`, `TypeGuard`, `assert_never`, `overload`, `LiteralString`, `Final`, `Unpack`, `Concatenate`, PEP 695 type parameters and `type` aliases. Not allowed: `typing_extensions`, `ReadOnly`, `TypeIs`. Don't add `from __future__ import annotations`: Python 3.12 evaluates annotations eagerly and msgspec resolves them at runtime.
- **Imports.** Import names used only in annotations from other project modules under `if TYPE_CHECKING:` and quote them (`"Store"`); `typing_noop.py` flags an unquoted `TYPE_CHECKING`-only name. Import types that msgspec decodes normally. Don't add import cycles. Runtime code must not import `replay`, `tests` or `evidence` (the bundle test enforces it); shared runtime types live in `monitor/` or `investigator/`; `replay/` stays stdlib-only and doesn't import msgspec.
- **Casts and validation.** `typing.cast` only in the decode module (`monitor/decode.py`) and at the database-row boundary, including checkpoint decoding in `monitor/core/state.py` (`decode`, `Stateful.from_state`), each with a reason, for column types only. msgspec (pinned in `requirements.txt`) validates at external boundaries only, into `TypedDict`s, never `msgspec.Struct` for persisted or rendered data. msgspec drops unknown keys, so where a value is stored, forwarded or rendered, validate and keep the original `json.loads` value. Map `ValidationError`/`DecodeError` to whatever that input raised before (same class and message); where that can't be matched exactly, keep the hand-written check, and ask the user before accepting any stricter msgspec behavior. Caveats: a `float` field turns `2` into `2.0` (use `int | float` where int-ness matters), msgspec rejects NaN and booleans as numbers, a union may hold only one `TypedDict`, and the recursive `JSON` alias can't be decoded directly. Use typed exceptions, `TypedDict` unions with `match`/`assert_never`, and `Protocol` ports.
- **Don't touch** detector thresholds, routing, mentions, Slack copy, SQL semantics, HogQL text, or `vercel.json` in typing work. Don't add a `pyproject.toml`: Vercel would use it instead of `requirements.txt` as the install manifest.
- **Honest types.** Never read a typed record or object through a wider type, alias, `getattr` or helper to make an error disappear, and never add a branch only the checker needs. Never delete a runtime check to satisfy the checker; type its input honestly (usually `object` at a boundary). A missing optional key may be checked explicitly with `raise KeyError(key)` directly before the read, only on a dict built in-process.
- **Annotation-only vs logic.** Keep them in separate MRs. `devtools/typing_noop.py --base <ref>` proves a change is annotation-only; a logic MR pins the behavior it touches with a parity test written before the change.

Approved `# pyright: ignore` categories, each with its reason pattern. The user chose the known-contract-mismatch category; the scopes of the other five are the agent's, under the user's 2026-10-06 instruction to "proceed with your own judgement" (`docs/decisions.md`):

- **Unchecked value at a boundary:** external or stored JSON, a database row value, or an optional source attribute read with `getattr` reaches a typed parameter, and narrowing it would change which malformed inputs fail or how. "unchecked <source> value; <consumer> keeps its native failure".
- **Optional key without a safe guard:** a `NotRequired` read, or a key only some variants define, that can't be guarded safely (unchecked container, dynamic key, short-circuit, comprehension, display, several reads in one statement). "missing <key> keeps its native KeyError (or TypeError on a non-dict) here".
- **Natural CPython failure on an optional value:** `None` in arithmetic, comparison, iteration, attribute access or a call, whose error text is CPython's; or a correlated optional that an earlier check already rules out. "<value> may be None; the native error is the contract" or "<value> is never None here because <check>".
- **Structural:** a constructor that must not run migration DDL, an intentionally mutable public constant, a dynamic replay projection that keeps extension keys, or a checker limitation (for example `int ** int` typed `Any`, or narrowing that would need `TypeIs`).
- **Trusted static SQL file:** `schema.sql` executed as a `str` where the driver asks for `LiteralString`. "schema.sql is a trusted file shipped with the code".
- **Known contract mismatch:** only the warm-up/live-source store capability and the runner checkpoint against `CommitState`, which no behavior-preserving design fixed (parked redesign: !138). "known <name> contract mismatch; see !138".

## Lint

ruff checks for bugs, not style. `ruff.toml` selects only rules that catch real defects (syntax, undefined names, pylint errors, bugbear and a few pylint warnings) and bans the imports this guide forbids: runtime packages (`monitor/`, `investigator/`, `api/`, `src/`) can't import `replay`, `tests` or `evidence`, and `replay/ruff.toml` keeps `replay/` free of `msgspec` and `psycopg` (it replaces the parent ban list, so `replay/` may read `tests` and `evidence` data). The version is pinned in `requirements-dev.txt` as an exact `ruff==X.Y.Z` line; verify runs that pin through `uvx`. Run `uvx ruff@<pin> --version` once per machine so `pre-commit` works offline.

- **Config lives in `ruff.toml`.** Never a `pyproject.toml`: Vercel would use it instead of `requirements.txt` as the install manifest.
- **No formatter.** The code is deliberately dense; `ruff format` would rewrite every file and bury real changes.
- **`monitor/dryrun.py` is exempt from every import ban.** ruff can't exempt one banned module per file, so its exception covers `tests` and `evidence` too. The only allowed use is the lazy `replay` history import in the offline dry-run command, which the cron entry points never reach; the bundle test still guards the deployed path.
- **`# noqa` does nothing.** verify runs ruff with `--ignore-noqa`. The only exceptions are `per-file-ignores` entries in `ruff.toml`, each with a one-line reason, or a rule added to the global `ignore` list with a reason when all its hits are false positives (as for B023: this code builds loop-local callbacks that run inside the same iteration).
- **Adopting a rule doesn't change behavior.** When a new rule finds existing code, fix it in the same MR only if the fix can't change outputs, exception text, persisted data or goldens. Otherwise add a reasoned exception and fix the finding in its own logic MR with a parity test, as for typing work.

## Database tests

`tests/test_postgres_store.py` runs one store contract suite against `SQLiteStore` and a real PostgreSQL, for both the monitor store and the investigator store. `devtools/postgres_support.py` starts a throwaway server for it.

- **Test SQL on a real Postgres.** Don't prove Postgres SQL on SQLite: `tests/test_investigator_sql_parity.py` rewrites `clock_timestamp()` and strips `FOR UPDATE SKIP LOCKED` to run on SQLite, which removes exactly the parts Production depends on, so it pins SQL text, not Postgres behavior. Add a store or claim test to the contract suite, so it runs on both backends.
- **A skipped Postgres test fails the push.** The suite skips when no PostgreSQL binaries or no psycopg are found, so a plain local run still works. verify sets `CVR_REQUIRE_POSTGRES=1` for the unit tests, which turns that skip into a failure. Install the server binaries (`postgresql` from apt on Ubuntu); the harness finds them on `PATH`, through `pg_config`, or in `/usr/lib/postgresql/*/bin`, and never uses a running system server.
- **Keep the server disposable.** Each test class gets its own cluster in a temporary directory, listening only on a Unix socket there (`listen_addresses=''`), with `fsync`, `synchronous_commit` and `full_page_writes` off; each test gets its own database. Register the cleanup (stop the server, then delete the directory) before any step that can fail, so a failed setup leaves no server behind. The server runs as a direct child in the test's process group (its helper processes exit once it dies), and verify points `TMPDIR` at a directory it deletes together with its snapshot, so even an interrupted push, whose checks verify kills with SIGKILL before any cleanup can run, leaves no server or directory: `pg_ctl start` would detach the server into its own session and outlive the kill. If shutdown fails, the harness keeps the data directory and reports it rather than deleting files under a running server. Under verify that directory goes with the snapshot anyway, so there a failed shutdown shows up as a leftover `postgres` process rather than files. Give a blocked statement a `lock_timeout` so a regression fails instead of hanging, and keep it longer than any poll that waits for that block.
- **Keep the socket path short.** PostgreSQL puts its Unix socket in the cluster directory, and a socket path holds at most 107 bytes on Linux and 103 on macOS. verify's `TMPDIR` is therefore a short directory directly under `/tmp` (`cvr-v-*`, owned and swept like its snapshots, except that a leftover verify can't remove, such as another user's, is skipped rather than failing the run), not one inside its snapshot under `~/.cache`: the nested path reached 106 bytes with a short home directory and exceeded the macOS limit under `/Users/emmanuel`, failing every push with an opaque error. The harness checks the length before `initdb` and fails with the path and the limit; its test covers exactly the limit and one byte over, with multi-byte characters, so neither an off-by-one nor counting characters instead of bytes passes. Tests of verify's sweep patch `SHARED_TEMPORARY` to a private directory: a verify run in another worktree sweeps the real `/tmp` and would remove their fixtures. Don't nest clusters deeper or move verify's `TMPDIR` back into the cache. When a test starts a child process, keep its stderr in the failure message, so a setup failure says why.
- **Prove what the test's name claims.** A test that says two connections are serialized, or that only one claim wins, must force the overlap: hold the row lock from one connection while the other tries, with a short `lock_timeout`. Two calls that merely happen not to overlap also pass. Prove a rollback with an action that only succeeds afterwards, never with "the row is absent from another connection", which uncommitted rows already satisfy.
- **Local Postgres is 16; Neon is 18.6 behind PgBouncer.** The suite can't cover Neon's version or the pooled connection's transaction mode (which is why `PostgresStore` turns off prepared statements). The repository names no pre-merge check against Neon; the post-merge `run_log` and outbox checks in "Git workflow" are the first run on the hosted database.
- **Two known gaps are pinned as expected failures.** `Store.sql` turns every `?` into a placeholder, including one inside a quoted string, and leaves a literal `%` unescaped for psycopg. No current SQL contains either; fix `Store.sql` before adding SQL that does, and remove the `expectedFailure`.

## HogQL queries

- **Bound every events scan.** Every HogQL scan of `events`, including subqueries and `IN (SELECT …)` filters, needs both a lower and an upper `timestamp` bound, written as UTC second-precision literals (`toDateTime('YYYY-MM-DD HH:MM:SS')`). PostHog's events table is sorted by date first, so a scan without a lower bound reads the whole history. The investigator's `new_vs_returning` breakdown did that and hit PostHog's 20-second timeout until it got a 30-day bound. Literal bounds also avoid PostHog's computed-bound decimal overflow (code 407). `tests/test_timestamp_bounds.py` enforces this for every investigator live query; extend it when you add one.
- **Several windows in one query need a range union.** When one scan covers separate windows (for example the current hours plus the same hours a day and a week earlier), add a timestamp-only `OR` of those exact ranges next to the outer bounds. A single outer interval, or window conditions applied only after an `ARRAY JOIN`, makes PostHog read every day between the windows.
- **Fold rare URL-derived labels inside the query.** A label taken from a URL path or other visitor-supplied text leaves PostHog only if it passes a shape allowlist and at least 5 people share it within one window (never sum comparison windows to reach the threshold); group everything else under a fixed label. Shape checks alone let slug-like per-visitor tokens through (lowercase base36, hyphenated IDs), and `redact()` can't recognize them afterwards. A per-visitor token has one person, so the count threshold is what stops it. Free-text labels such as UTM values can't use a shape allowlist without losing real campaign names, so clean them (collapse whitespace and control characters, remove Unicode format characters such as zero-width and text-direction marks, cap the length) and rely on the threshold. Apply it to each label separately, for example to the entry path and to the source of a (page, source) pair.
- **Filter the landing host on page views only.** `purchase` events never come from `deals.beautyco.example`. In the Oct 15 14:00–17:05 PT window, 207 of 224 came from the checkout host `shop.beautyco.example` and the other 17 from `gtm-msr.appspot.com` ([evidence](evidence/purchase-event-hosts-2026-10-16.json)). A `$host = 'deals.beautyco.example'` filter applied to all events silently drops every buyer. Fake-HTTP tests can't catch this, so run a new query once read-only against PostHog before relying on its buyer counts.

## Watchdog

- **Signals never block delivery.** `PingHTTP` turns every failure of a watchdog ping or failure signal, including a malformed URL (`ValueError`, `InvalidURL`), into `DeliveryFailure` and logs the exception class only. Never log the URL: it carries the watchdog's secret token. A ping error that escaped after the commit would skip the outbox drain and silence every alert.
- **Send your own User-Agent to Cloudflare.** `PingHTTP` sends `cvr-alert-monitor/1 (watchdog)`. Cloudflare's edge answers Python's default `Python-urllib/3.x` User-Agent with 403 `error code: 1010` before the Worker runs, and `workers.dev` hostnames are not exempt. Any request from this service to a Cloudflare-fronted endpoint needs an explicit User-Agent; the monitor logs only `HTTPError`, so the block is easy to mistake for a wrong URL.
- **Only live posting signals.** Shadow runs get a heartbeat without URLs, so turning posting off can't look healthy to the watchdog.
- **The failure signal counts only rows the drain still retries.** A pending row more than 900 seconds past its `next_attempt` has been set aside (a late initial, an update waiting for its parent) and must not count, or it holds a false "can't post" alert open for up to a day after Slack recovers. The check uses the persisted retry schedule so the drain's `finally` block never parses payloads; checking how recent `last_failed` is was rejected because it would drop rows waiting out a long Retry-After.
- **The Worker's copy follows the monitor's.** `monitor/formatting.py` owns the watchdog copy. When it changes, regenerate `tests/golden/watchdog.json` (`tests/regenerate_golden.py --only watchdog`) and update `watchdog/formatting.js` until `node --test` passes, so both paths always post the same message.
- **Never log token-bearing URLs in the Worker.** Its paths carry `PING_TOKEN`, so Workers invocation logs and traces stay off in `wrangler.toml`. The entry point checks the token, never logs, and calls the Durable Object through RPC methods that never receive the URL. Workers Logs can attach an invocation's request path to every log line from a fetch event, so a Durable Object reached with `stub.fetch(request)` could record the token even with invocation logs off. Its log lines hold only outcome codes.
- **Email is best-effort.** A failed or unconfigured email never keeps a watchdog incident open; only an unposted Slack recovery does. An incident stuck open re-posts nothing on relapse, so it would hide every later outage.
- **`POSTING_ENABLED` lives in Cloudflare, not the repository.** It is a Worker secret in Production, like `MONITOR_POSTING_ENABLED` in Vercel, so a deploy from the repository never resets it and `wrangler dev` never posts unless an untracked `.dev.vars` sets it.

## Slack copy

- **Keep routine alerts short and real problems loud.** Under the [October 20 decision](docs/decisions.md#october-20-2026-short-routine-alerts-loud-real-problems), only a suspected order outage, a P1 measurement alert or conversion LOW use the `🚨 ACTION NEEDED` header and `<!here>`. Everything else stays at one or two lines. Don't add detail lines, breakdowns or footnotes back to the parent post (loud conversion LOW's single "Top campaign" line and the one-line campaign hypothesis on a traffic reply attached to a CVR incident are the exceptions); put detail in the investigator's thread reply. Long alerts were the reason the team stopped reading the channel.
- **Add the renderer's own `<!here>` only after escaping.** `blocks.no_mentions` escapes every `<!…>`. The loud renderer appends its ping afterwards (`blocks.loud_section`), so campaign labels and investigator prose can never ping the channel. Never relax `no_mentions` to let `<!here>` through.
- **A real problem in a thread is still loud.** `formatting.is_loud` decides the loud tier for every action, not just first posts: an escalation into P1 and a conversion LOW joining an open traffic incident arrive as thread replies, so they use the loud layout and the outbox sends them with `broadcast=True` (Slack `reply_broadcast`). The layout and the ping share one rule (`loud_kind`); only lateness on a first post removes the ping, so a delayed escalation or conversion LOW still pings. A delayed first post is threaded under a fresh one that already pinged, so it never pings: the outbox renders any first post it sends under a parent as delayed, whatever its stored `late` flag, because a Slack outage can hold an on-time post past the two-hour cutoff. When you add a detector or action, decide its tier with `loud_kind`/`is_loud`; pinging only first posts leaves those real problems quiet in a thread.
- **Every initial tier keeps the delayed and comparison notes, and delayed notes say when the check ran.** When you add or change a tier, carry those context lines over too: the short copy has no date of its own, so without them a delayed alert looks current.
- **Shortening copy keeps every caveat the plan requires, in every tier and thread reply where its reason appears.** The checkout alert still says cart activity alone doesn't prove checkout is down, page-view loss asks for a site, ads and tracking check wherever it is among the reasons (loud, FYI or update, whatever the title), and measurement first posts still say they are not evidence that sales changed. Thread updates stay one line, so that caveat rides on the first post they hang under; action caveats such as the page-view check still repeat in updates. A measurement post's first fact comes from the reason that picked its title, so the title and the numbers never disagree. Check `docs/plan.md` (Notifications and the detector table) before cutting a sentence; the "Possible" in a title is not enough on its own.
- **Thread replies name a subject, not a state.** A measurement title such as "Sales tracking down" reads wrong next to "resolved", so replies use the neutral subject ("Sales tracking resolved"). Unknown values say "unavailable" in a whole phrase ("order match rate unavailable for the last 3 h") instead of slotting into a count ("unavailable of 20 buyers"); a test renders every detector and action with each number missing.
- **Select dry-run messages by notification metadata, not by message text.** `monitor/dryrun.py` picks each scenario's messages by dedupe key, date and detector, so a copy change can't silently change which messages a scenario covers. The same applies inside the renderer: decide what to show from values, not by searching text it just built.

## Changing the plan or metric

Only a user decision changes the plan or metric. When one happens:
1. Add it to `docs/decisions.md` with the user's wording.
2. Update `docs/plan.md` and/or `docs/metric-contract.md`.
3. Recompute any affected history.
4. Update the plan's step status table as work completes. A change that alters what the table calls verified, such as a page-set change, also marks the affected rows pending deployment in the same MR, so the table never shows the old scope as the current verified state.

## Keep the project unambiguous

- Edit facts in place in `docs/findings.md`; don't add dated narrative logs.
- New evidence goes in `evidence/` as a `<topic>-<YYYY-MM-DD>.sql` + `.json` pair and gets a row in the findings index.
- `queries/` holds only queries the plan uses. Put one-off diagnostics in `evidence/`.
- Remove or replace superseded material rather than leaving it beside current material.
- Prototypes must say what they don't yet satisfy.

## Layout

| Path | Purpose |
|---|---|
| `queries/alert-cvr-daily.sql` | Daily Eye Gel completed-day CVR (reconciliation), with any-purchase comparison. |
| `queries/orders-buyers-health-daily.sql` | Daily capture, linkage and freshness; Eye Gel order qualification (`eg_orders`) |
| `config/meta-as32934-prefixes.json`, `src/meta_prefixes.py` | Meta prefix list for exclusion rule A, and its refresh/render tool |
| `monitor/` | Shared pure core, coordinator, adapters, storage, outbox and offline dry-runs; operations in `monitor/README.md` |
| `api/cron/tick.py`, `api/cron/investigate.py`, `vercel.json` | Independent monitor/investigator five-minute crons; monitor internal due-hourly checks |
| `investigator/` | Gated runtime, independent analysis/delivery state, read-only tools and offline evaluation; see `investigator/README.md` |
| `replay/` | Corrected offline replay importing monitor/core, immutable aggregate extracts and SQL |
| `evidence/` | Dated read-only evidence (SQL + JSON) |
| `tests/` | Offline tests; `tests/golden/` pins persisted data, outgoing requests and read diagnostics (see its README) |
| `watchdog/` | `cvr-watchdog`, the external watchdog on Cloudflare Workers; Vercel never bundles it. Operations in `watchdog/README.md` |
| `devtools/` | Development-only checks, not deployed; `verify.py` runs the gates for the Git hooks, `typing_noop.py` proves a change is annotation-only, `ignore_check.py` keeps suppressions reasoned and from growing |
| `.githooks/`, `.claude/` | Git hooks that call `devtools/verify.py`; Claude Code guards against bypassing them |

## Commands

```sh
python3 devtools/verify.py                               # every gate on the working tree, in a temporary checkout
python3 devtools/verify.py --merged-with origin/main     # every gate on the merge result
python3 devtools/verify.py install-hooks                 # use .githooks/ in this clone
python3 -B -m unittest discover -s tests -p 'test_*.py'   # offline tests
CVR_REQUIRE_POSTGRES=1 python3 -B -m unittest tests.test_postgres_store   # store contracts on a throwaway local Postgres
python3 -m src.meta_prefixes refresh                     # re-fetch Meta prefixes (public RIPEstat), rewrite config + SQL block
python3 -m src.meta_prefixes render                      # rewrite the SQL block from the saved config
python3 replay/replay.py                                 # corrected replay on saved aggregates
python3 -m monitor dry-run --all                         # network-blocked service acceptance
python3 -B tests/regenerate_golden.py                    # rewrite goldens after an intended output change
python3 devtools/typing_noop.py --base "$(git merge-base origin/main HEAD)"   # fail if a changed .py file differs beyond annotations
/tmp/cvr-typecheck/bin/basedpyright --pythonpath /tmp/cvr-typecheck/bin/python   # type check; venv setup in "Gates before every push"
python3 devtools/ignore_check.py --base "$(git merge-base origin/main HEAD)"   # fail on an unreasoned or new pyright ignore, or any type: ignore
(cd watchdog && node --test)                              # Worker tests, after pnpm install --frozen-lockfile
python3 -m investigator packet --case sep22-meta-surge
python3 -m investigator run --case sep22-meta-surge --transport scripted
python3 -m investigator evaluate --transport codex        # real model, fixture tools only
```

## Context

- **PostHog:** project `194853` (US cloud, project timezone UTC). Use Pacific time for everything in this project.
- **Shopify:** store `beautyco`.
- **Neon:** Preview and Production intentionally share the production database; local runs use the persistent `dev` branch.
- **Slack:** All runtime alerts use `#performance-alerts` (`C0EXAMPLE01`) in every environment, without an observation label. Routing is global; local and Preview must keep posting disabled. Only initial tracking, monitor read issue, watchdog and suspected order-outage alerts, plus investigator replies with technical follow-up, tag Emi (`<@U0EXAMPLE01>`). Loud posts (first posts of a suspected order outage, a P1 measurement alert or conversion LOW, plus escalations into P1 and conversion LOW joining an open traffic incident) also start their owner line with a renderer-added `<!here>` ([October 20 decision](docs/decisions.md#october-20-2026-short-routine-alerts-loud-real-problems)). Other CVR/traffic monitor alerts and all other thread replies mention nobody; every other mention, including `<!here>` in labels or model prose, is escaped. Messages post to `#performance-alerts` (`C0EXAMPLE01`) only. The `cvr_alert` bot's staging membership was verified Sep 28, 2026 via [Slack members list](evidence/slack-test-channel-membership-2026-09-28.json). The marketer digest is in `#cro-test` `C0EXAMPLE02`.
- **Cloudflare:** account `23c5bf48522d2cc767d6f2620b7b41f4` (Workers Paid), Worker `cvr-watchdog` at `cvr-watchdog.beautyco.workers.dev`. `beautyco.example` is on Cloudflare DNS with mail on Google Workspace, so email sending uses a subdomain.
- **Archive:** material removed on Sep 24 is in `/Users/emmanuel/Dev/cvr-alert-archive-2026-09-24.tar.gz`. It is history, not guidance; don't restore it.
