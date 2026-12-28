# Review Rubric

Tunable policy for automated PR review on `amd/gaia`. Edit this file to retune how the
reviewer prioritizes findings, how many nits it posts, and what it skips. It is the single
source of truth for review **severity**, the **nit budget**, and **length caps**.

This rubric pairs with the review workflow (`.github/workflows/claude.yml`): the workflow
delivers this file to the reviewer from the **base branch** and enforces the non-tunable
invariants itself — the security-escalation protocol (tagging @kovtcharov-amd) and the
GAIA architecture/convention checks. Keep those OUT of this file; they are defense-in-depth
and must not depend on this rubric loading. See `CLAUDE.md` → "How You Communicate"
for the shared voice this rubric builds on.

## Correctness first

Spend the attention budget on what can actually break a user or the codebase, in this order:

1. 🔴 **Correctness & safety** — real bugs (wrong logic, crashes, data loss), security
   issues, breaking changes to public API / CLI / REST, and silent-fallback violations.
2. 🟡 **Missing tests & architecture** — new logic shipped without tests, GAIA
   architecture/convention violations (also checked inline by the workflow), and a
   user-visible change shipped without **real-world evidence matched to its surface**
   (see "Real-world evidence" below).
3. 🟢 **Everything else** — style, naming, micro-optimizations, wording. This is the nit
   tier and is strictly capped (below).

A PR with one real 🔴 bug and ten style nits gets a review about the bug. Lead with
correctness; never let nit volume bury a blocking finding.

## Severity calibration

- 🔴 **Critical** — security, breaking changes, data-loss risk, or a bug that will fire in
  normal use. Always report, however many there are.
- 🟡 **Important** — a real bug in an edge path, missing tests for new logic, or an
  architecture/convention violation a maintainer would want fixed before merge.
- 🟢 **Minor / nit** — style, formatting, naming, optional improvements. Subject to the cap.

When unsure whether something is 🟡 or 🟢, ask "would this break or mislead a user?" If no,
it is a nit.

**A defect a user can see is never a 🟢**, even when the PR didn't cause it: wrong text, the
wrong language or locale, a needless wait. If this PR shouldn't fix it, keep it 🟡, start it
with `Follow-up:` and a one-line issue title, and don't let it alone decide Request changes.
The author fixes it or files that issue before merge. Three of these, posted as 🟢 on #6598,
#6599 and #6602, were fixed only because someone reread the reviews after merge (#6609, #6610).

## User trust

Check any user-visible change against [Core Principles](CLAUDE.md#core-principles-earn-the-users-trust). An option, control
or status that a user had before and can no longer find is a 🔴, unless the PR says a
maintainer asked for its removal. Dollars shown for a local model, a hidden failure, or a
"done" that wasn't checked is a 🟡 or higher.

## Licences

GAIA ships no AGPL, GPL or LGPL code (or SSPL, EUPL or non-commercial / share-alike
licences). Any PR that adds or bundles one is a 🔴, whether it arrives as:

- a new Python, npm or Go dependency, or a bumped version that changed licence
- a library a wheel compiles in, or a system library a frozen binary or installer collects
- a new model, font or data file
- code copied into the tree

When a PR touches `setup.py`, any `pyproject.toml`, `package.json` / `package-lock.json`,
`go.mod`, `packaging/freeze.py`, `electron-builder.yml` or an installer, name the licence of
each new or changed dependency. Flag it if the licence is copyleft or unclear. Free-text
metadata is how copyleft slips past scanners: PyMuPDF declares "GNU AFFERO GPL 3.0". MPL-2.0
is allowed unmodified. For an `OR` licence, the permissive option is the one GAIA uses.

**Known exceptions, awaiting a removal decision.** These LGPL libraries still ship. Each is
dynamically linked and replaceable, which LGPL permits. Each is reported on every freeze by
`check_bundle_licenses.py` (`REVIEWED_LGPL`). Flag any LGPL library not on this list:

- **FFmpeg** (LGPL-2.1-or-later) inside Electron, in every desktop installer.

**libasound / ALSA is not shipped.** The sherpa-onnx Linux wheel vendors it; the freeze
relinks sherpa-onnx to the host's `libasound.so.2` instead, and `check_bundle_licenses.py`
fails the build if any copy is bundled. Flag a change that brings it back.

**libquadmath / libgfortran are not shipped.** Older numpy Linux wheels and faiss-cpu
vendor them; the freeze lanes pin `numpy>=2.5.5`, vector search is plain numpy, and
`check_bundle_licenses.py` fails the build if either is bundled. Flag a change that
re-adds faiss-cpu or drops the pin.

`.github/workflows/license-check.yml` enforces this on everything GAIA ships. A PR that adds
an entry to `REVIEWED` in `util/check_licenses.py` must show the evidence that the licence
is permissive.

## Third-party integrations

A third-party integration wires an outside company's product or service into GAIA: a
connector, a hub skill, a model entry, a hosted API, or docs that send users to it. Apply
the `third-party integration` label to the PR or issue.

**The default is an opt-in connector** (Settings → Connectors), and only when it adds clear
value: it solves a real problem for GAIA users that a vendor-neutral path doesn't, rather
than adding one more vendor to a list. A hub skill, a default, or a core code path needs an
explicit maintainer decision, because hub skills enter every user's prompt and ship signed.
Without that decision, flag it as a 🟡.

Vet it before judging the code. Report each unmet item as a 🟡:

- The company is real and reputable: funding, a named team, public coverage.
- Any package it adds is minimal, pinned to an exact version, and has no install scripts.
- The author says how they relate to the vendor.
- The PR documents what data leaves the PC, and local-only mode refuses it.
- No promotional copy, and no single vendor privileged in code where a vendor-neutral
  mechanism would do.

A PR whose main purpose is marketing a product is closed, with a warm comment that explains
this policy and, if the product has real value, points to the opt-in connector route.

## Don't over-gate

Read-only tool calls that run without approval (e.g. `gh` reads) are intended, not findings.
For a real risk, recommend that GAIA ask the user rather than block the action.

## Nit cap

Post **at most 5 nits** total across the whole review. If you find more, post the five
highest-value ones, then summarize the rest as a single pattern ("several files use
`print()` instead of the logger — worth a sweep") and stop. Do not enumerate every
occurrence, and never let nits outnumber substantive findings.

## Skip these (do not flag, do not list as strengths)

CI already enforces these, or the project has decided against them — flagging them is noise:

- Anything `python util/lint.py --all` fixes: **black** formatting, **isort** import order,
  trailing whitespace, missing EOF newlines, line length.
- Copyright headers, SPDX identifiers, and license boilerplate in file headers — this is an
  open-source project and contributors retain their own copyright. (Dependency licences are
  not boilerplate; see Licences.)
- Generated, vendored, or build-output files.
- Pure type-hint-completeness nags (type checking is advisory here, not a merge gate).

If a formatting problem is so pervasive it signals a missing pre-commit hook, say that ONCE
as a process note instead of flagging individual lines.

## Still worth a suggestion

Correctness-first does not mean silent on small wins. A `suggestion` block is welcome for a
genuinely useful, low-risk fix — a clear typo in a docstring, a hardcoded value that should
be a constant, a noisy log line, an obvious one-line bug fix. These count toward the nit cap
unless they fix a real bug.

## Real-world evidence

GAIA tests everything on the surface a user actually touches, and the PR must **show** that
proof. When a diff changes a user-visible surface but the **PR description** shows no matching
evidence and doesn't point to where it lives (a linked comment or evidence branch), flag it
**once** as a 🟡 (not per-file) and name the evidence that's missing. **Missing evidence alone
never makes the verdict Request changes**, and a re-review doesn't raise it again. Green unit tests are not
a substitute — they gate the logic, not the surface.

- **An agent exposed in the Agent UI** (Chat, Email, …) → a live **Playwright** run against
  `gaia chat --ui` with **before→after screenshot(s)** on the PR. This is the one surface where
  text is **not** enough — API / CLI / Agent UI MCP evidence does not substitute for the screenshot.
- **MCP tools / servers** → a live MCP client call and its response (the Agent UI MCP,
  `gaia mcp serve`, for the Agent UI's own tools).
- **CLI** command/flag/output → the real `gaia <subcommand>` and its output.
- **HTTP API / REST** → the real request and the response (status + body).

Screenshot evidence should be **embedded in the PR description** as a rendered
`![](raw.githubusercontent.com/…)` image (a raw URL renders directly; an R2/assets.amd-gaia.ai
image gets camo-proxied and often won't render), not a bare link or a comment the reviewer
must scroll to find. Text evidence (CLI/API/MCP) may sit inline in the description or a
linked comment. A screenshot that doesn't render on the PR is not shown. Do **not** flag when the change touches none of these surfaces
(internal refactor, docs, tests, CI), when the author marked a surface **N/A with a reason**,
when the description points to evidence elsewhere, or when the matching evidence is already
present. This is a nudge for a missing artifact, never a demand to re-run what the PR shows.

**CI-lane evidence legitimately defers the pixels.** The automated evidence stage runs on a
no-inference runner, so for a UI-backed change it exercises the underlying HTTP route / CLI
layer and marks only the rendered screenshot *"pending strix-halo lane"*. Treat present
route/CLI evidence with a deferred screenshot as adequate for merge-time CI — nudge for the
eventual screenshot, don't block on it. The gap worth flagging is a UI-backed change with
**neither** a screenshot **nor** the underlying-route evidence this lane could have produced. A
**Spot regression** subsection (a few *adjacent* operations exercised alongside the changed
one) is expected content, not scope creep.

**A failed evidence harness is not "N/A".** The bundle has three states: real evidence, `N/A`
(nothing runnable changed), and `⚠️ EVIDENCE HARNESS FAILED` with a `Cause:` line (auth, quota,
install, or a run that wrote no bundle). Only the third turns the review job red, through its
last step "Evidence harness failed — this PR's surface was not exercised", and it names the
cause in the job summary. Before merging past that red check, re-run the job once the cause is
fixed, or put manual evidence on the PR. Making the check block merges is a branch-protection
setting, not something this file can enforce.

## Counterexample check

Before accepting a fix, turn its claim into a concrete input and expected result. Trace
the highest-risk change from a real caller through the changed branch to the observable
result. Find one nearby input that must keep working. Compare both with the base.
For a stateful change, replay the same action twice and reverse the order of completions.
For workflows, list every job that can react to the same event, including events its
writes trigger. Count visible replies and check what a contributor can actually do.

Choose the check that fits the change. Open the unchanged side too.

- **One value, several consumers.** Follow a choice through validation, persistence,
  execution and reporting. Compare units, defaults and normalization at each handoff.
- **Space and time.** Try the largest content with adjacent controls open. For waits,
  include time spent queued, asleep or awaiting approval. Compare actual elapsed time
  with the deadline. For budgets, compare the warning with the operation it describes.
- **Ownership.** Try old data in a new session and user input that looks like generated
  output. A name, timestamp or success marker alone need not prove ownership or freshness.
- **Delivery.** Follow the change through build, versioning, upgrade and discovery.
  Check that a user on the previous version can actually receive the changed artifact.

Try to disprove each candidate finding. Open the caller, guards and test assertions.
A test that stubs the failing boundary can pass while the user still hits the bug.
Report a confirmed regression with its smallest trigger, actual result and expected
result. Keep the checks themselves out of the comment.

## Questions to answer on every PR

Most bugs that reach users are not wrong lines. They sit just outside the diff: the same rule
in a second place, or a state the author didn't try. Size doesn't predict them, so ask these
on a ten-line fix too. For each behaviour the diff changes, answer the questions that can
apply by searching and opening the code. "Probably fine" is not an answer.

1. **Where else does this rule live?** gaiacpp (`cpp/`), gaiapy (`src/gaia/`, `hub/agents/gaia/`),
   the Agent UI, the TUI and the command line often each have their own copy. Look too for other
   callers, hard-coded lists that must gain or lose an entry, and the streaming, background and
   relayed versions of the same flow. For a shared format, use the same small fixture
   through each supported reader. Compare the actual values and their order. A successful
   import can still drop a field, a formula or a whole paragraph. Check that the result
   reaches the consumer, for example by searching for a value unique to the fixture.
2. **What else does the new condition catch?** A fix is often wider than its bug. Take each new
   threshold, timeout, flag, switch or early return, and name a normal case it now also hits.
3. **Does it hold in every state?** A cloud model and a local one, a model already loaded, the
   middle of a long task and not only between messages, a backend that restarted, a window that
   is covered or minimized.
4. **Do two numbers that must agree still agree?** A limit, reserve or count worked out in two
   places drifts. Compare the formulas, not the names.
5. **Is every sentence still true?** Read each message, label, prompt and tool description the
   diff adds or outdates. The page, tool, command and promise it names must exist and work.
6. **Does a failure stay a failure, with its reason?** A cut-off or partial result is not a whole
   one, and the cause reaches the person.
7. **Is old data kept until its replacement exists?** Walk the path where the new one fails.
8. **Can private text reach a log or outlive its chat?** Deleting the chat deletes it.
9. **What does it wait for?** One slow server, a large file or a folder with thousands of entries
   must not freeze a screen, a start or a whole turn.
10. **How often will it ask?** Count the permission questions in a normal task.
11. **What does the model read now?** Text added to every turn, or a change near the start of the
    prompt that makes a local model read everything again, is a cost the PR must justify.

A place or state still on the old behaviour is a 🟡, or a 🔴 when users reach it in normal use.
Name it and say how you found it. Report only what you confirmed in the code: a question you
could not settle is one short line in the details, not a finding.

## Known bug classes

`/tmp/missed-bug-classes.md` lists the bugs that keep shipping. Apply every **Code:** line to
the changed code, whatever the PR's size, and trace startup, restart and lock changes from an
empty `~/.gaia` and from a server that just restarted. Skip the **Docs**, **Walkthrough** and
"Don't report" parts: those are for the audits.

## Documentation drift

Run this on every PR. Most doc bugs are made here: a PR corrects the docs it remembers and
misses the others that repeat the claim.

When the diff changes behaviour a reader relies on (a default, limit, flag, command, status
code, error message, field, name or UI label), take the **old** value or wording from the
removed lines and grep for it across `docs/`, `hub/agents/**/*.md`, `hub/skills/**/SKILL.md`,
any shipped contract (`spec_html.py`, `specification.html`, `openapi.*.json`), the root
`README.md`, and `cpp/`. Search the old claim, not the file the PR already touched, and check
hand-maintained tables for a row the change added or removed.

- A doc that still states the old behaviour is a 🟡, or a 🔴 when a command it gives now fails.
- Report each stale claim **once**, listing every place, and name a doc the PR should have
  changed. These do not count toward the nit cap.
- A PR that edits docs: check its new claims against the code, too.
- Skip this for changes nothing documents: internal refactors, tests, CI. Skip a claim that
  only appears in a past CHANGELOG entry or release note, which record what was true then.
- **Missing user guide.** A change a desktop app user can see or do, with no update to
  `docs/guides/agent-ui/`, is a 🟡 unless the PR says why none is needed. A new feature
  also needs its line on the guide's features page. See the
  `maintaining-agent-ui-guide` skill.

On a re-review, check only behaviour the new commits changed.

## The verdict is enforced

Part 1 opens with exactly one of `**Verdict: Approve**`, `**Verdict: Approve with suggestions**`
or `**Verdict: Request changes**`, on its own line. The `PR review verdict` status reads that
line, and a Request changes stays failing until a push passes re-review or a maintainer adds
the `review-override` label. A reply does not clear it. So use Request changes only for a 🔴 or
🟡 that must be fixed before merge.

## Length caps

Keep reviews skimmable:

- Visible human summary: **≤ 400 words**.
- Each blocking-issue write-up: **≤ 150 words**.
- Each nit: **≤ 50 words**.

## Lightweight re-review (per push)

The re-review that runs on each push is **stricter than this rubric, by design**: it reports
only NEW 🔴/🟡 problems, plus any blocking finding from an earlier Request changes that is
still not fixed. It never posts nits.

- **After a Request changes it always answers.** Everything fixed: one line, `**Verdict: Approve**`
  followed by what was cleared, so a reader can tell "fixed" from "overridden". Not fixed: Request
  changes again. Silence does not clear a block.
- **Otherwise, silence is the default** when nothing new is wrong.
