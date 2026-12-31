# AGENTS.md — Rules for coding agents working on GAIA

This file establishes how coding agents (Codex, Claude Code, Cursor, Copilot, custom orchestrators) coordinate when contributing to GAIA. It complements `CLAUDE.md` (which covers project conventions) by adding **multi-agent coordination rules**.

If you are a human contributor, you don't need to follow these rules — but you should read them to understand how parallel agent work is being managed.

If you are a coding agent, **read this file before opening any PR**.

---

## Priority order

User instructions override everything. Then:

1. **User explicit instructions** (CLAUDE.md, this file, direct chat instructions)
2. **`CLAUDE.md` project conventions** (commit policy, no-silent-fallback rule, attribution rules)
3. **This file (AGENTS.md)** — multi-agent coordination
4. **Default agent / model behavior**

If something here conflicts with `CLAUDE.md`, `CLAUDE.md` wins.

**Hard rule: GAIA is privacy first, always and forever.** Read
[Privacy First, Always](CLAUDE.md#important-privacy-first-always) before adding anything that sends, logs or
identifies. If a task seems to need an exception, stop and tell the user.

---

## Integrating GAIA into another application

When asked to embed GAIA in someone else's app, do **not** patch or override
the agent internals (`Agent._execute_tool`, the body of `process_query`, …):
they have no stability promise, and integrations built on them break on
routine releases (#5174). Calling `process_query()` on your own `Agent`
subclass is supported; see
[docs/sdk/embedding.mdx](docs/sdk/embedding.mdx). Otherwise use the supported
integration surface, in this order:

1. **Embed guide** — [docs/guides/embed.mdx](docs/guides/embed.mdx) ("Embed GAIA in your app"): pick a route here first
2. **Sidecar contract** — [docs/reference/stability.mdx](docs/reference/stability.mdx#the-sidecar-contract)
3. **OpenAPI spec** — `hub/agents/gaia/python/openapi.gaia.json`
4. **npm client** — `@amd-gaia/gaia`, in `hub/agents/gaia/npm/`

---

## Working in Codex

Read [CLAUDE.md](CLAUDE.md) before editing.
Use [REVIEW.md](REVIEW.md) for review criteria and [CONTRIBUTING.md](CONTRIBUTING.md)
for the issue and PR workflow. Start from the repository root.

- Check `git status -sb`, `git worktree list` and `git remote -v`. When starting
  from main, fetch main from the remote for `amd/gaia` and verify the base with
  `git rev-parse HEAD FETCH_HEAD`. Work on a topic branch in your own checkout.
  Leave other worktrees, the shared stash and the user's changes alone.
- Follow [Setup](CLAUDE.md#setup) in a worktree-local environment. Check
  `python -c "import gaia; print(gaia.__file__)"` before running CLI examples.
  For `gaiapy`, also run
  `uv pip install -e hub/agents/gaia/python`.
- Use the [repository skills](.claude/skills) for the task. Codex discovers
  them under [.agents/skills](.agents/skills). Invoke a skill by name, for
  example `$gaia-testing`. If discovery is unavailable, open the matching
  `.claude/skills/<name>/SKILL.md` directly. Resolve its supporting files from
  that source directory. The [hub skills](hub/skills) run inside GAIA.
- Treat [agent definitions](.claude/agents) as role instructions and
  [finalize](.claude/commands/finalize.md) as a checklist. Use available
  equivalents for reading, searching, editing, running commands and reviewing.
  Named models, plugins, slash commands and orchestration tools depend on the
  host. Report missing checks and keep required reviews pending until performed.
- Run focused tests and lint before committing. For example, for the cache CLI,
  run `python -m pytest tests/unit/test_cache_status_cli.py` and
  `python util/lint.py --black --isort --files src/gaia/cache_cli.py tests/unit/test_cache_status_cli.py`.
  Follow the [testing guidance](CLAUDE.md#testing-philosophy) for surface evidence
  and model evaluations. Review the staged diff and run `git diff --cached --check`.

### Keeping skills portable

Edit the source under `.claude/skills`. Run `python util/sync_codex_skills.py`
after adding a skill or changing its name or description. Commit the generated
entry points alongside the source. Remove the corresponding entry when retiring
a skill. Run `python -m pytest tests/unit/test_codex_skills.py` to check parity.
No symlink privileges or user profile changes are needed.

---

## Pre-flight checks before opening a PR

### 1. Check for stop-the-line PRs
```bash
gh pr list --repo amd/gaia --label "stop-the-line"
```

If any active stop-the-line PRs exist, read their pinned "frozen paths" comments. If your work touches a frozen path, either (a) wait, or (b) carve out the non-frozen subset of your work to ship first. Do NOT merge changes that conflict with foundational PRs in flight.

### 2. Check what other agents are working on
If running under Claudia or another orchestrator:
```
claudia_list_tasks
```
Confirm no other agent is working on the same issue or touching the same files. If overlap exists, coordinate via the orchestrator before proceeding.

### 3. Verify spec-readiness for consumer-critical issues
Before starting implementation on a `consumer`-labelled issue, confirm it has the `spec-ready` label. If not, the issue lacks the implementation depth needed for clean agent execution — write or request a spec first (see issue #899 / A2 for the pre-flight spec process).

### 4. Read the issue carefully + adjacent issues
- Open every cross-referenced issue
- Read recent comments — scope often evolves there
- Check the issue's milestone description for release theme alignment

---

## Coordination rules

### Stop-the-line (foundational PRs in flight)
When a foundational PR (large, cross-cutting, with many downstream dependencies) is in flight, it carries the `stop-the-line` label and pins a comment listing **frozen file paths**. No PRs may merge changes to those paths until the stop-the-line PR lands.

### Parallel agent work
- **Parallelize when** file trees are disjoint, no architectural decision is shared, no sequential dependency exists
- **Serialize when** the same file tree is touched, when a design-system pattern needs to be pinned first, when one PR's output is the next PR's input
- **One agent per issue** — don't have two agents working the same issue concurrently

### Stop-the-line for design-system decisions
Mobile UI work (M1/M2/M3/M5) and any cross-cutting visual/UX work requires a pinned design-system spec before agent assignment. See issue #900 (A3) for the mobile design-system spec process.

---

## Quality gates

### Tests are mandatory, not optional
Every PR must include:
- Unit tests for new logic
- Integration tests for new external surfaces (API endpoints, MCP tools, CLI subcommands)
- No silent test skips — `pytest.skip("X not yet implemented")` is forbidden in this codebase (per `CLAUDE.md` no-silent-fallback rule)
- Failures must surface — never `|| true` in CI commands

### Review chain
Every agent-authored PR runs through:
1. **`code-reviewer` agent** (`.claude/agents/code-reviewer.md`) — quality, framework compliance, AMD requirements
2. **`architecture-reviewer` agent** (`.claude/agents/architecture-reviewer.md`) — for PRs touching base classes, agent framework, or cross-module patterns
3. **`claude.yml` workflow Opus reviewer** — final automated pass
4. **Human review** — for integration, UX coherence, "does this solve the problem"

A PR may not merge until 1 + 4 are green. 2 is required for architecture-touching PRs. 3 is automatic.

### Spec-before-PR for consumer-critical work
Issues with the `consumer` label require an implementation spec at the depth of #887/#888/#890 (see those issues' pinned comments) before agent assignment. The spec includes:
- Dataclasses / interfaces
- Pseudocode for non-obvious algorithms
- Acceptance criteria mapped to verifiable tests
- Failure modes and fail-loudly behavior
- Attribution / prior art for non-obvious patterns

Write specs by reading the issue + adjacent code + linked issues; post as a comment on the original issue; tag with `spec-ready`.

---

## What agents must NOT do

- ❌ Open PRs that touch frozen paths during a stop-the-line freeze
- ❌ Merge PRs without passing the review chain above
- ❌ Add silent fallbacks (`except Exception: pass`, fallback model glue, swallowed errors) — see `CLAUDE.md`
- ❌ Add Claude attribution (no `Co-Authored-By: Claude`, no `Generated with Claude Code` taglines) — see `CLAUDE.md`
- ❌ Skip tests with vague reasons (`pytest.skip("not yet implemented")` while shipping the implementation)
- ❌ Reformat unrelated files (scope creep — see `CLAUDE.md` "scope-clean" rule)
- ❌ Push to remote without explicit user instruction
- ❌ Force-push, amend commits, or rewrite shared history

---

## Working inside Claudia (multi-agent orchestrator)

If you are running as a Claudia task:

- Always call `claudia_list_tasks` before starting work — avoid duplicate effort
- Title your task descriptively via `claudia_rename_task` (3-6 words)
- Spawn parallel sub-tasks for genuinely independent work via `claudia_create_task`
- Each spawned task prompt must be **self-contained** — include file paths, context, and constraints
- Monitor via `claudia_get_task_status`; integrate via `claudia_get_task_output`
- Don't `claudia_stop_all_tasks` without user confirmation

For one-shot research or implementation that doesn't need parallel work, call agents directly via the `Agent` tool instead.

---

## Issue scoping for agent execution

When breaking work into issues for agents:

### Good agent issues
- Single file tree (no cross-cutting touches)
- Concrete acceptance criteria mapping to verifiable tests
- Spec at the depth of #887/#888/#890 (for consumer-critical) or simpler issues for non-critical
- Explicit list of files to be created or modified
- Attribution / prior-art references where applicable
- Explicit "out of scope" section

### Bad agent issues
- "Improve X" with no measurable definition of done
- Multiple unrelated changes bundled into one issue
- Hidden architectural decisions ("agent should pick the right approach")
- Cross-PR coordination implicit in the body but not called out

When in doubt, file a smaller issue.

---

## Release validation

Before any release ships, run the consumer journey end-to-end (the `gaia-release` skill's pre-tag verification). Per-PR tests are not a substitute. The orchestrator or release manager runs this — not the agents who wrote the individual PRs (calibration risk).

---

## Where to find things

- **Project conventions:** `CLAUDE.md`
- **Roadmap:** [`docs/roadmap.mdx`](docs/roadmap.mdx)
- **Agent definitions:** `.claude/agents/*.md`
- **Orchestration playbook:** not written yet.
- **Mobile design-system spec:** `docs/spec/mobile-design-system.md`
- **Currently active stop-the-line PRs:** `gh pr list --repo amd/gaia --label stop-the-line`
- **Consumer-critical issue tracker:** `gh issue list --repo amd/gaia --label consumer`
- **Spec-ready issues (agent-assignable):** `gh issue list --repo amd/gaia --label spec-ready`

---

## Updating this file

This file evolves. After each release, the orchestrator updates it with lessons learned (what worked, what didn't, what new rules are needed). Treat changes to AGENTS.md the same as changes to architectural docs — `architecture-reviewer` should review.
