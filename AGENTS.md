# GAIA contributor instructions

Read this file before opening a PR. Direct user instructions take precedence
over project conventions. [CLAUDE.md](CLAUDE.md) is the shared project guide
and takes precedence over this file when they disagree.

## Working in Codex

Read the shared guide before editing.
Use [REVIEW.md](REVIEW.md) for review criteria and [CONTRIBUTING.md](CONTRIBUTING.md)
for the issue and PR workflow. Start from the repository root.

- Check `git status -sb`, `git worktree list` and `git remote -v`. When starting
  from main, fetch main from the remote for `amd/gaia` and verify the base with
  `git rev-parse HEAD FETCH_HEAD`. Work on a topic branch in your own checkout.
  Leave other worktrees, the shared stash and the user's changes alone.
- Follow [Setup](CLAUDE.md#setup) in a worktree-local environment. Check
  `python -c "import gaia; print(gaia.__file__)"` before running CLI examples.
  Install the Python harness too when testing `gaiapy`.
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
Check the orchestrator's task list if available. Coordinate before touching
overlapping files. Under Claudia, use `claudia_list_tasks` and name the task
with `claudia_rename_task`. Never stop all tasks without user confirmation.

### 3. Verify spec-readiness for consumer-critical issues
Before starting implementation on a `consumer`-labelled issue, confirm it has the `spec-ready` label. If not, the issue lacks the implementation depth needed for clean agent execution — write or request a spec first (see issue #899 / A2 for the pre-flight spec process).

### 4. Read the issue carefully + adjacent issues
- Open every cross-referenced issue
- Read recent comments — scope often evolves there
- Check the issue's milestone description for release theme alignment

---

## Coordination rules

### Parallel agent work
- **Parallelize when** file trees are disjoint, no architectural decision is shared, no sequential dependency exists
- **Serialize when** the same file tree is touched, when a design-system pattern needs to be pinned first, when one PR's output is the next PR's input
- **One agent per issue** — don't have two agents working the same issue concurrently

Give each task its files, constraints and acceptance tests. Monitor progress
and integrate the results. For mobile or cross-cutting UI work, pin the design
spec before assignment. See the [mobile spec](docs/spec/mobile-design-system.md)
and issue #900.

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

## Scope and history

Keep each issue focused on one outcome. Specify affected files, exclusions,
dependencies and verifiable acceptance criteria. Resolve architectural choices
before assigning work. Avoid unrelated formatting. Follow the shared guide's
commit and attribution rules. Never push without explicit user instruction,
force-push, amend commits or rewrite shared history.

## Release validation

Before any release ships, run the consumer journey end-to-end (the `gaia-release` skill's pre-tag verification). Per-PR tests are not a substitute. The orchestrator or release manager runs this — not the agents who wrote the individual PRs (calibration risk).

---

## Maintaining this guide

The release manager should review this guide against lessons from each
release. Changes require architecture review. The [roadmap](docs/roadmap.mdx)
links to the current milestones.
