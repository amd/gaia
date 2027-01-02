# Claude CI Workflows — Helper Guide

Quick reference to the Claude-powered GitHub Actions in `amd/gaia`. Seven workflow files:
one reactive assistant, its shared runner, three proactive reviewers and the rotation that
schedules them, and an auth canary. Every one picks its Claude account at run time (§8).

All links point to `main`:

| Workflow | File |
|----------|------|
| Claude AI Assistant (main) | [`.github/workflows/claude.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude.yml) |
| Reusable runner | [`.github/workflows/claude-run.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-run.yml) |
| Audit Rotation (scheduler) | [`.github/workflows/claude-audit-rotation.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-audit-rotation.yml) |
| Code Audit (static) | [`.github/workflows/claude-nightly-audit.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-nightly-audit.yml) |
| Security Audit (static) | [`.github/workflows/claude-security-audit.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-security-audit.yml) |
| Doc Walkthrough (live) | [`.github/workflows/claude-weekly-doc-walkthrough.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-weekly-doc-walkthrough.yml) |
| Auth Canary | [`.github/workflows/claude-auth-canary.yml`](https://github.com/amd/gaia/blob/main/.github/workflows/claude-auth-canary.yml) |
| Account picker (composite action) | [`.github/actions/claude-credential/action.yml`](https://github.com/amd/gaia/blob/main/.github/actions/claude-credential/action.yml) |

Related config the workflows depend on:
[`REVIEW.md`](https://github.com/amd/gaia/blob/main/REVIEW.md) (the PR-review rubric) and the
"Issue Response Guidelines" section of [`CLAUDE.md`](https://github.com/amd/gaia/blob/main/CLAUDE.md)
(shared tone/format).

---

## 1. `claude.yml` — "Claude AI Assistant" (the main, reactive one)

Reacts to issue/PR activity. The main jobs:

| Job | Fires when | What it does |
|-----|-----------|--------------|
| **pr-review** | PR opened / reopened / marked ready | Full diff review at high effort. Traces a failing input and a nearby working case against the base and head, including fork PRs. |
| **pr-rereview** | New commits pushed to a PR (`synchronize`) | Checks for new regressions since the last stamped review, using the full diff if that commit is unavailable. After a Request changes it always answers: still broken, or one line saying what was cleared. Silent otherwise |
| **conversation-gate** | A maintainer's (OWNER / MEMBER / COLLABORATOR) comment without `@claude` | Cheap check: is the thread labelled `claude`, or an issue where the comment directly follows a Claude reply, and has the gate passed fewer than 3 follow-ups there in the last hour? Outsiders, the thread's own author included, bots, and edits never pass it; they reach Claude through a new issue or `@claude` |
| **issue-triage** | New issue opened | Applies labels silently. The issue handler owns requests for missing details and duplicate links. |
| **issue-handler** | New issue opened, a new (not edited) comment with `@claude`, or a follow-up `conversation-gate` let through | Skips a repeated opening reply, an issue that has closed or one with an open closing PR. When a reproduction detail is missing, asks one question and tells the reporter how to reply with `@claude`. The opening marker is separate from the conversation marker, so a previous reply never suppresses a new question. Mentions and follow-ups queue separately per thread, so a follow-up never displaces a mention, and a burst of either collapses into one reply. On a follow-up it replies only when it adds something (an answer to its own question, a doc link, a correction) and otherwise stays silent |
| **pr-comment** | Review comment left on a PR | Responds (non-fork PRs only — GitHub hides secrets from forks on this event) |
| **auto-fix** | Issue gets the `bug` label (or a bug issue is reopened), or a dispatch: from issue-triage when it labels a new issue `bug`, or from an audit for a new auto-fixable issue. Both dispatch because a label added with `GITHUB_TOKEN` starts no workflow | Attempts the fix with a read-only token: commits it on a local branch and writes the PR title, body and issue comment for **auto-fix-publish** (the PR opens ready for review with the `bug` label, with a manual test plan if it can't self-validate). Links an existing fix PR instead of creating a competing one. Every run writes its outcome (fix, proposal, decline, failure) to the job summary, and a run that reports nothing, or claims a fix it didn't commit, fails and comments on the issue. A run that fails after Claude started, or abandons the fix (`FAILED`), also labels the issue `needs-human` so a maintainer can filter for it |
| **auto-fix-publish** | auto-fix finished with a fix (outcome A) | No Claude. The only auto-fix job that can write to the repo: checks the fix from a fresh checkout of main (one `autofix/issue-N` branch on main, at most 20 plain commits, no `.github/`, `.gitmodules` or submodule changes), then pushes it, opens the PR and posts the issue comment. Publication and deferral both record the PR number so a retry can recognise the same proposal even when the link was added later. A fix it refuses labels the issue `needs-human` |
| **release-notes** | "Publish Release" workflow succeeds on a final tag (not an RC) | Read-only check, no Claude: fails and files one issue per tag when the tag lacks `docs/releases/<tag>.mdx` or the published body's commit count disagrees with git. Never writes notes, bumps the version, pushes, or edits the release |

Every review also works through the questions in `REVIEW.md` (the same rule elsewhere, what
else a fix catches, whether each sentence is true), whatever the PR's size, applies the
known bug classes in `scripts/audit/missed_bug_classes.md` (base-branch copy), and checks
for documentation drift.

`pr-review-verdict.yml` turns the review into a commit status, `PR review verdict`. It fails
while the latest review says Request changes, and a reply does not clear it. It clears when a
push passes re-review or a maintainer adds the `review-override` label. It blocks a merge
only if branch protection requires that status.

It reads the verdict from the `review-verdict` artifact the review run uploads, never from
comment text, and only a review that finished on the pinned model records one. A re-review
that never finished leaves the status pending, and one that ends silently after a Request
changes keeps it failing. The label counts only when a person with
write, maintain or admin access added it last. A PR opened by `GITHUB_TOKEN` (auto-fix) gets
no review and no status until a human pushes to it or changes a label.

## 2. `claude-run.yml` — reusable runner (not triggered directly)

Called by the three *conversational* jobs (pr-review, pr-comment, issue-handler). Centralizes
checkout + diff generation, **retries** the intermittent upstream install crash, and verifies
Claude produced output. Kept in a separate file for security: on fork PRs GitHub reads it from
trusted `main`, so a malicious PR can't tamper with the credential-holding step.

## 3. `claude-audit-rotation.yml` — one proactive audit a night

The only scheduler for the three proactive audits below. At 10:13 UTC (03:13 PDT / 02:13 PST)
it dispatches **one** of them, picked by `days since 1970-01-01 mod 3`, so each runs every
third night. Running all three every night spent the Claude subscription's weekly cap mid-week.
Adding an audit means appending it to `ROTATION` in `scripts/audit/audit_rotation.py`.
The dispatch waits out a GitHub API rate limit (up to about an hour), then confirms the audit's
run actually started; if it can't, the rotation job fails and opens an issue.

Each audit then scopes itself from its own last **successful** rotation run, so a night lost to
the usage limit is covered on that audit's next turn. The code audit resolves that window per
reviewer lens (each lens uses its own last completed run and deep sweep); the walkthrough walks
the guides that waited longest. Before any lens starts, each audit probes Claude once and stops
with the account and reset time in its summary if the probe is refused, and writes
`recent-changes.md` (what merged since its last run, with PR titles) for the lenses to read. All
three also read `scripts/audit/missed_bug_classes.md`, the bug classes audits keep missing;
refresh it monthly with `python scripts/audit/miss_analysis.py`.

Run any audit on demand with `gh workflow run <file>`; see what tonight would run with
`gh workflow run claude-audit-rotation.yml -f dry_run=true`.

## 4. `claude-nightly-audit.yml` — proactive static code review ("Claude Code Audit")

Every third night. Each reviewer lens reviews everything merged since that reviewer last
completed a run, plus a whole-codebase sweep when that reviewer's last successful deep sweep is
over 8 days old (every third turn). A lens cut off by its turn ceiling fails its job after
uploading findings, so only that reviewer rolls back next turn; synthesis still files partial
findings. Repeated deep-sweep cutoffs back off to a capped normal window and retry deep after the
backoff window. The recent-changes commit list receives the same per-reviewer `since` bound, so a
backed-off reviewer does not keep extending its commit list from the older completed SHA. Fans out
one **read-only** Claude job per dimension: **correctness (the "fail
loudly" rule), docs, tests, features**. Then files **one issue per defect**, labelled
`weekly-audit`, deduplicated against the whole open backlog. The run summary goes to the job
summary, not an issue. New issues marked auto-fixable go straight to the auto-fix job, up to 5 a
run, and a human reviews the PR it opens. Others wait for a maintainer to add the `bug` label.

## 5. `claude-security-audit.yml` — proactive security review

Every third night, security only. A semgrep pass (Python, TypeScript, Go and the workflows
themselves) plus a Claude taint/authz pass that re-verifies every `# noqa: S*` / `# nosec`.
Findings go to the private **Security → Code scanning** tab, never a public issue;
high-severity ones ping @kovtcharov-amd. Each night's Claude upload carries forward the
alerts that run didn't re-report, so an alert closes only when its file is deleted or a
maintainer dismisses it — never because one night's sample missed it.

The semgrep pass keeps packs `p/python`, `p/security-audit`, `p/secrets`, `p/typescript`,
`p/golang` and `p/github-actions` over `src hub tui installer scripts util
.github/workflows`. Noise is silenced by two mechanisms. Two rules are excluded rule-wide
by full namespaced id via `--exclude-rule` (semgrep silently matches nothing on a short
id): `logger-credential-leak`, whose flagged sites log metadata (provider, agent, path,
token counts, expiry, exception text) and never a credential value, and
`dynamic-urllib-use-detected`, an audit-tier inventory rule that fires on any non-literal
URL and so carries no taint signal. The other three tuned rules stay active and are
suppressed only at verified sites with inline `# nosemgrep: <full rule id> -- <reason>`
comments (16 sites at tuning time): `insecure-file-permissions` (9 sites: `0o700` private
dirs, plus one intentional `0o755` cross-user lock queue directory whose entry files are
created `0600`), `request-with-http` (2 sites, both loopback only: the localhost API
health check and the daemon client bound to `127.0.0.1`), and javascript
`detect-child-process` (5 sites, array-form spawns with `shell: false` explicit or the
Node default, on resolved or internal binaries). At tuning time the two mechanisms
silenced 106 findings together (90 rule-wide plus 16 inline). Deliberately NOT silenced:
`use-defused-xml` and `use-defused-xml-parse`, because current sites include real XML
parses of feed and document input; only the scorecard JUnit builder is build-only, and no
path-scoped semgrep exclusion separates it from the parse sites.

That split is the guardrail. The two rule-wide exclusions also hide future findings of
those two rules, which is accepted for the audit-tier logging and URL inventory rules
(CodeQL's `py/clear-text-logging-sensitive-data` still covers the credential-logging
case). The three inline-suppressed rules still report every new site, so a new `0o777`
chmod, a non-loopback `http://` call or a `shell: true` spawn is still flagged; do not
convert them to rule-wide exclusions, and do not widen any exclusion to chase the count
down. An open alert should mean something, and a count below the genuine baseline means
the config went too far. Two scope boundaries: `tests/` is not a semgrep target (test
fixtures assert on substring matches, e.g. the hostname cases in
`tests/unit/test_memory_discovery.py`, whose production counterpart parses the hostname
with `urlparse` in `discovery.py`), and the incomplete-url-substring, polynomial-redos
and clear-text-logging clusters are CodeQL queries rather than semgrep rules, so semgrep
tuning alone cannot clear them; there is no CodeQL workflow or config in this repo to add
a path filter to. To re-verify, run the workflow's semgrep command locally with
`--json --output` on the unchanged and tuned trees and compare counts by `check_id`; in
CI the job runs only on `workflow_dispatch`, so the after-state is visible only on the
next dispatch against `main` after merge.

## 6. `claude-weekly-doc-walkthrough.yml` — live "act like a real user" ("Claude Doc Walkthrough")

The code audit only *reads* code; this one *runs* GAIA. Every third night, on a self-hosted
Windows Strix Point runner, it walks ten doc guides' commands for real (fresh venv, isolated
config, dedicated Lemonade port) to catch cold-start bugs invisible to source review. Guides a
recent merge changed go first, then the least recently walked, so every guide comes round about
every nine days. One Claude session executes, a separate one judges the transcript, and a
synthesis step files one issue per defect.

## 7. `claude-auth-canary.yml` — monthly health check

All Claude jobs use an OAuth token that expires ~yearly and fails *silently* (jobs go green but
post nothing). Once a month this runs a trivial prompt on **both** accounts; if either token is
rejected, or both are out of quota, it opens a tracking issue with fix steps — turning a silent
multi-week outage into a notification. Probing both matters because the failover in §8 would
otherwise hide a lapsed token behind the other account.

## 8. Two accounts, picked per job at run time

CI holds two subscription tokens: `CLAUDE_CODE_OAUTH_TOKEN` (primary) and
`CLAUDE_CODE_OAUTH_TOKEN_SECONDARY` (backup). Nothing is stored about which one is current. Each
job asks:

- **Primary answers:** the job uses it.
- **Primary out of quota:** the job uses the secondary if it answers, with a warning naming
  the primary's reset time.
- **Both out of quota:** the job fails before doing any work, naming both reset times.
- **A token is rejected:** the job fails naming the secret to rotate. A bad credential never
  moves a job to the other account, because that would hide it.

Moving back to the primary needs nothing: the next job probes it first.

"Out of quota" means the refusal says so ("You've hit your limit", "usage limit
reached", "weekly limit", a 402, and so on). The phrases live in one list,
[`src/gaia/eval/claude_refusal.py`](https://github.com/amd/gaia/blob/main/src/gaia/eval/claude_refusal.py),
which the picker, the eval runner and `claude-run.yml` all use; a unit test fails if
`claude-run.yml`'s copy drifts. A bare per-minute 429 (`rate_limit_error`) is throttling
on an account that still has quota, so it never moves a job to the other account.

How each workflow asks:

| Where | How |
|-------|-----|
| Single-job workflows (auto-fix, Lemonade bump, patch release, skill review, the evals) | The [`claude-credential`](https://github.com/amd/gaia/blob/main/.github/actions/claude-credential/action.yml) action probes with a one-word prompt and reports a label (`primary`, `secondary`, or `none` when neither token is set and `ANTHROPIC_API_KEY` is used). The workflow picks the secret by that label, so no token is written to an output. |
| The three audits | Their gate job runs the action once and exports the label; every lens and synthesis job reads it. |
| `claude-run.yml` (reviews, replies, triage) | Inline: it runs on the primary and, if refused with quota wording before reaching a model, once more on the secondary. A run that reached the model is never retried, because replies post through `gh` mid-run and could post twice. It cannot use the action, because it checks out fork code and a local action would be read from that checkout. |
| `gaia eval agent` (long eval lanes) | Starts on the probed account with the other as `CLAUDE_CODE_OAUTH_TOKEN_BACKUP`. If the first runs out mid-run, the runner switches once, re-runs the scenario that was cut off, and prints `[ACCOUNT SWITCH]`. |

**When both accounts run out mid-eval,** the runner stops starting scenarios and keeps what
finished. `scorecard.json` gets a `partial` block (`partial: N of M ran, stopped because both
Claude accounts are out of quota (...)`), and every unstarted scenario is `NOT_RUN`, never a
pass, fail or zero score. The collect, compare and upload steps still run, so the partial
scorecard is uploaded. `--compare` leaves `NOT_RUN` scenarios out of regressions and progress
and prints `[INCOMPLETE]`. The integrity gate fails the job whatever `enforce` says, so a
partial run is never read as a full one. Resume it with the `gaia eval agent --resume` command
the log prints.

Setup, once:

```bash
# Signed in to the second account:
claude setup-token
gh secret set CLAUDE_CODE_OAUTH_TOKEN_SECONDARY --repo amd/gaia
```

---

## Key facts worth knowing

- **Auth:** all jobs prefer a subscription OAuth token over a billed API key: the primary
  account's `CLAUDE_CODE_OAUTH_TOKEN`, or `CLAUDE_CODE_OAUTH_TOKEN_SECONDARY` when the primary
  is out of quota (see §8). They fall back to `ANTHROPIC_API_KEY` only when neither token is
  set. An OAuth token
  cannot authenticate a direct SDK call, so anything that judges through the Anthropic SDK has
  to route the token through the `claude` CLI instead — that is what
  `gaia.eval.judge_client` does for the email evals (drafting / action-item / briefing). A judge
  still wired straight to the SDK needs `ANTHROPIC_API_KEY`.
- **Fork safety:** fork-facing jobs run under `pull_request_target` (base-repo permissions).
  Safe because they only *read* code and *post* comments — **never execute PR code** (no
  `pip install` / `npm install` / build). Don't add steps that run checked-out code.
- **Modes:** jobs run in *automation* mode (`prompt` input), not tag mode (which has an
  upstream bug that silently ignores `--model`).
- **Shape overall:** `claude.yml` = reactive assistant → `claude-run.yml` = shared secure
  runner → audit rotation (code audit, security audit, doc walkthrough, one a night) =
  proactive coverage → canary = keeps it all from dying silently → per-job account pick = keeps
  it running when one subscription runs out.
