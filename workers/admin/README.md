# gaia-admin (Cloudflare Worker)

The GAIA admin dashboard at `amd-gaia.ai/admin`, in six pages:

- **Users** (`/admin`): installer downloads with our own automation taken out, per release by
  OS and product, over time, and in each release's first week; PyPI and npm; repository
  visitors and referrers; and installs in use, from people who agreed to be counted, once that is connected.
- **Growth** (`/admin/growth`): how fast stars, forks, contributors and downloads grow,
  newcomers, retention, the share of merged PRs from outside the core team, and bus factor;
  how fast the core team first answers outside issues and PRs, how far outside newcomers go
  (first PR, first merge, second merge), and how much of the outside work comes from the top
  two people.
  Each is scored against a target set a little above GAIA's own recent median, and set
  beside Hermes Agent and other fast-growing AI-agent projects for context (`TARGETS` and
  `BENCHMARKS` in `src/growthpage.ts`).
- **Developers** (`/admin/developers`): issues, pull requests, time to merge and close (median
  and P90), pending contributors (people with an issue or pull request still open, how long
  they have waited, and who they are), commits, lines of code, contributors (with a filter to
  hide chosen people or bots), stars and forks.
- **CI** (`/admin/ci`): run outcomes, unit-test counts, where CI time goes, per-workflow health,
  and line coverage per area against the baseline CI holds it to.
- **Evals** (`/admin/evals`): pass rate per run and tier for the agent scenarios, SWE-bench
  and AI PC evals, tied to the commit, tag or branch measured and kept apart per harness
  (gaiacpp or gaiapy) and agent model; whether every run measured anything; per-category and
  per-task results with regressions; a history grid per task; whether each harness and model
  has a committed baseline; and the issues the evals found, with their fixes.
- **Alerts** (`/admin/alerts`): everything that needs attention across the other pages, in
  one list. See [Alerts](#alerts).

Headline numbers are coloured green, amber or red against thresholds stated in each
card's info text, and amber or red ones are listed at the top of the page. The cut-offs
live in one table (`src/thresholds.ts`, and `TARGETS` in `src/growthpage.ts`) that the
cards and the alert rules both read, so the two cannot disagree.

Plan: [`docs/plans/admin-console.md`](../../docs/plans/admin-console.md); issue:
[#1821](https://github.com/amd/gaia/issues/1821). Everything except installs in use comes
from public APIs (GitHub Releases, Actions, issues, commits, stargazers; npm; PyPI).

## Run it locally

```bash
cd workers/admin
npm install
npm run migrate:local                      # creates the local D1 tables
printf 'ADMIN_DEV_NO_AUTH=1\nGITHUB_TOKEN=%s\nMAINTAINER_LOGINS=<your-login>\n' "$(gh auth token)" > .dev.vars
npm run dev                                # http://localhost:8787/admin
curl -X POST -H "x-admin-action: collect" "http://localhost:8787/admin/api/collect?days=14&full=1"   # first fill
```

- `ADMIN_DEV_NO_AUTH=1` skips Cloudflare Access and works for `localhost` only; the
  Worker refuses it on any other host.
- On a network that inspects TLS, start with `NODE_OPTIONS=--use-system-ca`.
- `full=1` reads the whole issue, pull request, comment and commit history (a few minutes).
  Without it, issues, comments and commits are read from one day before their last successful
  collection, so missed nights are caught up. Stars, forks, line statistics and package
  history are re-read in full every night; evals cover the last 14 days.
- `days=N` is how many days of workflow runs and test counts to read, newest first
  (the nightly job reads 3). GitHub keeps about 90 days; `skip=N` lets a long backfill
  run in chunks (`days=30`, then `days=30&skip=30`, ...). Busy days take about a minute each.
- `only=a,b` re-reads just those sources (names as in the data-collection log); an unknown name is refused with HTTP 400 before anything is read.
- The collector only answers a request carrying `x-admin-action: collect` from the same
  site, so a link or form on another site cannot trigger it.

## Deploy and sign-in (maintainer)

The dashboard is a Worker on the `amd-gaia.ai` zone, not part of the Railway site. Its
route `amd-gaia.ai/admin*` is more specific than `website-router`'s `amd-gaia.ai/*`, so
Cloudflare sends `/admin` here and everything else to Railway as before. Railway never
sees `/admin` traffic, so its `*.up.railway.app` hostname is not a way around sign-in.
Sign-in is Cloudflare Access with a code emailed to an allowlisted address; the Worker
re-checks Access's signed token (`Cf-Access-Jwt-Assertion`) on every request, so a
misconfigured policy still cannot expose data.

### What you need

- The Cloudflare account that owns `amd-gaia.ai`, with the **Workers paid plan** (the
  nightly collection exceeds the free plan's 50 subrequests and 10 ms CPU per run).
- Zero Trust enabled on that account (free for up to 50 users).
- A GitHub fine-grained token with **read** access to `amd/gaia`: Contents, Actions,
  Issues, Pull requests, Metadata, and Administration. Actions read is needed for job logs and
  eval artifacts: without it the Evals page and test counts stay empty. Administration read is
  needed for repository visitors, which GitHub shows only to people with push access.
- Node 22+ and this repo checked out: `cd workers/admin && npm ci`.

### 1. Log in to Cloudflare from the CLI

```bash
npx wrangler login          # opens a browser; pick the account that owns amd-gaia.ai
npx wrangler whoami         # confirm the account
```

### 2. Create the database

```bash
npx wrangler d1 create gaia-admin
```

Copy the printed `database_id` into `wrangler.toml` (replace the all-zero placeholder),
then create the tables:

```bash
npx wrangler d1 migrations apply gaia-admin --remote
```

### 3. Store the GitHub token and the maintainers' accounts

```bash
npx wrangler secret put GITHUB_TOKEN        # paste the token when asked
npx wrangler secret put MAINTAINER_LOGINS   # comma-separated, + joins one person's accounts: alice+alice-amd,bob
```

The core team drives the Developers page's "Hide maintainers" button, so the team's own work
can be set aside to see outside contributions, and decides who counts as core (with GitHub
organisation members and collaborators) on the Growth and Developers pages. It is kept out of
the repo on purpose. With no team set, the button does not appear and anyone outside the
organisation counts as an outside contributor.

`MAINTAINER_LOGINS` is only the starting value. Once someone saves a team from the dashboard
(Developers → **Core team…**), the saved list is used instead, with who changed it and when;
no redeploy is needed. Only a person signed in through Access can save, not a service token,
and each save is written to the Worker log. To go back to the secret, delete the saved row:
`npx wrangler d1 execute gaia-admin --remote --command "DELETE FROM settings WHERE key = 'maintainers'"`.

### 4. Set up the email-code sign-in

1. **Team.** Cloudflare dashboard → **Zero Trust**. The first time, choose a team name,
   for example `amd-gaia`. The team domain is then `amd-gaia.cloudflareaccess.com`
   (shown under **Settings → Custom pages**).
2. **Email codes.** Zero Trust → **Settings → Authentication → Login methods → Add new →
   One-time PIN**. No identity provider is needed: Access emails a six-digit code.
3. **Application.** Zero Trust → **Access → Applications → Add an application →
   Self-hosted**.
   - Name: `GAIA admin`
   - Session duration: 24 hours (or shorter)
   - Public hostname: domain `amd-gaia.ai`, path `admin`. Add a second hostname entry
     with path `admin/*` so the API under it is covered too.
   - Login methods: **One-time PIN** only; turn off "Accept all available identity
     providers".
4. **Who may sign in.** In the application's **Policies** step, add a policy:
   - Name `Admins`, action **Allow**
   - Include → **Emails** → each allowed address (or **Emails ending in** `@amd.com`
     for everyone at AMD)
   - Anyone not on the list is refused before a code is sent.
5. **Service token for scripts** (used for the backfill in step 7, and any automation):
   - Zero Trust → **Access → Service Auth → Create service token**, name `gaia-admin-backfill`.
     Copy the Client ID and Client Secret now; the secret is shown once.
   - Back in the `GAIA admin` application, add a second policy: name `Scripts`, action
     **Service Auth**, Include → **Service Token** → `gaia-admin-backfill`.
6. **AUD tag.** Open the application → **Overview** (or Basic information) and copy the
   **Application Audience (AUD) Tag**.

Put the two values in `wrangler.toml`:

```toml
ACCESS_TEAM_DOMAIN = "amd-gaia.cloudflareaccess.com"
ACCESS_AUD = "<the AUD tag>"
```

Until both are set, the Worker answers 500 to every request rather than serving the
dashboard unauthenticated. Neither value is a secret.

### 5. Deploy

```bash
npx wrangler deploy
```

This creates the `amd-gaia.ai/admin*` route and the nightly 03:17 UTC collection.

### 6. Check the sign-in

- In a private browser window, open `https://amd-gaia.ai/admin`. You should land on
  Cloudflare's sign-in page. Enter an allowlisted email, then the code from your inbox;
  the dashboard opens.
- Enter an address that is not on the list: it must be refused.
- Without a session, `curl -i https://amd-gaia.ai/admin/api/status` must return a
  redirect to the sign-in page (or 403), never data.

### 7. Fill the history

The first nightly run reads the full issue, commit, star and fork history by itself. CI
runs and test counts go back about 90 days on GitHub and are read 3 days per night, so
backfill them once with the service token (about a minute per day of runs, so the 90
days take a while; run the three chunks one after another):

```bash
ID=<client id>; SECRET=<client secret>
for skip in 0 30 60; do
  curl -X POST \
    -H "x-admin-action: collect" \
    -H "CF-Access-Client-Id: $ID" -H "CF-Access-Client-Secret: $SECRET" \
    "https://amd-gaia.ai/admin/api/collect?days=30&skip=$skip&only=runs,tests"
done
```

Each call returns `ok`, or the sources that failed and why. The footer of every page
shows the last result of each source.

Eval results need the same catch-up. GitHub deletes eval artifacts after 14 days and each
collection reads at most 40 eval runs, so the first nights cannot reach the oldest ones on
their own. Repeat this until the footer no longer says "evals still catching up":

```bash
curl -X POST -H "x-admin-action: collect"   -H "CF-Access-Client-Id: $ID" -H "CF-Access-Client-Secret: $SECRET"   "https://amd-gaia.ai/admin/api/collect?only=evals"
```

Source names with a space need `%20` in the URL, for example `only=code%20stats`.

### Day to day

- **Add or remove a person:** edit the `Admins` policy's email list. No deploy needed.
- **A source failing:** the footer turns red and lists it, and it opens a red alert; the
  error says what to fix.
- **Backups:** D1 Time Travel restores to any minute in the last 30 days
  (`npx wrangler d1 time-travel restore gaia-admin --timestamp=<ISO time>`). For a copy
  older than that, `npx wrangler d1 export gaia-admin --remote --output backup.sql`.
- **Schema changes:** add a numbered file under `migrations/`, then
  `npx wrangler d1 migrations apply gaia-admin --remote` before `npx wrangler deploy`.
  After `0011_item_draft.sql`, run one collection with `full=1&only=issues` so pull
  requests opened before it get their draft state; until then they count as not drafts.
  After `0012_item_responses.sql`, run one collection with `only=comments` (no `full=1`
  needed: a source that has never succeeded reads its whole history). It is about 170 GitHub
  pages, so run it on its own rather than with `full=1`. First-response figures
  stay hidden until it has.
  After `0013_coverage.sql`, run one collection with `only=coverage` to read the 90 days
  of coverage artifacts GitHub still holds.
  After `0014_eval_harness.sql`, repeat `only=evals&full=1` until the footer no longer says
  runs are left, so stored runs whose artifacts GitHub still holds get their harness; older
  runs show no harness (—) and are kept apart from runs that record one. Then run `only=eval%20baselines,eval%20issues`.
  After `0015_alerts_pc_evals.sql`, press **Check now** on the Alerts page (or wait for the
  next nightly run) to get the first list.

### If something is wrong

| Symptom | Cause |
|---|---|
| 500 "ACCESS_TEAM_DOMAIN and ACCESS_AUD are not set" | Step 4.6 values missing from `wrangler.toml`, or not redeployed |
| 401 "Access token is for a different application" | `ACCESS_AUD` is from another application; copy it again |
| 401 "Access token issuer mismatch" | `ACCESS_TEAM_DOMAIN` is not exactly `<team>.cloudflareaccess.com` |
| The page loads without asking to sign in | The Access application does not cover the path; check both `admin` and `admin/*` |
| 403 "send the header 'x-admin-action: collect'" | The collect call is missing that header |
| Collection fails with HTTP 403/429 from GitHub | `GITHUB_TOKEN` missing, expired, or lacking Actions read |
| The Alerts tab shows a red `!` | The alert check is older than 36 hours or could not finish; the Alerts page says which |
| Alerts page: Webhook "misconfigured" | `ALERT_WEBHOOK_URL` is set without `ALERT_WEBHOOK_FORMAT` or `ADMIN_URL`; the card names the one missing |

## Alerts

The rules are checked at the end of every collection, and on demand with **Check now**.
Each one reads the same numbers as the page it belongs to, over the last 30 days, with the
same cut-offs. An alert opens when a rule first finds something, stays open while it does,
and closes at the first check that no longer finds it; the page keeps 180 days of history.

| Page | What raises an alert |
|---|---|
| Data | A source failing; nothing collected for 36 hours; evals still catching up |
| Users | No release for 35 days; many release candidates per release; package downloads falling; release files the classifier does not know |
| Growth | Any scored Growth number below its target |
| Developers | PRs or issues not keeping up, a growing backlog, old open PRs, slow merges, outside contributors left waiting |
| CI | Pass rate on main, workflows below 90%, a workflow whose last 3 runs on main failed, flaky commits, failing tests, CI time, coverage under its floor |
| Evals | A suite with no recent result; a run that measured nothing; 3 skipped runs in a row; a nightly or release eval below target; regressions; results lost to infrastructure; for AI PC evals also a failing release gate, contaminated or ungraded results, and a change of benchmark tasks. Each harness, agent model and machine is judged on its own, so one agent is never compared with another |

The Alerts tab shows the open count on every page. Alerts that no headline card already
shows (a failing source, a broken workflow, a night that measured nothing) are also listed
at the top of their own page.

Options, on the Alerts page: turn a rule off, keep it on the dashboard but out of the
webhook, or mute one alert for 7 days. Changing an option needs a signed-in person, as the
core team does.

**A check that cannot read a page's data is an error, not "all clear".** That page's
alerts stay as they were, the check is logged as failed, and the tab shows `!`. The same
happens when no check has run for 36 hours, because a dashboard that has stopped checking
looks exactly like one with nothing to report.

### Send red alerts to chat (optional)

Without a webhook, alerts show on the dashboard only. To send them:

```bash
npx wrangler secret put ALERT_WEBHOOK_URL    # a Slack or Discord incoming-webhook address
```

and in `wrangler.toml` set `ALERT_WEBHOOK_FORMAT` to `slack`, `discord` or `json`, and
`ADMIN_URL` to the dashboard's address (used for the link in the message). All three are
needed; with only some of them the check fails and says which is missing. Only red alerts
are sent: once when they open (or turn from amber to red) and once when they resolve. An
eval alert about one run (a regression, a release result, a blocked gate) is sent again when
a newer run takes its place, and a mute of the older run ends then. Turning a rule off closes
its alerts without a "resolved" message. A send that fails, of either kind, is retried by the
next check. Muting an alert lasts until it resolves or the 7 days pass, whichever is first. The message carries the alert's title and
numbers, so use a channel whose members may see the dashboard.

## AI PC evals

The Evals page has a third suite for [ai-pc-evals](https://github.com/amd/ai-pc-evals).
Its answers are secret, so the collector does not read scorecards for it. It reads three
small files the eval workflow writes for the dashboard, and nothing else:

| File | One per | Holds |
|---|---|---|
| `pc-evals-summary.json` | machine | benchmark version and task fingerprint, harness, models, isolation, audit result, minutes, and per task: status, seconds, time cap, steps, tokens, attempt |
| `pc-evals-verdict.json` | run | the release-gate verdict (`PASS`, `FAIL`, `WAIVED`), whether it is enforced, reason codes, who waived it |
| `pc-evals-stability.json` | run | per task: graded runs so far, recent failures, whether it is stable, whether it is protected |

The contract is strict on purpose (`src/pcevals.ts`):

- Every string is a short identifier. There is no free-text field, so an expected answer
  or a judge's explanation has nowhere to go. An unknown field refuses the file.
- An artifact that holds one of these files and anything else is refused without reading
  the rest, so a scorecard uploaded beside a summary by mistake never reaches the database.
- A run that measured nothing must say why (`POOL_BUSY`, `MAIN_UNCHANGED`,
  `NO_JUDGE_QUOTA`, `NO_RELEASE`, `SETUP_FAILED`). The page shows it as a skipped night with
  that reason instead of dropping it.
- Results are only compared with results from the same task fingerprint. When the
  benchmark's tasks change, the trend says so and "passed before" starts again.
- The dashboard shows the gate verdict the workflow computed; it never works one out.

The files can ride in `eval_flagship.yml`'s artifacts or come from a workflow of their own.
For the second, name the workflow file in `EXTRA_EVAL_WORKFLOWS` in `wrangler.toml`.

[`util/pc_evals_summary.py`](../../util/pc_evals_summary.py) writes all three. An eval job
gives it the scoreboard file ai-pc-evals records for each suite
(`tools/results_tables.py --scoreboard-out`, the benchmark's answer-free format) and uploads
only what it writes:

```bash
python util/pc_evals_summary.py summary --leg halo-1 --tier full --harness gaiacpp     --suite everyday=everyday.json --suite developer=developer.json --out out/pc-evals-summary.json
python util/pc_evals_summary.py stability --history history/ --current out/ --out out/pc-evals-stability.json
python util/pc_evals_summary.py verdict --history history/ --current out/ --enforce --out out/pc-evals-verdict.json
```

- `--history` holds one folder per earlier run, each with that run's summary files. Name
  them so they sort oldest first at one length (a timestamp such as `20261216T0100Z`).
  Only runs on the same task fingerprint count.
- A task is stable after 8 graded runs with at most one failure in the last ten. The
  verdict fails when a task reached for answers, when a stable or protected task failed in
  this run and in its graded run before, or when a result is lost: a machine measured
  nothing, the judge could not grade a task, or a task the last graded run measured is
  missing. A single failure is not a verdict.
- Only identifiers leave the machine. The summary gives the kind of isolation without the
  account name, leaves out the warm-up tasks, and refuses a held-out task, whose id is not
  public.
- The tool and the collector are tested against the same files
  (`test/fixtures/pc-evals/`), so a change to the contract on one side fails the other.
- `.github/workflows/eval_pc_evals.yml` runs the benchmark weekly on the eval machines and
  calls this tool (see `docs/reference/eval.mdx`). Until its first run, the suite stays empty.

## Things to know

- **Installs in use** needs a second database, `gaia-usage`, which the download server fills with daily totals
  from people who said yes to being counted. It is bound as `USAGE_DB`, commented out in `wrangler.toml`; until
  it is connected the Users page says so, and this Worker only ever reads it.
- GitHub only reports **running totals** per release file. Downloads per day come
  from consecutive nightly snapshots, so that history starts with the first
  snapshot; a missed day is a gap, never a zero. Stars, forks, issues, pull requests
  and commits carry their own dates, so their full history is available at once.
- `latest*.yml`, `.blockmap`, signatures and checksums are counted as *update
  checks*, not installs. Desktop apps from v0.17 to v0.22 fetch `latest.yml` from
  GitHub on every start; current versions check `hub.amd-gaia.ai/updates` instead.
- **Installer downloads leave out what people did not download** (`src/downloads.ts`). GitHub
  names no client, so automation is recognised by what it is known to fetch:
  - *Our workflows.* Every file of the release our pull-request installer tests use, and the
    known number of downloads per file for each run on a release tag. When
    `tests/fixtures/github/releases.json` moves to another release, add an entry to
    `CI_FIXTURES` and keep the old ones, which past days still need; a test fails until the
    newest entry matches.
  - *Sweeps.* A bot sometimes fetches every file of every release once. A day counts as one
    when more than half of the files older than 14 days gain a download (a normal day is
    under 5%), and one download per file is taken off.
  - *Release candidates*, which are mostly our own testing, and *GAIA's own components*
    (`gaiacpp`, `gaia-agent`, `gaia-core`), which the app fetches itself during setup and
    updates, so one install would count twice.

  What was left out is stated under the headline. What remains still includes updates of
  existing installs and repeat downloads: it counts downloads, not people.
- PyPI downloads count only when they name an operating system. pip and uv always do; the
  rest are mirrors, scanners and scripts, and are most of the raw number.
- Files the classifier does not recognise show as **Unclassified**, not guessed. Add
  a rule in `src/classify.ts` and a case in `test/classify.test.ts`.
- Developer and CI headline numbers count the selected window by exact timestamp, ending at
  the last successful collection of their data (not at "now", which would read low against
  a full earlier window); numbers built from daily data (stars, package downloads) count
  whole calendar days through the last one fully collected. Charts span
  the whole range in whole days, weeks (Monday start, UTC) or months, and say where
  collection began when the range reaches further back.
- A pending contributor is a person, never a bot, with at least one issue or pull request
  still open at the last collection. Draft pull requests are work in progress and do not
  count; a pull request that is a draft now is left out for its whole history, since
  earlier draft states are not recorded. The headline counts people outside the core team; the
  **Everyone** switch adds the core team. It needs no extra collection: it is worked out
  from the stored issues and pull requests, so its history goes back to the first one.
- "Pass rate on main" counts push and nightly runs only: issue- and comment-triggered
  automation and manual dispatches on `main` are not build health.
- The night's collection is five runs a few minutes apart (`NIGHTLY` in `src/collector.ts`,
  `crons` in `wrangler.toml`; a test keeps them equal), so a busy day of CI runs cannot stop
  the evals from being read. The fourth retries whatever has not succeeded that night; the
  last checks the alerts, on its own so a killed source cannot silence the alert about it. A source is logged as unfinished before it starts, so one that Cloudflare
  kills shows as failing instead of vanishing.
- Writes that must be all-or-nothing (a day's release snapshot, a day of workflow runs,
  an eval run, the star, fork and line-count histories) are single D1 batches, which run as
  one transaction. Rows are bound as one JSON array per statement and expanded with
  `json_each`, so thousands of rows cost one statement and a nightly run stays at a few
  dozen statements. Tests run this SQL against real SQLite (`test/d1.ts`).
- Workflow runs that took longer than 6 hours almost always sat waiting for approval or a
  runner. They are counted separately ("waiting") and left out of CI time and runtimes.
- Eval runs that produced no results are stored too, so the Evals page can show a skipped
  or broken night as a gap with its reason. They never count toward a pass rate. A run that
  ended in success with no results chose not to measure (a final tag only verifies its
  release candidate's sweep, a `[skip eval]` tag runs nothing) and shows as skipped; one
  that failed with none shows as "measured nothing" and raises a red alert. A workflow that
  wrongly succeeds without measuring is caught by the age of the last result instead.
- Cancelled eval runs are stored but left out of pass rates: they only measured the lanes
  that finished. A re-run of failed lanes keeps the run id; the collector re-reads it when
  GitHub reports a newer attempt.
- Each collection downloads at most 40 new or changed eval runs, newest first across the
  workflows; the rest wait for the next night (artifacts last 14 days, so the nightly job
  catches up well within that). With `full=1` every run is re-read, the ones read longest ago
  first, so repeating the call works through all of them. A stored run whose artifacts have
  since expired keeps its stored results and is not reported as a failure.
- Unit-test counts are read from the pytest summary line in the main-branch
  `Unit Tests` job log (the workflow uploads no JUnit file). Change `TEST_WORKFLOW`
  in `wrangler.toml` to follow a different workflow.
- The Actions API returns at most 1,000 runs per query, so a busy day is split into
  smaller windows until each fits.
- Eval results come from the eval artifacts (`eval-*`, `flagship-*`, `swebench-*`,
  `gaia-agent-eval`) of `eval_flagship.yml`, `eval_flagship_gemma_stx.yml`,
  `test_gaia_agent_eval.yml`, `release_agent_gaia.yml` (which runs the agent release eval)
  and `eval_swebench.yml` (`EVAL_WORKFLOWS` in `src/evals.ts`). A run's other artifacts are
  never downloaded. GitHub deletes eval artifacts after 14 days, so the nightly job re-reads
  the last 14 days and this database is the only long-term record. Re-read one source with
  `?only=evals`.
- Each run stores the harness and agent model its scorecards record (`config.harness`,
  `config.agent_model`); a run whose lanes disagree is refused rather than stored. Trends,
  previous-run comparisons and per-scenario reliability never mix two harnesses or models.
- Scenario cost is what the Claude CLI billed (`claude_usage` in the scorecard), not the
  `cost_estimate` the driving model writes into its own answer.
- The `eval baselines` source reads `harness_baselines` in `eval/ci_tiers.json` and each
  baseline folder on the default branch. A folder with `meta.json` and no scorecards is
  "no baseline yet": CI does not compare those runs and reports NOT CHECKED.
- The `eval issues` source counts an issue as eval-found when its body cites a collected
  eval run by id, the way findings are filed (`Run: 49144778847`), or when it carries the
  `eval-finding` label, for findings from runs not collected here (a local eval, say). It
  searches for runs of the last 30 days and for the label, and re-reads stored issues by
  number; it needs `GITHUB_TOKEN`, since
  the pull requests that close an issue come from the GraphQL API.
- SWE-bench tasks whose model backend never answered are stored as `INFRA_ERROR`, not
  `FAIL`, so a broken backend does not look like a broken agent.
- Test coverage comes from the `coverage-areas-<lang>` artifacts that `test_unit.yml`,
  `build_tui.yml` and `test_electron.yml` upload on main (`src/coverage.ts`): one point per
  area per day, the day's latest run. The floor beside it is `tests/coverage-baseline.json`
  on main. Those artifacts last 90 days; re-read with `?only=coverage`. Until a main push
  has uploaded every language, the coverage source reports which ones are missing.

## Tests

```bash
npm test          # classification, deltas, momentum, CI stats, pytest parsing, Access JWT, collector, evals, alerts
npm run typecheck
```
