---
name: pr-backlog-triage
description: "Interactively clear a backlog of open amd/gaia PRs to zero (or to a short, justified human-review list) by fanning out one isolated subagent per PR. Use when the user asks to 'audit open PRs', 'triage the backlog', 'fix CI and merge what's safe', or similar — not for reviewing a single named PR someone just opened (that's a normal review), and not for the scheduled nightly audit workflow (see weekly-audit-patterns, a different, automated lens)."
---

# PR Backlog Triage

Clears a large, standing backlog of open PRs by dispatching one worktree-isolated
subagent per PR, in parallel, repeatedly, until nothing mergeable is left open. This
is a *loop*, not a one-shot pass: new PRs land while you're triaging the old ones,
PRs you held come back with fixes, and CI itself sometimes breaks underneath the
whole batch. Budget for several rounds in one sitting.

## Before the first round: sync to `origin/main`

A worktree's local `main` can silently fall behind `origin/main` by dozens of commits
— nothing here force-pushes or rebases your worktree, so staleness only clears when
you fetch. Running tests or reproducing a bug against a stale worktree produces a
false report: a bug "found" that a merged PR already fixed, or a fix that looks
broken because the test it needs hasn't landed yet. Check and fast-forward before
trusting any local result:

```bash
git fetch origin main
git log --oneline HEAD..origin/main | wc -l   # non-zero means you're behind
git merge --ff-only origin/main               # safe: fails loudly instead of rewriting history if it can't fast-forward
```

Re-run this at the start of every round, not just once — rounds in this loop can span
hours, and `main` moves fast when several PRs merge per round.

## The merge bar: review verdict, comments, CI

Velocity comes first, so the review bot's verdict plus CI is the gate. Don't re-review a PR
the bot has already cleared.

- **The review approves** (`Approve` or `Approve with suggestions`, on any recent head), CI
  is green or every red is unrelated (below), and there are no conflicts: **merge**. No
  extra deep review, no local reproduction.
- **The review requested changes:** check each requested item against the commits that
  followed. When all of them are addressed, merge. A clean push often gets no fresh verdict,
  so an old "Request changes" can stay the latest; confirming the items yourself is enough.
  If one is still open, leave one precise comment naming it and move on.
- **Unrelated failing tests don't block.** A failure is unrelated when it reproduces on bare
  `origin/main`, is a known flake, is an infra, installer or hardware lane, or is a network
  or rate-limit error on a non-test job. Read the log to decide. Never merge past a failure
  in the PR's own area, or past a test job that never ran.
- **Outside contributors' PRs always get a line-by-line security review** before merging,
  whatever the bot says. Report a vulnerability privately to the maintainer, never in a PR
  comment.
- Two gates still hold: an LLM-behaviour change needs eval evidence (dispatch item 6), and an
  agent that pushed code to a PR never merges it (see "Verification").

## Finding the work each round

- **Use the search API, not `gh pr list`.** On some machines `gh pr list` returns stale data.
- **Sweep every open PR with no milestone**, whatever its age:
  `gh api "search/issues?q=repo:amd/gaia+is:pr+is:open+no:milestone" --paginate`.
  An unmilestoned bug fix is still a bug fix that needs completing.
- **Compute time windows, never type them.** Use `date -u -d '2 hours ago' +%Y-%m-%dT%H:%M:%SZ`.
  A hand-typed timestamp with the wrong timezone once hid 50+ PRs behind "quiet" rounds.
- **Approve every held fork or bot workflow run** (`gh run list --status action_required`)
  after checking the head diff doesn't touch `.github/` (see "Infra realities").

## Order of work

1. **Third-party bug fixes first**, each with a full line-by-line security review.
2. **Maintainer and bot bug fixes.** Fast-forward the small, low-risk ones.
3. **Ready features.** A feature with an approving review, addressed comments and green CI
   merges like anything else.

## Milestones

Place every PR and issue by **importance, readiness and risk**:

- **Small, high-impact bug fixes** go in the next patch. "High impact" means wrong answers,
  data loss, broken install or setup, security, crashes, or common-path failures.
- **Larger or riskier important bug fixes** go in the patch after.
- **Nice-to-have fixes and polish** go in a later patch.
- **CI, tests, docs and dependency work** goes in the engineering milestone.
- **Features** go in the minor release that matches their theme. High-risk features never
  ride a patch: big stacks, cross-cutting changes, and anything that changes defaults for
  every user.
- A small, self-contained, ready feature may ride the next patch.
- Re-check each round. Pull a PR forward when it becomes ready; push it back one milestone
  when it stalls for over a week.
- **Merged PRs move to the milestone of the release they ship in**, so the release notes
  pick them up.
- Mark a release blocker only for a genuine ship-stopper.

## Release candidates

Cut the next RC once meaningful fixes have merged since the last one and the previous
publish has finished. Re-run a transient publish failure, such as a runner network outage,
once. Never tag a final release without the maintainer's explicit yes.

A PR that wires in an outside company's product gets the `third-party integration` label and
is vetted per `../../../REVIEW.md` → "Third-party integrations".

## Fast lane for small fixes

Batch small fixes about 12 to a reviewer-merger agent, grouped by area, duplicate pairs
first. That agent:

- merges only clean PRs. It wrote nothing, so it is the independent verifier.
- closes the weaker PR of a duplicate pair.
- pushes no fixes. Anything not ready goes in a NOT-READY report, naming the exact blocker
  and the fix needed, for the maintainer. The one exception is a mechanical keep-both
  conflict in tests, locale files, or a CHANGELOG.

## Express lane for low-risk bug fixes

When the maintainer asks to land a backlog of bug fixes fast, merge a PR without the fast
lane's verifier pass once **all** of these hold; the review bot's approval stands in for it:

- it's a bug fix (`fix…` title), not a draft, and **mergeable** with no conflicts. A
  conflict beyond a mechanical keep-both in tests, locale files or a CHANGELOG sends it to a
  separate verifier, because whoever resolves it can't also merge it. The same holds for any
  commit the merging agent pushed: an agent that changed the PR never takes this lane;
- the product-code change is small, **~300 lines or fewer**. Tests, docs, CHANGELOG and
  eval scenarios don't count toward the size;
- the review bot's **latest verdict approves** (`Approve` or `Approve with suggestions`),
  **or** it requested changes and you've confirmed each requested item is fixed in a later
  commit (re-adding `ready_for_ci` for a fresh verdict is optional). Every comment is
  addressed: each 🟡 it raised (including `Follow-up:` items) is fixed or filed, and no
  human review thread is open;
- no check is still running, and every **failing check is unrelated**:
  - an infra lane: setup journeys, installers, hardware;
  - a network or rate-limit failure on a non-test job (a test job that didn't run is
    re-run, never skipped);
  - a known flake;
  - a failing test that fails the same way on bare `origin/main`.

  Read the log to decide; never judge by the job name alone.

Anything that breaks a condition, touches security or permission gating, or is
LLM-behaviour-affecting skips this lane and goes through the merge bar above: an
LLM-behaviour change still needs eval evidence (item 6 of the dispatch list), and a security
one gets the fail-closed trace in item 10. An outside
contributor's PR gets its line-by-line security review before it can take this lane.
A bot "Approve" doesn't clear a PR you've already held for a known blocker; keep a hold list
and check it first. A held contributor PR once merged on the bot's approval alone and
shipped a known bug.

Keep the backlog moving:

- **Approve waiting CI runs** on every open PR's current head. Skip superseded runs, which
  only burn quota. Forks follow the approval rule in "Infra realities".
- **Mark bot drafts ready** when they pass the same bar. Close a bot draft whose fix
  already landed on `main`, or that a maintainer PR covers.
- **Fix `main` before the PRs.** When the same test fails on many unrelated PRs, it's broken
  on `main`. Fix it once and have a separate verifier merge it ahead of the batch, then
  merge `main` into the held PRs so CI re-runs against the fix.
- **On a maintainer fork, merge `main` in;** never rebase or force-push. Several PRs that
  edit the same docs paragraph will keep conflicting; order their sentences once so each
  later merge only adds.
- **A PR held only for in-app evidence** (a screenshot or packaged-build replay) waits for
  the maintainer or slips to the patch release. It never blocks the RC.

## Verification

- **Never self-merge.** An agent that authored a PR's final commits must not merge it; a
  separate verifier does. A fix-and-merge shortcut once let 4 regressions land, and only an
  independent post-merge review caught them.
- **Cap fix-then-verify loops at about 3 rounds**, then hold for the maintainer with the
  exact trade-off. When each patch trades one bug for another, change approach (e.g. a
  linear tokenizer plus a differential corpus test against `main`, not another regex).
- **Heuristic and answer-check changes:** the verifier runs branch and `main` over a corpus.
  Any new false positive blocks the merge. Misses that `main` also has don't block: file
  them as one follow-up issue and merge.
- **Security fixes:** a new false refusal of common usage blocks the merge, the same as a
  bypass.

## Infra realities

- **The repo's `GITHUB_TOKEN` API budget runs out under heavy merge volume.** Rate-limit reds
  on label, verdict, CodeQL, or "Select unit tests" jobs don't block the merge, but they mean
  the tests never ran. Re-run them; never merge past a test job that didn't run.
- **`main` has no required status checks**, so the merge queue doesn't gate. Wait for the
  PR's own CI yourself.
- **Keep the PC's load low.** Run at most **3 background agents at once** and queue the rest.
  Agents verify from the diff and CI results. They run only the test files a change touches,
  with local pytest capped at `-n 4`, and never local C++/Go/Electron builds, Playwright,
  or full suites. Overloading a laptop with parallel local builds shut it down twice.
- **Evals:** dispatch `eval_flagship.yml` on the PR head and on `main` for the affected
  categories. If the head is on a fork, push it to an `eval/pr-<N>` branch and delete that
  branch afterwards. Compare per scenario, re-run any lone PASS→FAIL before trusting it,
  and ignore the baseline-compare step's red when it only reflects a harness or model label
  mismatch. Until CI can score gaiacpp and gaiacode, their model-facing changes merge on
  review plus green CI and are validated in RC testing.
- **Approving a fork's CI run:** read the head diff first. If it touches `.github/` or an
  installer, flag it to the maintainer instead of approving.
- **A clean push gets no new verdict.** The bot's per-push re-review is silent unless it finds
  a regression, so an old "Request changes" stays the latest; remove and re-add `ready_for_ci`
  to get a fresh one.
- **Diff a merge from `main` against `origin/main`** for every file it touched, so a bad
  resolution can't silently revert another PR's tests.

## Per-PR subagent dispatch

One `Agent` call per PR, or per small batch of related PRs, `isolation: "worktree"`.
Run at most 3 at once (see "Infra realities"). Each subagent's prompt should carry:

1. **The PR number, title, and author** — enough that the agent doesn't have to
   guess what it's for from the diff alone.
2. **The sync-to-main step above**, inline — a fresh worktree needs it too.
3. **Never block a PR on a test failure unrelated to its change.** Root-cause every
   red check from its log. If the failure isn't caused by the PR's own diff — infra,
   a flake, a break already on `main`, a runner policy, a cancelled duplicate run —
   it doesn't hold the merge: say what it was in one line and merge. Only a failure
   in the PR's own area or caused by its changes blocks it. A red that's unrelated
   but real still gets an issue (see "What a subagent should still do"), but it
   never holds an unrelated PR.
4. **Known non-blocking CI causes, as categories, not hardcoded issue numbers.**
   Issue numbers for flakes get fixed and re-opened as the codebase moves; a skill
   that hardcodes "failure X is always issue #1234, ignore it" goes stale and
   becomes wrong in the opposite direction — treating a *new* regression as a known
   flake because it superficially resembles one. Instead, tell the agent the
   *shape* of a known flake and to verify by reading the actual job log every time:
   - A `continue-on-error: true` smoke-test job failing on a platform-specific
     assertion unrelated to the PR's own files (e.g. a POSIX-only check running on
     Windows, a macOS-only library conflict) — real flakes recur verbatim across
     unrelated PRs; confirm by reading the log, not by the job's name alone.
   - The automated PR-review bot skipping with a quota/auth error rather than
     posting a verdict — treat as "never ran," not a finding either way.
   - A failure that reproduces identically on bare `origin/main` with none of the
     PR's own changes present — proves the PR isn't the cause; still worth filing
     an issue if nothing already tracks it (see "What a subagent should still do"
     below).
5. **Fork vs. same-repo handling.** Check `headRepositoryOwner`/`headRepository`
   before assuming push access. Same-repo branches: push fixes directly. A
   maintainer's fork: push to the fork remote (`git push <fork-owner>-fork HEAD:branch`),
   never to `amd/gaia` directly, and never force. An outside contributor's fork: no code
   pushes (see "Community PRs"); merging `main` in is the only push. A push that ends up
   on the wrong remote (easy to do when a worktree still has `origin` pointed at the main repo)
   needs to be deleted and redone, not left stray.
6. **The eval-gating rule.** If the diff touches a system prompt, tool docstring,
   tool-call schema, tool-registration/availability logic, retry/recovery prompts,
   or verification/grounding logic, it's LLM-behavior-affecting and needs a real
   `gaia eval agent` (or `gaia eval tasks`) run with posted results before merge —
   per CLAUDE.md. A PR with a clean diff and green CI but no eval evidence for this
   category of change is a **hold, not a merge**. Draft-status language left in the
   PR body ("needs the eval run", "draft until...") after the PR left draft is a
   strong signal the author knows this gate is unmet — don't treat coming out of
   draft as the gate having cleared.
7. **What to actually do**, in order: read the diff, description, and every
   comment (not just the latest) — a bot review's finding from hours ago is still
   unaddressed if no commit followed it. Check fork status. Fix merge conflicts
   (additively — when two features touched the same lines, keep both, don't drop
   either side without understanding why it was there). Root-cause every failing
   check from the actual log, not the job name. Run the affected test suite with
   `PYTHONPATH` pointed at *this* worktree's `src/` + `hub/agents/*/python/` (an
   editable install elsewhere on the machine will otherwise silently test the
   wrong checkout — see `project_editable_install_wrong_worktree` in memory, or the
   repo's own root `conftest.py` pin for pytest specifically). Run lint. If you pushed
   any commit, stop there and hand the PR to a separate verifier (see "Verification");
   otherwise merge via `gh pr merge <n> --squash`, falling back to `--auto` when the
   repo's merge queue rejects a direct squash (`"! The merge strategy for main is set by the merge
   queue"` is the queue accepting it, not refusing it — re-check `state`/`mergedAt`
   afterward since a queued merge can still fail later and the PR stays open).
8. **When to hold instead of merge:** a real bug whose fix is still incomplete: a
   confirmation prompt that can approve a declined action's full scope without
   showing it, a cache keyed wrong, a leak path only half-closed, a race "narrowed"
   rather than closed, a doc deletion that hides a still-live, still-supported
   surface rather than reflecting an actual retirement. State the gap precisely —
   "what's missing before this can merge" — not just "needs more review."
9. **Large PRs (roughly >5k lines or a full subsystem rewrite):** resolve them to a
   clean, CI-green, conflict-free state and do the full conflict and bug-hunting work.
   Then they follow the same merge bar as anything else: an approving review, addressed
   comments, and green or unrelated-red CI. Size alone doesn't hold a PR, but one that is
   massive and complex and carries real risk is held, not merged, even with green CI.
10. **Security-sensitive PRs** (permission prompts, confirmation gating, path-scope
   enforcement, anything in the "ask before doing X" family) get the same
   fail-closed scrutiny every time. Trace what happens:
   - on timeout;
   - on a malformed answer;
   - when an answer to a *different* prompt arrives late;
   - whether a grant can be scoped wider than what was actually shown to the user.

   A real gap is a hold. When the mechanism checks out, it merges under the normal bar.
11. **Public text:** no eval scores, costs, token or time figures, or task ids in PR
    bodies, commits or comments. A squash merge copies the PR body into the commit, so
    pass a custom `--body` when the body carries figures. Commits titled with an AI-tool
    prefix (e.g. `claude:`) merge with a custom `--subject "<title> (#N)"`. No AI
    attribution anywhere.

## What a subagent should still do even when holding

Don't just report a finding and stop. Post it as a PR comment if nothing already
says it (a bot review that already caught the same thing doesn't need a duplicate).
If the finding is a real bug unrelated to the PR under review — a CI failure that
reproduces on bare `main`, a stale pinned test, a leftover reference to something
already deleted — fix it in its own small PR (or file an issue if it's bigger than
a one-commit fix) rather than letting it silently block every other PR in the
batch. Check whether another parallel subagent already found and fixed the same
thing before filing a duplicate — two subagents hitting the same shared-file break
independently is common in a big parallel batch.

## Community PRs

Third-party PRs come first in each round and get a line-by-line security review. Label them
`community` and assign the author.

Don't push code fixes to an outside contributor's branch unless the maintainer explicitly
asks for that PR; then credit the contributor in a comment. Merging `main` in, which is
mechanical, is fine; never rebase or force-push a fork. When a fix is needed, leave one
friendly, precise comment that says exactly what's missing.

When a bot autofix PR duplicates an outside contributor's open PR for the same issue, keep
the contributor's PR and close the bot's with a pointer. Engage with
their authors the way `github-issue-response` → *Community engagement* describes: selectively,
in a human voice, and never by restating their PR. Thank only after the contribution lands
(PR merged, reported bug fixed), with a short note unique to that person and work. Subagents
keep their PR comments about the review itself; the coordinator posts the thank-you after the
merge.

## Re-verifying a previously-held PR

When a round turns up a new commit on a PR you held last round, don't assume the
new commit fixes what you flagged — re-read the actual diff and re-verify the
specific claim. A plausible-looking follow-up commit sometimes addresses a
*different*, superficially similar concern (e.g. adds an unrelated optimization
instead of fixing the flagged correctness gap) and the original hold stands.

## End state

The loop is done for a round when every open PR is either merged, or held with a
specific, current, re-checked reason (not "needs review" — the *actual* blocking
fact). Summarize the held list for the user with one line per PR naming the
concrete reason, grouped by reason category (eval-gate unmet / incomplete fix /
security gap / review finding open / waiting on author), so a human can scan it in seconds rather
than re-deriving why each one is still open.

## Milestones, labels and assignees

Every open PR and issue a round touches leaves with a milestone, labels and, where the rules
below say so, an assignee. Metadata only: this never closes, comments or edits a body.

- **Assign the maintainer to issues being actively worked:** any open issue in the release
  being cut, any issue with an open fix PR or a running agent or eval, and any release
  blocker. Issues the maintainer filed are theirs too. Bot-filed issues get the maintainer
  only when they're p0 or p1.
- **Assign PRs to their author** when the author is a repo collaborator. Outside
  contributors can't be assigned; leave those PRs unassigned and never assign them issues
  they didn't open.
- **Label** with a type (`bug`, `enhancement`, `documentation`, `tests`, `ci`), an area, and
  a priority. `p0` means actively worked right now, not "important". Add `community` to
  every outside contributor's PR and issue.
- **Milestone** by the patch rubric: the release being cut only takes release blockers and
  near-ready important fixes; everything else goes to the next patch, the polish
  milestone, the engineering milestone (CI, tests, docs, deps), or a feature milestone. A
  merged PR moves to the milestone of the release it ships in. An issue and the PR that
  fixes it share a milestone.
