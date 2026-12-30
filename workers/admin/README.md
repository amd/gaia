# gaia-admin (Cloudflare Worker)

The GAIA admin dashboard at `amd-gaia.ai/admin`, in six pages:

- **Users** (`/admin`): installs per release by OS and product, installs over time, PyPI and npm.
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
- **Evals** (`/admin/evals`): agent-eval pass rate per run and tier, tied to the commit, tag
  or branch measured, kept apart per harness (gaiacpp or gaiapy) and agent model;
  per-category and per-scenario results with regressions; SWE-bench; whether each harness
  and model has a committed baseline; and the issues the evals found, with their fixes.
- **Feedback** (`/admin/feedback`): what people send with **Send feedback** in the Agent UI
  and `gaia feedback`: read each item, set its status (New, Triaged, Resolved, Won't fix,
  Spam), add a note, link the GitHub issue it became, or delete it for good.

Headline numbers are coloured green, amber or red against thresholds stated in each
card's info text, and amber or red ones are listed at the top of the page.

Plan: [`docs/plans/admin-console.md`](../../docs/plans/admin-console.md); issue:
[#1821](https://github.com/amd/gaia/issues/1821). No client telemetry: everything comes
from public APIs (GitHub Releases, Actions, issues, commits, stargazers; npm; PyPI), except
feedback, which a person writes and sends on purpose.

### The feedback intake

`POST amd-gaia.ai/api/feedback` is the only route outside Cloudflare Access. The GAIA backend
sends JSON: `{"message", "kind"?: "bug"|"idea"|"comment", "email"?, "transcript"?, "logs"?,
"system"?, "meta"?: {app_version, os, model, harness, surface}, "files"?: [{name, data}]}`.
`files` holds base64 content, sent as it is. `transcript` is the chat,
`logs` the error being reported plus GAIA's newest log lines, and `system` the PC's specs with
GAIA's `config.json`; the user adds each, and all three are redacted on their PC first. It
answers `201 {"id"}`, or `200 {"id", "duplicate": true}` when the same sender repeats the same
submission within the hour.

- **Limits:** message 5,000 characters, transcript 200,000, logs 100,000, system 20,000, 4 files
  of 1.5 MB each and 3 MB together, whole body 5.6 MB (the app keeps the text under 1.5 MB by
  trimming the oldest part of the chat); unknown fields are
  refused with 400 so a client and the Worker cannot drift apart silently.
- **Files:** PNG, JPEG, WebP, PDF, docx, pptx, xlsx and UTF-8 text (txt, md, log, csv), judged by
  content and refused when the name says otherwise or an Office file holds macros. They go in the
  `feedback_files` table, one row each, so no R2 bucket is needed. The Feedback page serves them
  from `/admin/api/feedback/<id>/files/<n>` behind Access: images inline with a fixed type,
  everything else only as a download, all with `nosniff` and a CSP that runs nothing.
- **Abuse:** JSON only (a cross-site browser form cannot send it), 5 per sender per 10
  minutes, 30 per sender per day, and 2,000 items a day for everyone (429/503 with
  `Retry-After`). Stored size has fair daily limits too: 8 MB per sender and 60 MB for everyone.
  Past either, a report with attachments is answered 507, and a message on its own is still
  taken. Also add a Cloudflare rate-limiting
  rule on `/api/feedback` (Security → WAF → Rate limiting rules, for example 10 requests a
  minute per IP) so a flood is stopped before it reaches the Worker.
- **No identity:** a report's row holds nothing about its sender. Rate limiting keeps an HMAC of
  the IPv4 address or IPv6 /64 network, under the `FEEDBACK_SALT` secret, in a separate table
  and deletes it within two days; the address itself is never stored.
- **Retention:** the reply email, transcript, logs, system details and files are deleted 90 days
  after they arrive, by the nightly job; the message and app details stay until someone deletes it on the Feedback
  page.

## Run it locally

```bash
cd workers/admin
npm install
npm run migrate:local                      # creates the local D1 tables
printf 'ADMIN_DEV_NO_AUTH=1\nGITHUB_TOKEN=%s\nMAINTAINER_LOGINS=<your-login>\nFEEDBACK_SALT=dev-only\n' "$(gh auth token)" > .dev.vars
npm run dev                                # http://localhost:8787/admin
curl -X POST -H "x-admin-action: collect" "http://localhost:8787/admin/api/collect?days=14&full=1"   # first fill
```

- `ADMIN_DEV_NO_AUTH=1` skips Cloudflare Access and works for `localhost` only; the
  Worker refuses it on any other host.
- To send feedback from a local GAIA to this Worker, start GAIA with
  `GAIA_FEEDBACK_URL=http://127.0.0.1:8787/api/feedback` (with `localhost`, Windows tries
  IPv6 first and each send waits 2 seconds for it to fail).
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
  Issues, Pull requests, Metadata. Actions read is needed for job logs and eval artifacts.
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

Then the secret keying the feedback sender hash (any long random string; changing it later
only resets the rate-limit counts):

```bash
openssl rand -hex 32 | npx wrangler secret put FEEDBACK_SALT
```

Without it, the intake answers 503 "not configured" to every app.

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

Apply migrations through `0016_feedback_files.sql` before deploying (step 2). This includes
existing inboxes that already ran `0015_feedback.sql`. The deployment creates
the `amd-gaia.ai/admin*` and `amd-gaia.ai/api/feedback` routes and the nightly 03:17 UTC collection.

### 6. Check the sign-in

- In a private browser window, open `https://amd-gaia.ai/admin`. You should land on
  Cloudflare's sign-in page. Enter an allowlisted email, then the code from your inbox;
  the dashboard opens.
- Enter an address that is not on the list: it must be refused.
- Without a session, `curl -i https://amd-gaia.ai/admin/api/status` must return a
  redirect to the sign-in page (or 403), never data. The same goes for
  `https://amd-gaia.ai/admin/api/feedback`.
- The intake must answer without a session:
  `curl -i -X POST -H "content-type: application/json" -d '{"message":"deploy check"}' https://amd-gaia.ai/api/feedback`
  returns 201; the item then shows on the Feedback page (mark it Spam or delete it).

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
- **A source failing:** the footer turns red and lists it; the error says what to fix.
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

### If something is wrong

| Symptom | Cause |
|---|---|
| 500 "ACCESS_TEAM_DOMAIN and ACCESS_AUD are not set" | Step 4.6 values missing from `wrangler.toml`, or not redeployed |
| 401 "Access token is for a different application" | `ACCESS_AUD` is from another application; copy it again |
| 401 "Access token issuer mismatch" | `ACCESS_TEAM_DOMAIN` is not exactly `<team>.cloudflareaccess.com` |
| The page loads without asking to sign in | The Access application does not cover the path; check both `admin` and `admin/*` |
| 403 "send the header 'x-admin-action: collect'" | The collect call is missing that header |
| Collection fails with HTTP 403/429 from GitHub | `GITHUB_TOKEN` missing, expired, or lacking Actions read |
| Apps say feedback is "not configured on the server" | `FEEDBACK_SALT` secret missing; step 3 |
| `/api/feedback` returns the website's 404 page | The `amd-gaia.ai/api/feedback` route was not deployed with this Worker |
| The Access sign-in page appears for `/api/feedback` | The Access application covers more than `admin` and `admin/*`; narrow it |

## Things to know

- GitHub only reports **running totals** per release file. Downloads per day come
  from consecutive nightly snapshots, so that history starts with the first
  snapshot; a missed day is a gap, never a zero. Stars, forks, issues, pull requests
  and commits carry their own dates, so their full history is available at once.
- `latest*.yml`, `.blockmap`, signatures and checksums are counted as *update
  checks*, not installs. Desktop apps from v0.17 to v0.22 fetch `latest.yml` from
  GitHub on every start; current versions check `hub.amd-gaia.ai/updates` instead.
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
- Writes that must be all-or-nothing (a day's release snapshot, a day of workflow runs,
  an eval run, the star, fork and line-count histories) are single D1 batches, which run as
  one transaction. Rows are bound as one JSON array per statement and expanded with
  `json_each`, so thousands of rows cost one statement and a nightly run stays at a few
  dozen statements. Tests run this SQL against real SQLite (`test/d1.ts`).
- Workflow runs that took longer than 6 hours almost always sat waiting for approval or a
  runner. They are counted separately ("waiting") and left out of CI time and runtimes.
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
npm test          # classification, deltas, momentum, CI stats, pytest parsing, Access JWT, collector
npm run typecheck
```
