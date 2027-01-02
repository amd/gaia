---
name: pr-backlog-triage
description: "Interactively clear a backlog of open amd/gaia PRs to zero (or to a short, justified human-review list) by fanning out one isolated subagent per PR. Use when the user asks to 'audit open PRs', 'triage the backlog', 'fix CI and merge what's safe', or similar — not for reviewing a single named PR someone just opened (that's a normal review), and not for the scheduled nightly audit workflow (see weekly-audit-patterns, a different, automated lens)."
---

# PR Backlog Triage

Clears a standing backlog of open PRs by dispatching worktree-isolated subagents, round
after round, until nothing mergeable is left open. It's a loop: new PRs land, held PRs come
back with fixes, and CI sometimes breaks under the whole batch. Budget for several rounds.

## Guiding rule: spend as little maintainer attention as possible

The maintainer's attention is the scarcest resource, so agents resolve everything they can.

- **A fixer fixes the gap.** When a PR has a fixable gap, a fixer pushes the fix to its branch
  (a contributor's branch only when `maintainerCanModify` is true; otherwise one precise
  comment), then an independent verifier re-verifies and merges. The fixer never merges.
- **Escalate only genuine decisions:** product or scope calls, security policy, a final-release
  tag, conflicting instructions, or something no agent can resolve. Never for routine holds,
  CI flakes, conflicts or review findings an agent can fix.
- **When escalating,** ask one plain question with a recommended answer, batch the questions,
  and report outcomes in a few lines, not status narration.

## A round, in order

1. **Sync** your worktree to `origin/main` (below).
2. **Find work** with the search API: every open PR and issue with no milestone **or** no
   assignee (`no:milestone`, `no:assignee`), plus PRs updated in the last 2 hours. Approve held
   workflow runs after checking the head diff for workflow changes.
3. **Set metadata** on every new PR and issue, not only the ones you work: an assignee and a
   milestone picked by complexity and importance (see "Milestones, labels and assignees"),
   plus labels. A new item never leaves a round unassigned or without a milestone.
4. **Verify** each PR in its lane (merge bar, fast lane, express lane).
5. **Merge** what passes, by the recipe in "Fixers and verifiers".
6. **Cut an RC** when meaningful fixes landed and the last publish finished.
7. **Report** the held list (see "End state").

## Sync to `origin/main`

A stale worktree produces false reports: a bug "found" that a merged PR already fixed, or a
fix that looks broken because its test hasn't landed. Do this at the start of every round:

```bash
git fetch origin main
git log --oneline HEAD..origin/main | wc -l   # non-zero means you're behind
git merge --ff-only origin/main               # fails loudly instead of rewriting history
```

## Fixers and verifiers

Every agent is exactly one of two roles:

- **Fixer:** may push commits, resolve conflicts and file follow-ups. Never merges. When a PR
  has merge conflicts and the fixer can push to its branch, it merges `main` in and pushes the
  resolution itself; a comment asking the author is only for a branch it can't push to.
- **Verifier:** changes nothing on the PR. May merge.

A fixer that pushed anything, including a non-mechanical conflict resolution, hands the PR to
a verifier. A self-merge skips the only independent check.

**Merge recipe:** `gh pr merge N --squash --match-head-commit <sha>`, where `<sha>` is the
head you verified. If `main` has a merge queue, go through it and re-check `state`/`mergedAt`
afterwards, since a queued merge can still fail.

**Never `--admin`.** An admin merge skips the queue's re-test and has turned `main` red
before. Failing tests are handled by the "Bias to velocity" rule below, through the merge
queue.

## The merge bar

For maintainer and bot PRs, the review bot's verdict plus CI is the gate; velocity comes
first, so don't re-review what the bot cleared. A bot PR usually has no verdict:
an independent reviewer stands in. Outside contributors' PRs need a line-by-line
security review first; report a vulnerability privately to the maintainer, never in a comment.

- **The review approves** (`Approve` or `Approve with suggestions`, on any recent head),
  every red handled per "Bias to velocity" below, no conflicts: **merge**.
- **Stale "Request changes":** a clean push often gets no fresh verdict. Confirm each requested
  item yourself, then add `review-override` (the verdict status otherwise stays red). If one
  is still open, leave one precise comment naming it and move on.
- **Bias to velocity: a failing test doesn't hold a reviewed PR.** Completing PRs beats waiting
  for a perfect run; a fix can follow.
  - **Unrelated reds never block.** That covers a failure that reproduces on bare
    `origin/main`, a known flake, an infra/installer/hardware lane, or a network or
    rate-limit error. Read the log to decide, merge, and make sure an issue or fix PR names
    the failure.
  - **A red in the PR's own area:** fix it on the PR if the fix is small. Otherwise merge and
    open the follow-up fix PR right away.
  - **The exceptions:** a failure that would break `main` for everyone (build, lint, a release
    gate) or risks security or user data, and a test job that never ran. Fix the first two
    first. Re-run the third.
  - **Pending checks don't hold a reviewed PR:** the merge queue re-runs CI before it lands.
- **"Known flake" means recorded, not remembered:** the test is `flaky` in a recent nightly
  `flaky-report` (`flaky_rerun.yml`) or carries a `quarantine(issue=N)` marker. A new flake
  gets an issue before it is waved through; see "Flaky tests" in `docs/reference/dev.mdx`.
- Model-behaviour changes still need eval evidence (dispatch item 6).

## Finding the work

- **Use the search API, not `gh pr list`,** which can return stale data:
  `gh api "search/issues?q=repo:amd/gaia+is:pr+is:open+no:milestone" --paginate`.
- **Compute time windows, never type them:** `date -u -d '2 hours ago' +%Y-%m-%dT%H:%M:%SZ`.
  A hand-typed timestamp in the wrong timezone hides PRs.
- **Check our bots' PRs every round;** nobody else finishes them. See "Bot PRs" in
  [`contributor-triage`](../contributor-triage/SKILL.md).
- **Approve held fork or bot runs** (`python util/triage_scan.py` lists them first) only after
  reading the head diff. If it touches `.github/` or an installer, flag it to the maintainer
  instead. Skip superseded runs; they only burn quota.

## Order of work

1. **Third-party bug fixes**, each with a full security review.
2. **Maintainer and bot bug fixes.** Fast-lane the small, low-risk ones.
3. **Ready features.** An approving review and addressed comments merge like anything
   else, with reds handled by "Bias to velocity".

The maintainer's own asks outrank other work at the same impact.

## Fast lane for small fixes

Batch small fixes about 12 to one verifier, grouped by area, duplicate pairs first. It merges
only clean PRs, closes the weaker PR of a duplicate pair, and pushes nothing (a mechanical
keep-both conflict in tests, locale files or a CHANGELOG excepted). A PR that isn't ready goes
to a fixer with the exact blocker, then back to a verifier.

## Express lane for low-risk bug fixes

When the maintainer asks to land bug fixes fast, a verifier merges without the fast-lane batch
once **all** of these hold:

- a `fix…` PR, not a draft, mergeable with no conflicts beyond a mechanical keep-both;
- ~300 product-code lines or fewer (tests, docs, CHANGELOG and eval scenarios don't count);
- the bot's latest verdict approves, or every requested item is confirmed fixed and
  `review-override` is added; every 🟡 (including `Follow-up:` items) is fixed or filed and no
  human thread is open;
- every red is handled as the merge bar's "Bias to velocity" rule says. Checks still running
  don't hold it, since the merge queue re-runs them.

Not low-risk, so not this lane: security or permission gating, install/setup, credentials,
model-behaviour changes, and outside contributors' PRs before their security review. A bot
approval doesn't clear a PR on your hold list; check the list first.

## Keeping the backlog moving

- **Mark bot drafts ready** when they pass the bar (auto-fix now opens its PRs ready; older ones may still be drafts). Close one whose fix already landed or that
  a maintainer PR covers.
- **Fix `main` before the PRs.** The same test failing on many unrelated PRs is broken on
  `main`: fix it once in its own PR. The other PRs keep merging past that red, and pick up
  the fix when `main` is next merged in.
- **Merge `main` in; never rebase or force-push** a maintainer or contributor fork. Diff the
  merge against `origin/main` for every file it touched so a bad resolution can't revert
  another PR's tests.
- **A PR held only for in-app evidence** (screenshot, packaged-build replay) waits for the
  maintainer or slips a patch. It never blocks the RC.
- **Stacked PRs land into their base in order.** After each merge, update the next PR from the
  base and re-resolve conflicts. Merge `main` into the base before it goes to `main`.

## Verification

- **Cap fix-then-verify loops at about 3 rounds**, then escalate one question with the exact
  trade-off and a recommendation. When each patch trades one bug for another, change approach.
- **Heuristic and answer-check changes:** run branch and `main` over a corpus. A new false
  positive blocks; misses `main` also has go in one follow-up issue.
- **Security fixes:** a new false refusal of common usage blocks, the same as a bypass.
- **Check the fix closes its linked issue:** reproduce the issue's repro or "Done when", not
  just the PR's own tests.
- **Model-visible text** includes injected notes, status lines and tool-result wording, not
  just prompts and docstrings; changes there are model-behaviour changes.

## Evals for model-behaviour PRs

- Dispatch `eval_flagship.yml` on the PR head **and on `main` in the same window**, then
  compare scenario by scenario. A fork head needs an `eval/pr-<N>` mirror branch in `amd/gaia`;
  delete it afterwards.
- Re-run every PASS→FAIL once; re-run repeat failures on `main` too. Failures `main` shares
  aren't the PR's.
- Batch small model-visible PRs onto one `eval/batch-…` branch. For risky changes run the smoke
  tier first, the full tier only if smoke passes.
- Ignore the baseline-compare step's red when it only reflects a harness or model label
  mismatch.
- Evals and the review bot share the Claude quota; when it's out, schedule re-runs for the
  reset instead of retrying.

## Machine and tool hygiene

- **At most 3 subagents at a time**, each working its PRs one at a time; queue the rest.
  Overloading the machine with parallel builds crashes it.
- **Verify from the diff and CI.** Run tests for every source module the PR changes, with
  pytest capped at `-n 4`; no local C++/Go/Electron builds, Playwright or full suites.
- **Tests run with a temp `HOME` and `LEMONADE_BASE_URL=http://127.0.0.1:1`**, so they can't
  touch real config, credentials or a live model server. The root `conftest.py` pins imports
  to the checkout under test.
- **Wrap every `gh` call in a timeout;** when GraphQL times out, fall back to the REST or
  search API.
- **Poll CI from a background script** at 200 s or longer, never a long foreground wait.
- **Rate-limit reds** on label, verdict, CodeQL or test-selection jobs mean tests never ran.
  Re-run them.
- **Never `git config` or `git stash`** (worktrees share both), **never kill processes by
  name** (stop only PIDs you started), and remove only worktrees you created, by exact path.

## Per-PR subagent dispatch

One `Agent` call per PR or small batch of related PRs, `isolation: "worktree"`, at most 3 at
once. Each prompt carries:

1. **The PR number, title, author, and the agent's role** (fixer or verifier).
2. **The sync-to-main step**, inline.
3. **Never block on an unrelated failure.** Root-cause every red from its log. If the PR's
   diff didn't cause it, say what it was in one line and move on; file an issue if it's real.
4. **Known non-blocking causes as shapes, not issue numbers** (numbers go stale and mislabel
   new regressions):
   - a `continue-on-error` smoke job failing on a platform-specific assertion unrelated to the
     PR's files, recurring verbatim across unrelated PRs;
   - the review bot skipping on a quota or auth error, which counts as "never ran";
   - a failure that reproduces identically on bare `origin/main`.
5. **Fork vs. same-repo.** Check `headRepositoryOwner` before assuming push access.
   Same-repo branches: a fixer may push; it then hands off to a verifier. A maintainer's fork:
   push to the fork remote, never to `amd/gaia`, never force. An outside contributor's fork:
   a fixer pushes only when `maintainerCanModify` is true, with an adversarial test and a
   comment crediting the contributor; otherwise one precise comment. A push to the wrong
   remote is deleted and redone.
6. **The eval gate.** A diff touching a system prompt, tool docstring, tool schema, tool
   registration, retry/recovery prompts, grounding logic or other model-visible text needs a
   real `gaia eval agent` (or `gaia eval tasks`) result before merge. Green CI without it is a
   hold. Draft language left in the body ("needs the eval run") means the gate isn't met.
7. **What to do:** read the diff, description and every comment (an old finding with no
   following commit is still open). Resolve conflicts additively. Root-cause each failing
   check from its log. Run the affected tests and lint. A fixer that pushed stops and hands
   off; a verifier merges by the recipe.
8. **Hold instead of merge** when a fix is incomplete: a confirmation that can approve more
   than it showed, a wrongly keyed cache, a half-closed leak, a race narrowed rather than
   closed, a doc deletion hiding a still-supported surface. A fixer closes the gap; hold only
   what no agent can fix, stating exactly what's missing.
9. **High risk:** over ~5k lines, cross-cutting, security-sensitive, or stacked. Bring it to a
   clean, green, conflict-free state and hunt bugs, but it never rides a patch milestone and
   never merges without the maintainer's explicit sign-off.
10. **Security-sensitive PRs** (permission prompts, confirmation gating, path scope) get a
    fail-closed trace: on timeout, on a malformed answer, when an answer to a different prompt
    arrives late, and whether a grant can be wider than what the user was shown.
11. **Public text:** no eval scores, costs, token or time figures, or task ids in PR bodies,
    commits or comments. Pass a custom `--body` when the PR body carries figures, and
    `--subject "<title> (#N)"` for AI-tool-prefixed titles. No AI attribution anywhere.

## What a subagent should still do when holding

Post the finding as a PR comment unless something already says it. A real bug unrelated to the
PR (a red on bare `main`, a stale pinned test) gets its own small fix PR or an issue, after
checking another subagent hasn't already filed it.

## Community PRs

Outside contributors' PRs come first each round, get a line-by-line security review, and get
the `community` label. A fixer pushes to their branch only when `maintainerCanModify` is true
(see dispatch item 5); otherwise leave one friendly, precise comment saying what's missing. When a bot
autofix duplicates a contributor's open PR, keep the contributor's and close the bot's with a
pointer. Engage per `github-issue-response` → *Community engagement*; the coordinator thanks
contributors only after their work lands.

A PR wiring in an outside company's product gets the `third-party integration` label and is
vetted per `../../../REVIEW.md` → "Third-party integrations".

## Re-verifying a held PR

A new commit on a held PR doesn't mean the hold is fixed. Re-read the diff and re-check the
specific claim; follow-ups often address a superficially similar but different concern.

## Closing issues and PRs

Close only clear duplicates ("Duplicate of #N", oldest kept open, repeats linked) or issues
`main` clearly fixes ("Fixed by #N"), after reading the code. Close a superseded PR with a
pointer. Anything less certain stays open.

## Milestones, labels and assignees

Every PR and issue a round touches leaves with a milestone, labels and, where below says so, an
assignee. Impact/size/risk definitions live in the maintainer's release rubric.

- **Assign the maintainer** to issues being actively worked: in the release being cut, with an
  open fix PR or a running agent or eval, release blockers, and issues the maintainer filed.
  Bot-filed issues get the maintainer only at p0 or p1.
- **Assign PRs to their author** when the author is a collaborator; otherwise assign the
  maintainer, so no PR is left unassigned. Outside contributors can't be assigned; never
  assign them issues they didn't open.
- **A PR takes its issue's milestone.** One that says `Closes #N` gets that issue's milestone;
  one with no issue gets a milestone by the rules below.
- **Label** with a type (`bug`, `enhancement`, `documentation`, `tests`, `ci`), an area and a
  priority. `p0` means actively worked right now, not "important".
- **Milestone:** the release being cut takes only release blockers and near-ready important
  fixes. Small high-impact fixes (wrong answers, data loss, broken install, security, crashes,
  common-path failures) go in the next patch; larger or riskier ones in the patch after;
  polish later; CI, tests, docs and deps in the engineering milestone; features in the minor
  release matching their theme. A small, self-contained, ready feature may ride the next
  patch; high-risk work never does.
- An issue and its fix PR share a milestone. A merged PR moves to the milestone of the release
  it ships in. Something raised more than once is p1 in the release being cut unless it's a
  large feature.
- Re-check each round: pull a PR forward when ready, push it back one milestone when stalled
  over a week. Mark a release blocker only for a genuine ship-stopper.
- **When a release ships,** rename the remaining milestones forward to the next version
  numbers.

## Release candidates

Cut the next RC once meaningful fixes merged since the last one and the previous publish
finished. Re-run a transient publish failure once. Never tag a final release without the
maintainer's explicit yes.

## Working alongside other sessions

Claim work by number before starting, skip what another session claimed, never push to a PR it
owns, and tell it when you merge something in its area.

## End state

A round is done when every open PR is merged or held with a specific, re-checked reason.
Report outcomes in a few lines: what merged, then the held list one line per PR grouped by
reason (eval gate unmet / waiting on author / needs a maintainer decision), with any
questions batched at the end, each with a recommended answer.
