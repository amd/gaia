# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

GAIA (Generative AI Is Awesome) is AMD's open-source framework for running generative AI applications locally on AMD hardware, with specialized optimizations for Ryzen AI processors with NPU support.

**GAIA is privacy first, always and forever.** This hard rule comes before every other
goal: see [Privacy First, Always](#important-privacy-first-always).

**Key Documentation:**
- External site: https://amd-gaia.ai
- Development setup: [`docs/reference/dev.mdx`](docs/reference/dev.mdx)
- SDK Reference: https://amd-gaia.ai/docs/sdk
- Guides: https://amd-gaia.ai/docs/guides

## How You Communicate

**Canonical output-style rule — Claude's one voice.** If a developer reads it, this
governs it: chat, PR reviews, PR bodies, issue replies, issues Claude files itself,
commit bodies, release notes, subagent reports, workflow comments. No surface gets its
own dialect.

Every other file (`REVIEW.md`, `.claude/**`, `.github/workflows/claude*.yml`) **links
here, never restates** — a second copy is a second thing to drift. `REVIEW.md` differs
in scope, not voice: it owns review severity, the nit cap, and length caps.

### The rule

1. **Open with the finding.** One or two sentences a non-author gets without reading the
   diff. No preamble, no `In plain English:` label, no restating the question.
2. **Layer detail underneath** — a sub-bullet, a trailing clause, or on GitHub a
   collapsed `<details>` block. Never in front of the finding.
3. **Stop when the reader can act.** One line is a complete answer.

**Cite `file.py:line` and symbols only when the reader needs them to act** — never to
show your work.

**Every sentence must earn its place.** Cut what the reader already knows: restating
what you just did, narrating the implementation, listing every file when three matter,
summaries of summaries. Say each point exactly once. Prefer few important bullets over
many complete ones.

### On GitHub

Part 1 is visible: the finding in plain words, and the next step. No `file.py:line`,
symbol names, or ```suggestion blocks. Part 2 is everything mechanical, wrapped exactly
like this — the blank line after `</summary>` is required or GitHub renders the contents
as raw text:

```
<details>
<summary>🔍 Technical details</summary>

...refs, suggestions, reasoning...
</details>
```

Omit part 2 when there's nothing mechanical to say. Never restate part 1 inside it. Two
things are never collapsed: a 🔒 security finding with the @kovtcharov-amd tag, and a
PR's Test plan.

### The shape

❌ **Technical-first:**
> The `_ensure_model_loaded()` call in `chat_completion()` was absent from the
> non-streaming branch, so when `RAGSDK._load_embedder` evicted the resident model,
> Lemonade auto-loaded Gemma at its default 32K ctx.

✅ **Plain-language-first:**
> Document Q&A silently capped out at 32K context, so long PDFs got truncated answers.
>
> - The embedder warm-up evicted the chat model, and the non-streaming path skipped the
>   reload check (`_ensure_model_loaded` in `lemonade_client.py`).

Same information; the second says what happened before it says where. **When in doubt:
shorter, plainer, outcome first.**

## Version Control Guidelines

### Repository Structure

This is the GAIA repository (`amd/gaia`) on GitHub: https://github.com/amd/gaia

**Development Workflow:**
- All development work happens in this repository
- Use pull requests for all changes to main branch

### IMPORTANT: Commit Only When Bulletproof

You may create commits on your own **only when the change is bulletproof**. "Bulletproof" means every one of these has happened:

1. **Validated** — tests run and pass (`pytest` on the affected paths), lint runs and passes (`python util/lint.py --all` or the relevant subset), and — for UI/CLI-visible changes — the golden path is exercised end-to-end.
2. **Critiqued** — the changes have been read back, contradictions between files (examples in docs vs. real code, generated templates vs. existing patterns, new rule vs. established convention) have been actively hunted for and resolved. Empirical evidence from the actual codebase beats textbook advice every time.
3. **Scope-clean** — only the files required for the stated task are modified. No drive-by formatting, no unrelated refactors, no "while I'm here" additions.
4. **No half-finished work** — every function has a body, every import is used, no `TODO` left as a placeholder for missing logic, no tests referencing deleted code.

If *any* of those is uncertain, **do not commit** — surface the uncertainty to the user and wait. "I think this probably works" is not bulletproof. A second opinion from a relevant subagent (e.g. `code-reviewer`, `architecture-reviewer`) is a good proxy for critique when the user isn't immediately available.

**Still prohibited without explicit user instruction:** pushing to remote, force-pushing anywhere, amending existing commits, touching release/publishing branches, committing anything that looks like a secret. When in doubt, ask — the cost of a 10-second confirmation is trivial; the cost of an unwanted commit can be hours of cleanup.

### IMPORTANT: PR Descriptions — Tight and Value-Focused

A PR description is developer-facing output, so [How You Communicate](#how-you-communicate)
governs it like everything else: plain language first, technical detail underneath, each
point made once. This section adds only the PR-specific *shape*.

**Keep PR descriptions short. Lead with *why* and *impact*, not *what*.** Reviewers skim; long walls of text get ignored. A PR description is a sales pitch for the change, not a changelog.

**Target shape (default — most PRs need only this):**

1. **One-paragraph "Why this matters"** — the user-observable impact, in concise direct prose (~3 sentences max). Lead with the *before-state* (what was broken / missing) and the *after-state* (what now works). No labelled prefix (`In plain English:`, `Layman-first:`); just lead with the substance. If a reviewer stops after this paragraph, they should know whether to merge.
2. **Test plan** — checkbox list of how to verify. Specific commands beat vague prose. Only list items a reviewer can actually verify before merge.

That's it. No "What changed" / "Files modified" / "Implementation notes" sections by default — the diff shows what changed; the commit messages explain how. The PR description's job is to sell the merge.

**Add a short threads list ONLY if** the PR genuinely bundles multiple logical changes a reviewer needs to evaluate independently. Each bullet: one line, with a *why this matters* clause. Not every commit — only changes a reviewer can't infer from the title.

**The "user-observable impact" test:** can a non-author understand the value in <30 seconds without reading the diff? If your description is "supports X protocol" or "refactors Y handler", you've described the *change* but not the *value*. Rewrite to "before: feature Z silently failed for users running model M; after: it works." Concrete observable behaviour beats abstract capability claims.

**Same rule for commit messages:** the conventional-commits title is the technical handle; the first line of the body is the summary (concise direct prose, no labelled prefix). PR #1034's body opens with `"ChatAgent system prompt had grown to ~52K chars …"` — direct, no preamble. The same rule applies to bot reviews and issue comments — see [Issue Response Guidelines](#issue-response-guidelines).

**Hard rules:**

- **No section longer than ~5 lines of prose** before breaking into bullets or cutting.
- **Every non-trivial claim earns its place with a why.** "Added a linter" is noise; "Added a linter so new agents stop shipping with missing docs/tests" is signal.
- **Cut exhaustive file-by-file enumeration and implementation walkthroughs.** The diff is the source of truth for what files changed and how. The description is the source of truth for *why a reviewer should care*.
- **No "Generated with Claude Code" tagline** (see attribution rule below).
- **If the PR really does bundle many threads**, group them — don't list 16 commits. Reviewers scan 4 themes faster than 16 bullets.
- **A PR that fixes an issue says `Closes #N`** (or `Fixes #N`); use `Refs #N` only for partial work. Without the keyword the issue stays open after the fix ships.

**Anti-patterns:**

- ❌ Copy-pasting the commit message log into the PR body
- ❌ "This PR adds X, Y, Z, A, B, C, D, E, F, G" with no stated value
- ❌ Mirroring every bullet in the summary inside the test plan (pick one)
- ❌ Explaining implementation details a reviewer will read from the diff anyway
- ❌ A "What changed" bullet list when the title + commit message body already cover it
- ❌ Naming files in the description ("modified `agent.py`") — the diff already shows that
- ❌ Burying the user impact under a section labelled "Summary"; lead with the impact
- ❌ Opening with "Refactors X handler" / "Migrates to Y protocol" / "Adopts Z abstraction" — implementation-language leads tell the reviewer *what changed* but not *why they should care*; lead with the user / reviewer impact instead

**Title convention:** conventional commits style (`feat(scope):`, `fix(scope):`, `docs(scope):`, `ci(scope):`), under ~70 chars, descriptive of the *change*, not the *why* (the body carries the why).

### IMPORTANT: No Claude Attribution of Any Kind

**Never include any mention of Claude authoring or assisting in anything you produce.** Applies to:

- PR descriptions and titles
- PR review comments, issue comments, discussion replies
- Commit message bodies **including `Co-Authored-By: Claude ...` trailers**
- Code comments, docstrings, or doc files
- Any other artifact that ships to users or stakeholders

**Specifically prohibited:**
- `🤖 Generated with [Claude Code](https://claude.com/claude-code)` footers
- `Co-Authored-By: Claude Opus ...`, `Co-Authored-By: Claude Sonnet ...`, `Co-Authored-By: <any Claude variant>` trailers
- "Authored by AI", "AI-generated", "Written by Claude" attributions
- Inline code comments crediting Claude

Rationale: output is the project's work product. The human contributor is the author of record. AI assistance is a tool like an IDE or linter — tools don't co-author commits.

When crafting commit messages, write as the human author writing them. Skip the trailer section entirely unless you need to credit a real human collaborator.

### IMPORTANT: Always Review Your Changes
**After making any changes to files, you MUST review your work:**
1. Read back files you wrote or edited to verify correctness
2. Check for syntax errors, typos, and formatting issues
3. Verify code examples compile/run correctly
4. Ensure documentation links are valid
5. Confirm changes align with the original request
6. **For documentation:** Check both technical accuracy AND internal consistency:
   - Does the code match the SDK implementation? (technical accuracy)
   - Do code examples match their explanations? (internal consistency)
   - If example shows `return "text"`, explanation should describe returning text, not `return ""`

This self-review step is mandatory - never skip verification of your output.

### IMPORTANT: No "Generated with Claude Code" Branding
**NEVER add "Generated with Claude Code" or similar branding text** to any output including documentation, PR descriptions, PR comments, commit messages, code comments, or any other content. This applies to all generated artifacts without exception.

### Branch Management
- Main branch: `main`
- Feature branches: Use descriptive names (e.g., `kalin/mcp`, `feature/new-agent`)
- Always check current branch status before making changes
- Use pull requests for merging changes to main
- Never `git stash` in a worktree: every worktree of a clone shares one stash
  list, so `git stash pop` can apply another session's work to yours. Use a
  temporary commit or a patch file.

## Development Standards

### IMPORTANT: Privacy First, Always

**GAIA is privacy first, always and forever. This is a hard rule.** Nothing leaves the
user's PC unless they chose it. No metric, deadline, partner or convenience outranks it,
and no feature trades it away. When a change could go either way, take the more private one.

- **No tracking.** Never add a user, device or install ID, a fingerprint, per-action
  events, or an analytics or crash-reporting service, not even with an off switch.
- **Off until the user says yes.** Anything sent to GAIA's developers is opt-in, asked in
  plain words with an equally easy no. Silence, closing the question or a failure to save
  the answer means no. "On by default with an opt-out" is not consent.
- **Say exactly what is sent.** The app and the docs name every field, and the user can
  turn it off at any time. Sending one more field than the user agreed to means asking again.
- **Collect the least that answers the question.** Prefer totals with no ID. Never send
  chats, files, memory, prompts, file names, models used, hardware or location.
- **The user's own choices are theirs.** A cloud model, web search or connector sends data
  only because the user picked it, only to that service, and Local only refuses cloud models.
- **Logs and reports stay on the PC** until the user shares them.

Existing downloads and update checks fetch files; never add anything to them that
identifies the user or the install. A PR that breaks this rule is blocked, whatever it gains.

**Every other file links here, never restates.**

### Documentation Requirements

**Every new feature must be documented.** Before completing any feature work:

1. **Update [`docs/docs.json`](docs/docs.json)** - Add new pages to the appropriate navigation section
2. **Create documentation in `.mdx` format** - All docs use MDX (Markdown + JSX for Mintlify)
3. **Follow the docs structure:**
   - User-facing features → `docs/guides/`
   - SDK/API features → `docs/sdk/`
   - Technical specs → `docs/spec/`
   - CLI commands → update `docs/reference/cli.mdx`

```bash
# Verify docs build locally before committing
# Check that new .mdx files are referenced in docs/docs.json
```

**`amd-gaia.ai` links in `src/gaia/` MUST keep the `/docs/` path prefix.** Use
`https://amd-gaia.ai/docs/guides/...`, never `amd-gaia.ai/guides/...` — the
Mintlify docs tab serves under `/docs/` and bare paths 404. This is enforced by
`tests/unit/test_amd_gaia_urls.py` (issue #1058), which scans every `amd-gaia.ai`
URL literal in `src/gaia/`, plus `scripts/`, `installer/`, `.github/` and this
file; dropping `/docs/` from a runtime string is a CI failure,
not a cleanup. Only the site root, `/#install`, `/docs`, and the install scripts
(`/install.ps1`, `/install.sh`) are allowlisted without the prefix.

#### IMPORTANT: A functional change must update EVERY doc that describes it — not just one

When a change alters an agent's behavior, public API, request/response contract,
defaults, lifecycle, or error codes, the same claim is almost always repeated
across several **bundled** docs. Update them **together** in the same change, or the
package ships documentation that contradicts itself — and the contradiction goes
live the moment that version publishes.

For a hub agent package (`hub/agents/<id>/{npm,python}/`), the doc surfaces that
must stay in sync are:

- **`README.md`** — the canonical, integrator-facing doc (rendered on npm)
- **`SPEC.md`** — the full technical reference
- **`SKILL.md`** — the AI-assistant integration playbook (Claude Code, etc.)
- **`CHANGELOG.md`** — the version entry describing the change
- any runtime/contract spec it ships — `spec_html.py`, `specification.html`,
  `openapi.*.json`

**Before calling the change done, grep the old claim/symbol/status-code across all
of these.** A behavior described in three docs must be corrected in three docs; the
CHANGELOG must name it. The same rule applies to the doc *site* (`docs/`) when the
change touches a documented surface.

Canonical miss (#1841): an agent gained auto-reap of its sidecar on parent exit and
the PR updated `README.md` to "cleanup is automatic" — but left `SPEC.md` and
`SKILL.md` still saying "always call `shutdown` or the child is orphaned." Both were
slated to publish in the same release, so the package would have shipped
self-contradicting lifecycle docs.

### Code Reuse and Base Classes

**Always extend existing base classes and reuse core functionality.** The `src/gaia/agents/base/` directory provides foundational components:

| File | Purpose | When to Use |
|------|---------|-------------|
| `agent.py` | Base `Agent` class | Inherit for all new agents |
| `mcp_agent.py` | `MCPAgent` mixin | Add MCP protocol support |
| `api_agent.py` | `ApiAgent` mixin | Add OpenAI-compatible API exposure |
| `tools.py` | `@tool` decorator, registry | Register all agent tools |
| `console.py` | `AgentConsole` | Standardized CLI output |
| `errors.py` | Error formatting | Consistent error handling |

**Before creating new functionality:**
1. Check if similar functionality exists in `src/gaia/agents/base/`
2. Check the reusable tool mixins in `src/gaia/agents/tools/` (indexed by `KNOWN_TOOLS` in [`src/gaia/agents/registry.py`](src/gaia/agents/registry.py))
3. Extract shared logic into base classes or mixins when patterns repeat

### Code Comments — Short or Skip

**Default to no comments.** Write one only when the *why* is non-obvious — a hidden constraint, a subtle invariant, a workaround for a specific bug. Never explain *what* the code does (identifiers should already do that).

**Keep WHY comments to one short line.** Multi-paragraph "history of how we got here" blocks are noise — the diff, commit message, and linked issue carry the history. Inline comments are read at the speed of code, not the speed of a postmortem.

**Don't reference the current task, fix, or callers inline.** Patterns like `"Pre-#1030 follow-up the non-streaming path skipped the check…"` or `"Added for the Y flow"` belong in the PR description and commit body. Inline they rot as soon as the code moves.

**Bad** (verbose, history-tagged, will rot):

```python
# Pre-flight: ensure the model is loaded at the GAIA-expected ctx.
# The streaming path already does this via
# ``_stream_chat_completions_with_openai`` -> ``_ensure_model_loaded``.
# Pre-#1030 follow-up the non-streaming path skipped the check, so
# when something (e.g. the RAG SDK's embedder warm-up) unloaded the
# LLM, the next non-streaming chat_completion let Lemonade auto-load
# Gemma at its own default ctx (32K) — bypassing
# MODELS[…].min_ctx_size and silently capping doc-Q&A at 32K.
self._ensure_model_loaded()
```

**Good** (one line, names the invariant the call enforces):

```python
# Re-check ctx — embedder warm-up can quietly unload the chat model.
self._ensure_model_loaded()
```

The PR / commit message is where multi-paragraph context lives. The code carries the one line a future reader needs to not break it.

### No Silent Fallbacks — Fail Loudly

**Do not add fallbacks, default-to-something-that-works-ish behavior, or silent degradation paths.** Either the operation succeeds as intended, or it raises an actionable error. Applies to every layer: agents, LLM clients, CLI, CI workflows, config loaders, RAG, API server, Electron apps.

**Prohibited:**
- `except Exception: pass`, `try: ... except: return None`, or any handler that discards the error and returns a placeholder/empty/cached value.
- Model-level `fallback_model` / `fallback_client` / "try the other provider" glue. If Opus is down, surface the error — don't silently switch to Sonnet.
- Config loaders that default missing required values to empty string, `None`, or a guess. Missing required config is a startup-time error.
- Retry loops that swallow the final failure and return success.

**Allowed (this is fail-loudly, not "no error handling"):**
- Catching a specific exception and **re-raising with context** (use `raise ... from e` so the original traceback is preserved): `raise ValueError(f"invalid agent manifest at {path}: {e}") from e`.
- Translating exceptions at a **system boundary** (REST endpoint → HTTP 500 with a correlation ID; agent tool → structured error object).
- Explicit **opt-in** retry/backoff when the caller passed a parameter asking for it (e.g., an explicit `max_retries=3` constructor arg, like `ClaudeClient(max_retries=3)` in [`src/gaia/eval/claude.py`](src/gaia/eval/claude.py)) — never a hidden retry loop inside a function body that the caller didn't request.
- **GHA `continue-on-error: true` on specific steps** where the step is known to emit non-fatal permission warnings (e.g., `claude-code-action@beta` on fork PRs). This tolerates the warning without substituting different behavior — the step still runs its intended logic. It's *step-level tolerance*, not silent degradation.

**Actionable errors name three things:**
1. *What failed* — `"Lemonade Server not reachable at http://localhost:13305"`
2. *What the caller should do* — `"Run `gaia init` to install it, or set LEMONADE_BASE_URL to a running server"`
3. *Where to look next* — file path, docs link, issue tracker

**Why the rule exists:** fallbacks hide regressions. A review bot silently downgraded from Opus to a smaller model looks fine but produces worse reviews for weeks. A config loader that defaults a missing API key to `""` produces confusing 401s deep in the request pipeline instead of a clear `"ANTHROPIC_API_KEY is not set"` at startup. Better a loud error the user can fix than a quiet wrong answer.

**On existing violations:** the codebase has pre-existing `except Exception: pass` blocks that predate this rule. They are **tech debt, not precedent**. When you touch a file that has one, fix it in the same commit — add a specific exception type, log with context, or re-raise. Don't cite existing violations to justify adding new ones.

### Testing Requirements

**Every new feature requires tests.** The testing structure:

```
tests/
├── unit/           # Isolated component tests (mocked dependencies)
├── mcp/            # MCP protocol integration tests
├── integration/    # Cross-system tests (real services)
└── [root]          # Feature tests (test_*.py)
```

**Required for new features:**

| Feature Type | Required Tests |
|--------------|----------------|
| SDK core (agents/base/) | Unit tests + integration tests |
| New tools (@tool decorated) | Unit tests with mocked LLM |
| CLI commands | CLI integration tests |
| API endpoints | API tests (see `test_api.py`) |
| Agent implementations | Agent tests with mocked/real LLM |

**Testing patterns** (see `tests/conftest.py` for shared fixtures):
```python
# Unit test with mocked LLM
@pytest.fixture
def mock_lemonade_client(mocker):
    return mocker.patch("gaia.llm.lemonade_client.LemonadeClient")

# Integration test (uses require_lemonade fixture from conftest.py)
def test_real_inference(require_lemonade, api_client):
    # Test skips automatically if Lemonade server not running
    response = api_client.post("/v1/chat/completions", json={...})
    ...
```

## Testing Philosophy

**IMPORTANT:** Always test the actual CLI commands that users will run. Never bypass the CLI by calling Python modules directly unless debugging.

```bash
# Good - test CLI commands
gaia mcp start --background
gaia mcp status

# Bad - avoid unless debugging
python -m gaia.mcp.mcp_bridge
```

### Local model testing uses Qwen4

**Every local LLM test uses `Qwen4-35B-A3B-GGUF`** (`LARGE_DEFAULT_MODEL_NAME`): real-model
checks, repros, memory measurements and benchmarks on a developer PC. It is the default a
64 GB+ Strix Halo runs, so a result on another model measures something those users don't
run. Add Gemma-4-E4B or Qwen3.5-2B/4B only as extra rows when a change concerns smaller
PCs, and say so. On a PC that can't hold Qwen4, say so and name the model you used.
Scenario evals (`gaia eval agent`) compare against the baseline of the model they ran,
never another model's, and cloud-model evals keep their own models.

### IMPORTANT: Test from the user's real initial state, and verify call *validity* at boundaries — not just invocation

**Two failure modes let bugs pass every "green" test and still break users. They are general — not specific to installers — so guard against both on any change, not just setup/download work.**

1. **Hidden-state masking — test from the state the *user* is in, not your primed one.** Many bugs only fire from a specific starting state: an empty cache, an empty DB/list, a first run, a cleared session, no config/connector yet, an expired token, zero search results, a missing optional dependency. Your dev box and your mocks carry leftover state that returns success and hides the failure ("works on my machine") — and it breaks for exactly the new users a feature targets. Reproduce from the cold/empty state before claiming a fix: for setup/download use `gaia init --profile <p> --force-models`, delete the artifact, or use a clean machine; for runtime features use an empty index/DB/session. And **a passing runtime ≠ a passing setup** — evals or inference prove a model *runs*; they say nothing about whether a new user can *download/register/configure* it. These are different code paths; verify the one the bug actually lives in.

2. **Mocks prove "we called it," not "the call is valid."** At any boundary with a contract — HTTP API, subprocess, SQL, file format, IPC — a stub returning a hardcoded success only proves the method was invoked, never that the request would be accepted. Assert the *shape* of the outgoing call (required prefixes, mutually-required fields, allowed value combinations), and where the contract lives in an external service add one real integration test (e.g. `require_lemonade`) that exercises it.

**#1655 is the canonical case for both:** the model-pull sent `recipe=` for a *built-in* Lemonade model, which Lemonade 400s — but only on a *fresh* pull. Every unit test mocked the client, every manual check ran on a box that already had `gemma4-it-e2b-FLM` cached, and the PR's `gaia init --profile npu` test-plan item was checked off against that warm cache. `test_pull_model` (now in `tests/unit/test_lemonade_client_http.py`) even documented the correct `user.`-prefix-with-`recipe` pattern, but stubbed the HTTP layer, so it couldn't catch the profile that violated it.

### IMPORTANT: Offer users only what GAIA has proven

**A choice in a screen, a setting or a CLI flag is a promise that it works.** Offer a
backend, device, model or option only once GAIA has proven it: agent evals on that
hardware, and the setup journey from a clean PC. "Lemonade says this PC can run it"
is not proof, and neither is "it's one more radio button."

- **Proven today:** llama.cpp on **Vulkan** for the GPU, and **FastFlowLM** for a Ryzen
  AI NPU. The list lives in one place, `GaiaConfig.TESTED_LLAMACPP_BACKENDS` in
  [`src/gaia/config.py`](src/gaia/config.py); models are proven through
  `VERIFIED_MODELS` and the model ladders in `lemonade_client.py`.
- **Unproven stays out of reach:** don't list it, don't accept it from a setting or
  the API, and don't suggest it in an error remedy. GAIA may still use something
  internally for a known reason (the embedder on the CPU next to ROCm). A value saved
  before a choice was withdrawn still loads, so no install stops starting.
- **To offer something new,** prove it first: evals on the hardware, then the setup
  journey. Then add it to the list in the same change that shows it.
- **One exception, for testers:** the `experimental_backends` setting (off by default)
  offers the untested backends and engines too, each tagged "Untested backend". With it
  off, every picker shows only the proven list. The tested engines live in
  `TESTED_CHAT_RECIPES` in [`src/gaia/llm/backend_support.py`](src/gaia/llm/backend_support.py).

The canonical miss: setup's Customize screen and Settings offered ROCm, CPU and Auto
because Lemonade reported them, though GAIA had never evaluated them on any of them.

### IMPORTANT: A UI change isn't done until someone has looked at it

**Passing tests say the code runs; they don't say the screen looks right.** Before
calling a change to the Agent UI, the Electron shell, or a user-facing backend string
done, follow the [`reviewing-agent-ui`](.claude/skills/reviewing-agent-ui/SKILL.md)
skill: run `npm run test:rtl`, then open the screenshots and read them.

- **Check every screen you touched in English, in its real states:** empty, running,
  failed, long content, and with a modal open. English is the primary language: it
  gets the screenshots and the closest look.
- **The other languages come second, all at the same priority.** The UI also ships
  German, Spanish, Brazilian Portuguese and Arabic (`src/i18n/locales/`). Arabic is
  not special beyond being the one right-to-left language, which `npm run test:rtl`
  checks in CI. A fix needs no screenshots in any of them; look by hand only when the
  change is about translation or layout direction, and then pick the language the
  change risks: German for long strings that overflow, Arabic for direction.
- **Shell work needs the packaged app.** The browser preview has no window controls,
  tray or installer. Say which one you tested.
- **A bug a person finds is a gap in the checks.** Add a rule to
  `visual/rtl.visual.ts` or the skill, watch it fail, then fix the bug, all in the same
  change.
- **New user-facing text goes through `useT`,** including strings from the backend.
  Use logical CSS properties (`margin-inline-start`), and wrap numbers with units in
  `<bdi dir="ltr">`.
- **Update the user guide in the same change.** Anything a user can now see or do goes
  into `docs/guides/agent-ui/`, and a new feature also gets a line on its features page,
  following the [`maintaining-agent-ui-guide`](.claude/skills/maintaining-agent-ui-guide/SKILL.md)
  skill. GAIA answers users' app questions from these pages, so a missing section is a
  wrong answer in the product.

v0.25.4's Arabic UI is the canonical miss: it passed 2,100 component tests and a DOM audit
with filenames floating mid-row, `MB 9.7` backwards and model names cut at the wrong
end, all visible at a glance. The audit only looked for overflow and leftover English.

### Tests always run against THIS checkout

The root `conftest.py` puts this repo's `src/` and `hub/agents/*/python` at the
front of `sys.path` before collection, and fails the session if `gaia` still
resolves somewhere else. You do **not** need `PYTHONPATH=$(pwd)/src` — running
`pytest` from the repo root is enough, in any clone or worktree.

This exists because `gaia` is normally editable-installed, and on a machine with
several worktrees that install points at whichever one ran `pip install -e` last.
Without the pin, `import gaia` inside another checkout's tests silently imports a
different branch's source — the run is green or red against code that isn't the
code under review. Set `GAIA_ALLOW_EXTERNAL_IMPORTS=1` only when you deliberately
want to test an installed wheel.

### IMPORTANT: Run agent evals when changing LLM-affecting code paths — do NOT skip

**Unit tests catch code paths; they don't catch LLM behavior.** When a change touches an LLM-affecting surface, you MUST run `gaia eval agent` against the relevant category before claiming the change is done. Skipping the eval is how regressions that pass every unit test still ship to users.

**Every scenario scores the flagship `gaia` agent.** That is the `--agent-type` default and scenarios no longer pin their own, so a scorecard names one agent and two scorecards are comparable. Pass `--agent-type` only to measure a different agent — and never compare that result to a scorecard captured under another one, because `compare_scorecards` keys on `scenario_id` alone and will happily report "improved/regressed" across two different agents.

**Each model under test has its own flagship baseline**, mapped in [`eval/ci_tiers.json`](eval/ci_tiers.json): `tests/fixtures/eval_baselines/gaia-flagship/` for Gemma-4-E4B and `gaia-flagship-qwen/` for Qwen4-35B-A3B, which the Strix Halo pool now scores (empty until a real full sweep fills it; until then runs report "no baseline yet", and a dispatch other than a full sweep fails). A run never compares against another model's baseline. The Gemma one holds one `scorecard_<category>.json` per category in [`eval/ci_lanes.json`](eval/ci_lanes.json), copied unedited from a real CI run on the self-hosted Strix Halo pool. Its `meta.json` records the run, the agent model, and the Claude model that drove and judged it. It is a single run (128/218, 59%), so a lone PASS→FAIL against it can be noise; re-run before calling it a regression. The target is **80%**. It is a goal, not a gate, so falling short of it doesn't fail CI. **Never hand-author, estimate, or edit a baseline number** — replace the files from a newer real run. A fabricated baseline is worse than none, because it looks like a verdict. Comparing against it is only valid under the same Claude model (`eval_model` in the baseline's `meta.json`, which `eval_flagship.yml` reads as `EVAL_MODEL` unless a dispatch overrides it), because that model drives the scenarios as well as judging them; changing it means re-capturing the baseline.

**Most dev machines can't run the evals; CI runs them on release tags.** The scenario lanes need the memory and hardware of the self-hosted Strix Halo pool, which is too scarce for per-PR runs. `eval_flagship.yml` runs a 30-scenario smoke tier on every RC tag, the full sweep on the RC nominated for promotion (`[full eval]` in its annotated tag message), a weekly backlog lane, the memory benchmark (a nightly subset and a weekly full run, on gaiacpp, which fail on a drop past `eval/ci_tiers.json`'s `memory` margin), and manual dispatch — never on PRs, and nothing else nightly. A final tag does not re-run it; it checks a full sweep measured that commit or one of its RCs. Without that hardware, list in the PR the categories to watch; the next RC's eval covers them. Dispatch `eval_flagship.yml` on your branch only when the change can't wait for the RC. A baseline must come from that same pool. An RC can skip the eval with `[skip eval]` in an annotated tag message (`git tag -a v0.25.0-rc16 -m "rc16 [skip eval]"`). Details: [`docs/reference/eval.mdx`](docs/reference/eval.mdx).

**Changes that REQUIRE eval coverage (a local run, or categories named in the PR for the next RC):**

- GaiaAgent / ChatAgent system prompts (`_get_system_prompt()`) or any mixin prompt fragment
- The base agent's `_compose_system_prompt`, prompt-assembly order, or `_format_tools_for_prompt`
- Tool registration, tool docstrings, or the JSON tool schema sent to Lemonade
- Error classification (`LemonadeError` subclasses, `_classify_chat_exception`, `_extract_lemonade_user_message`) or the agent-loop catchall
- The default LLM model, tokenizer config, or the `is_tool_calling_model` mapping
- Tool-call response parsing / native-tool-call sentinel handling

**A default-model change is gated in CI, not just by this list.** A PR that changes a
`*_DEFAULT_MODEL_NAME` constant or a model ladder in `lemonade_client.py`, the local
models `recommended_models.json` recommends, or `halo_model` in `eval/ci_tiers.json`
fails **Default Model Eval Gate** ([`default_model_eval_gate.yml`](.github/workflows/default_model_eval_gate.yml),
[`util/check_default_model_eval.py`](util/check_default_model_eval.py)) until an
`eval_flagship.yml` run on one of its commits measured the new model: dispatch
`gh workflow run eval_flagship.yml --ref <branch> -f model=<id>`, then re-run the check.
The job summary prints the exact command. A later push that leaves the default models
alone keeps the evidence.

**Claude access is almost always already available** when you are running from a Claude Code session — it comes from the user's Claude Code subscription, **not** from an exported `ANTHROPIC_API_KEY`. An empty `ANTHROPIC_API_KEY` therefore does **not** mean you lack Claude access, and is never a reason to skip the eval. Check access in this order:

1. **Confirm subscription auth first.** If you are running inside a Claude Code session, the subscription is active — that *is* your Claude access. The env var being unset is expected and fine. `ANTHROPIC_API_KEY` is rarely needed.
2. **Only then consider the key.** `gaia eval` uses the subscription first (`CLAUDE_CODE_OAUTH_TOKEN` or the `claude` CLI login), then `ANTHROPIC_API_KEY` from the environment, then from a `.env` ([`src/gaia/eval/claude_credential.py`](src/gaia/eval/claude_credential.py)), and prints which one it uses. The key is the *fallback* path for when there is no login. Check it only when you actually need that path:

```bash
echo "${ANTHROPIC_API_KEY:0:8}"   # prints the first 8 chars if set; empty is normal
```

Only if the eval genuinely requires the key (it errors with `No Claude credential for the eval`) and it is absent, ask the user to export it. "I didn't run the eval because the env var looked empty" is not acceptable — verify auth access first.

**How to run:**

```bash
# Terminal 1 — backend (needed by gaia eval agent)
python -m gaia.ui.server --port 4200 --host 127.0.0.1

# Terminal 2 — run the eval. Scores the flagship; no --agent-type needed.
gaia eval agent --category rag_quality
# → prints an ABSOLUTE path, e.g.  Output: /…/gaia/eval/results/<run-id>/   ← use it as printed, + /scorecard.json

# Compare to the committed baseline of the model you ran (same agent, same
# EVAL_MODEL). `--compare` only DIFFS scorecards (BASELINE CURRENT) — it does NOT
# run an eval. A local Qwen4 run uses gaia-flagship-qwen/; that baseline is empty
# until a full sweep fills it, so until then a local Qwen4 run has nothing to compare
# against. gaia-flagship/ is for a Gemma-4-E4B run only.
gaia eval agent --compare \
  tests/fixtures/eval_baselines/gaia-flagship-qwen/scorecard_rag_quality.json \
  <printed-output-path>/scorecard.json
```

The two-terminal recipe fits non-`gaia_*` categories. A `gaia_*` category scored
that way is not comparable to CI: those scenarios read staged fixtures, a fixture
web server and hub, and a fake `gh` that must be first on PATH because their tool
calls are auto-approved. `python util/run_eval_lane.py --lane <lane>
--harness-binary <path-to-gaiacpp>` (or `--category <name>`) reproduces a CI lane's setup on this machine.

**Interpreting regressions:** if a category drops, fix the prompt in the same session and re-run before you commit. If the regression is intentional (e.g. you deliberately removed a capability), call it out explicitly in the PR description and replace that category's `scorecard_<category>.json` from the next RC's run on the Strix Halo pool — never from a local `--save-baseline` run, which writes elsewhere and measures a different machine. The reviewer needs to see the diff between baselines, not just the new score.

Report what you compared: name the baseline run, list scenarios that went PASS→FAIL (regressions) and FAIL→PASS (progress toward 80%) separately, and re-run any lone flip before trusting it.

**#1030 (the Gemma-4 RAG-PDF timeout) is the canonical example of what happens when this rule is skipped:** a prompt change passed every unit test, then broke document Q&A in production. #1033 tracks the systemic CI gaps that let it through.

### IMPORTANT: Run agent evals SERIALLY per Lemonade backend, never in parallel against one

**Never run two `gaia eval agent` invocations concurrently against the same Lemonade Server.** Each eval scenario forces Lemonade to load a specific model at a specific `ctx_size`; two concurrent runs will race-evict each other's models and you'll see chaotic failures like:
- `request (NNNN tokens) exceeds the available context size (4096 tokens)` — one run reloaded the model at a smaller ctx
- Spurious `BLOCKED_BY_ARCHITECTURE` / `INFRA_ERROR` results — process management collisions
- `model_load_error: llama-server failed to start` — port conflicts on llama-server children

**Rule of thumb:** at most ONE `gaia eval agent ...` process per machine at any time. If a fix-loop or batch-experiment script needs to chain runs, it must do so sequentially (`run-1 && run-2 && run-3`), never via background `&`. Before kicking off a new eval, verify nothing else is running:

```bash
ps aux | grep "gaia eval" | grep -v grep | wc -l    # must print "0"
```

This applies to every `gaia eval agent` run — including `--fix` auto-fix runs and any batch fix-loop that chains them. The judge LLM (Claude) can run concurrently across scenarios — the bottleneck is the local Lemonade backend, which is single-tenant per model slot.

**The constraint is the BACKEND, not the clock.** Two evals on two machines, each with its own Lemonade, cannot evict each other's model and are not covered by this rule. That is what lets [`eval_flagship.yml`](.github/workflows/eval_flagship.yml) fan the scenario eval out across parallel lanes on the ephemeral runner pool — every lane gets its own machine, and within a lane the categories still run one at a time. Do not "fix" that workflow back to a single serial job, and do not read this rule as licence to run two evals against one Lemonade because they are in different terminals. Two Lemonades on **one** machine still share its GPU: they cannot evict each other, but each runs at a fraction of its speed and every timing in both scorecards is wrong. On a developer machine run one eval at a time, whatever backend it uses, and never set `GAIA_EVAL_NO_LOCK` to get past another session's eval.

## Development Workflow

**See [`docs/reference/dev.mdx`](docs/reference/dev.mdx)** for complete setup (using uv for fast installs), testing, and linting instructions.

**Feature documentation:** All documentation is in MDX format in `docs/` directory. See external site https://amd-gaia.ai for rendered version.

## Common Development Commands

### Setup
```bash
uv venv && uv pip install -e ".[dev]"
uv pip install -e ".[ui]"    # For Agent UI development
```

### Linting (run before commits)
```bash
python util/lint.py --all --fix    # Auto-fix formatting
python util/lint.py --black        # Just black
python util/lint.py --isort        # Just imports
```

### Testing
```bash
python -m pytest tests/unit/       # Unit tests only
python -m pytest tests/ -xvs       # All tests, verbose
python -m pytest tests/ --hybrid   # Cloud + local testing
```

### Running GAIA
```bash
gaia init                          # Install Lemonade Server + models (first run)
gaia daemon start                  # Starts and supervises the LLM backend
gaia llm "Hello"                   # Test LLM (starts the backend on its own)
gaia chat                          # Interactive chat
gaia chat --ui                     # Agent UI (browser-based)
gaia -p "Hello" --model <id>       # One-shot headless run on gaiacpp (like claude -p)
gaiapy -p "Review this" --attempts 2  # Python agent: two attempts, then a combining turn
```

**Never tell anyone to run `lemonade-server serve`** — Lemonade 10.7/10.8 removed that
CLI, so the binary does not exist on a current install. There is no portable command to
substitute: how the server starts depends on the install (Windows tray, macOS app, Linux
`systemctl --user start lemond`). The daemon starts and supervises the
server, and `LemonadeManager.ensure_ready` auto-starts it through that supervisor, so
the runtime path no longer errors out on a stopped server. A start instruction is still
needed whenever GAIA cannot own the process — a non-default port or a remote
`LEMONADE_BASE_URL`. To print one, call `describe_start_hint()`
([`src/gaia/llm/lemonade_launcher.py`](src/gaia/llm/lemonade_launcher.py)) instead of
hard-coding a command — it resolves the installed tooling and never names a binary the
host lacks.

### Agent UI Development
```bash
# Build frontend (required before gaia chat --ui)
cd src/gaia/apps/webui && npm install && npm run build

# Development with hot reload (two terminals)
uv run python -m gaia.ui.server --debug   # Terminal 1: backend (port 4200)
cd src/gaia/apps/webui && npm run dev      # Terminal 2: frontend (port 5174)

# Checks to run before calling a UI change done
cd src/gaia/apps/webui && npm test && npm run test:rtl
```

## Project Structure

```
gaia/
├── src/gaia/           # Main source code
│   ├── agents/         # Agent framework (no agents live in core)
│   │   ├── base/       # Base Agent class, MCPAgent, ApiAgent mixins
│   │   ├── tools/      # Cross-agent tool mixins (rag, file, shell, browser, scratchpad, screenshot…)
│   │   └── registry.py # Agent registry + KNOWN_TOOLS map
│   │   #   The one packaged agent lives in hub/agents/gaia/python/ (the
│   │   #   flagship, incl. its ChatAgent base). Per-task agents were collapsed
│   │   #   into skills under hub/skills/.
│   ├── api/            # OpenAI-compatible REST API server
│   ├── apps/           # Standalone applications
│   │   ├── webui/      # Agent UI frontend (React/Vite/Electron)
│   │   └── llm/        # LLM standalone app
│   ├── automations/    # Reminders, alerts, triggers, summaries (gaia automation)
│   ├── audio/          # Audio: Lemonade ASR, speaker diarization, TTS, media decode
│   ├── browser/        # Live-browser automation (Playwright) behind the browser_use tools
│   ├── chat/           # Agent SDK (AgentSDK class, prompts)
│   ├── code_index/     # Code indexing/search backend
│   ├── connectors/     # Connector framework (Google/GitHub OAuth, MCP-server connectors, grants)
│   ├── daemon/         # Headless daemon (gaia daemon): custody, broker, scheduler, sidecars
│   ├── database/       # DatabaseMixin and DatabaseAgent
│   ├── engineering/    # Developer-only coding-app context bridge (gaia mcp engineering)
│   ├── eval/           # Evaluation framework
│   ├── factory/        # Claude Code session-corpus harvest/analysis (LLM-free, local cache)
│   ├── filesystem/     # Filesystem service/utilities
│   ├── governance/     # Governance / guardrails layer
│   ├── hub/            # Download-server client: fetch, verify, install agent binaries (gaia init, daemon)
│   ├── img/            # Shared image assets
│   ├── installer/      # Install/init commands (gaia init, lemonade installer)
│   ├── llm/            # LLM backend clients + providers/ (Lemonade, Claude, Fireworks)
│   ├── mcp/            # Model Context Protocol servers/clients
│   ├── messaging/      # Messaging adapters (Telegram, Slack, Discord)
│   ├── rag/            # Document retrieval (RAG)
│   ├── schedule/       # Cron scheduling backend (gaia schedule)
│   ├── sd/             # Stable Diffusion tool mixin (SDToolsMixin)
│   ├── scratchpad/     # Scratchpad tables backend
│   ├── sidecar/        # Shared building blocks for local agent sidecars
│   ├── skills/         # Skill backend (gaia skill): loader, install, audit, signing
│   ├── talk/           # Voice interaction SDK
│   ├── testing/        # Test utilities and fixtures
│   ├── ui/             # Agent UI backend (FastAPI server, routers, SSE, database)
│   ├── utils/          # Utility modules (FileWatcher, parsing)
│   ├── vlm/            # Vision LLM tool mixin (VLMToolsMixin, structured extraction)
│   ├── web/            # Web utilities (search/fetch backend)
│   └── cli.py          # Main CLI entry point (all `gaia <command>` subparsers)
├── src/vscode/gaia/    # VS Code extension
├── tests/              # Test suite
│   ├── unit/           # Unit tests
│   ├── mcp/            # MCP integration tests
│   ├── integration/    # Cross-system integration tests
│   ├── installer/      # Installer / gaia init tests
│   ├── hardware/       # Tests that need real AMD hardware (self-hosted runners)
│   ├── setup_journey/  # Clean-PC setup journey tests
│   ├── electron/       # Electron app tests (Jest)
│   ├── fixtures/       # Shared test fixtures/data
│   └── test_*.py       # Top-level feature tests (sdk, api, chat, rag, eval, lemonade…)
├── hub/                # Packages GAIA ships — agents/<id>/{npm,python}/, skills/, components/
│   └── agents/gaia/python/  # gaiapy: the Python harness (package gaiapy, binary gaia-agent)
├── cpp/                # C++17 agent framework (CMake project gaia-cpp)
│   ├── agents/gaiacpp/ # gaiacpp: the flagship, the native harness (binary gaiacpp)
│   └── examples/       # Single-file demo agents (health, wifi, process, vlm…)
├── tui/                # Go terminal UI (module github.com/amd/gaia/tui)
├── eval/               # Eval scenarios, corpus, CI lanes and tiers (the framework is src/gaia/eval/)
├── examples/           # Example Python agents built on the SDK
├── installer/          # Installers: NSIS, macOS pkg, Linux packages, install.ps1 / install.sh
├── website/            # amd-gaia.ai marketing site (Astro)
├── workers/            # Cloudflare Workers: download server (agent-hub), admin, website-router
├── scripts/            # Build, install, and launch scripts
├── util/               # Repo tooling (lint.py, check_doc_links.py, …)
├── docs/               # Documentation (MDX format)
└── .github/workflows/  # CI/CD pipelines
```

### Two harnesses: gaiacpp and gaiapy

The flagship GAIA agent is one agent with two interchangeable programs
("harnesses") behind it. Both speak the same sidecar/stdio contract, so the
Agent UI and the TUI drive either one.

| Harness | What it is | Source | Binary |
|---------|------------|--------|--------|
| `gaiacpp` | **The flagship.** The native C++ harness: fast and light | `cpp/agents/gaiacpp/` on the framework in `cpp/` | `gaiacpp` |
| `gaiapy` | The Python harness: every tool and feature | `hub/agents/gaia/python/gaiapy/` on the framework in `src/gaia/` | `gaia-agent` (also `gaiapy` from a pip install) |

**IMPORTANT: harden and test on gaiacpp first.** A model swap, a prompt or tool
change, a stress or adversarial pass, a smoke test and an eval all run on
gaiacpp before anything else, and a change is not proven until it is proven
there. gaiapy is checked second, where the change touches it. Three ways to put
gaiacpp under test:

- **Directly:** `gaiacpp -p "<prompt>" -m <model> --output-format json` for one
  headless run, `gaiacpp --stdio` for what the apps drive.
- **Scored tasks:** `gaia eval tasks run --harness gaiacpp`.
- **Scenario evals:** `python util/run_eval_lane.py --lane <lane> --harness gaiacpp
  --harness-binary <path-to-gaiacpp>`, or the `harness` input of
  `eval_flagship.yml`. Its baselines are separate
  (`tests/fixtures/eval_baselines/*-gaiacpp/`); never compare a gaiacpp run to a
  gaiapy scorecard.

`flagship_agent` in `~/.gaia/config.json` (`gaiapy` or `gaiacpp`) picks one.
gaiacpp is the default agent program: unset, it runs wherever a gaiacpp release
build exists (Windows x64, Linux x64, Apple-silicon macOS), else gaiapy
(`default_harness()`). gaiapy stays selectable as the full-featured alternative,
and a missing gaiacpp is an error with a download, never a quiet switch. The list lives in one table,
[`src/gaia/harnesses.py`](src/gaia/harnesses.py), mirrored for the TUI in
`tui/internal/catalog/harnesses.json` under a drift test. It also names
`gaiacode`, a native coding harness in development: known but not yet runnable,
so it can't be chosen. A name this version can't run still loads from
`config.json` (a newer GAIA may have written it) and fails only when the agent
is launched, never at config load and never by quietly running another harness.

The command line doesn't read `flagship_agent`: `gaia` is `gaiacpp`'s alias.
`gaia -p` and `gaia --cli` run gaiacpp ([`src/gaia/harness_cli.py`](src/gaia/harness_cli.py)),
found by path as the apps find it; `gaiapy -p` or `--harness gaiapy` runs the
Python harness, and `--harness gaiacode` is refused. A missing gaiacpp or a
Python-only flag (`--attempts`, `--time-limit`, …) is an error, never a quiet
switch to gaiapy. No Python `gaiacpp` or `gaiacode` command exists, so those
names on PATH are always the native programs.

### Console Script Entry Points

Defined in [`setup.py`](setup.py) under `console_scripts`:

| Script | Entry Point | Purpose |
|--------|-------------|---------|
| `gaia` | `gaia.cli:main` | Main CLI — all `gaia <subcommand>` |
| `gaia-mcp` | `gaia.mcp.mcp_bridge:main` | Standalone MCP bridge binary |

`gaia` and `gaia-mcp` are the only console scripts the core wheel ships.

## Architecture

**See [`docs/reference/dev.mdx`](docs/reference/dev.mdx)** for detailed architecture documentation.

### Key Components
- **Agent System** (`src/gaia/agents/`): Base Agent class with tool registry, state management, error recovery
  - `base/agent.py` - Core Agent class
  - `base/mcp_agent.py` - MCP support mixin
  - `base/api_agent.py` - OpenAI API compatibility mixin
  - `base/tools.py` - Tool decorator and registry
- **LLM Backend** (`src/gaia/llm/`): Multi-provider support with AMD optimization
  - `lemonade_client.py` - Lemonade Server (AMD NPU/GPU)
  - `providers/claude.py` - Claude API
  - `providers/lemonade.py` - Lemonade provider adapter
  - `factory.py` - Client factory for provider selection (`openai`/`litellm` were
    retired in #3899 and are rejected with a migration error)
- **API Server** (`src/gaia/api/`): OpenAI-compatible REST API for agent access
- **MCP Integration** (`src/gaia/mcp/`): Model Context Protocol for external integrations
- **RAG System** (`src/gaia/rag/`): Document Q&A with PDF support - see [`docs/guides/chat.mdx`](docs/guides/chat.mdx)
- **Agent SDK** (`src/gaia/chat/`): AgentSDK class (formerly ChatSDK) for programmatic chat - see [`docs/sdk/sdks/chat.mdx`](docs/sdk/sdks/chat.mdx)
- **Agent UI Backend** (`src/gaia/ui/`): FastAPI server with modular routers (chat, documents, files, sessions, system, tunnel), SSE streaming, database - see [`docs/guides/agent-ui.mdx`](docs/guides/agent-ui.mdx)
- **Agent UI Frontend** (`src/gaia/apps/webui/`): React/TypeScript/Vite desktop app with Electron shell - see [`docs/sdk/sdks/agent-ui.mdx`](docs/sdk/sdks/agent-ui.mdx)
- **Evaluation** (`src/gaia/eval/`): Agent eval benchmark with scenario-based testing - see [`docs/guides/eval.mdx`](docs/guides/eval.mdx)

### Agent Implementations

The flagship is the only packaged agent; it ships as a standalone hub package under
`hub/agents/gaia/python/`, and `src/gaia/agents/` holds only the framework. The authoritative registry is
[`src/gaia/agents/registry.py`](src/gaia/agents/registry.py); each agent's default model
is set in its own `agent.py` (see [Default Models](#default-models)).

| Agent | Description |
|-------|-------------|
| **GaiaAgent** | The flagship — conversation, documents, data, web, memory, skills — hub (`gaia/`) |
| **ChatAgent** | The flagship's base class, in the flagship package (`gaia/`, `gaiapy.chat_agent`). Its old `chat`/`doc`/`file` ids resolve to `gaia`; the `gaia-agent-chat` re-export shim was removed in #6103 |

Per-task agents (code, analyst, browser, fileio, docqa, doc-search, summarize, jira,
docker, blender, sd, emr, routing) were **deleted**. Most of their capability is now the flagship's
tool surface driven by a `SKILL.md` in [`hub/skills/`](hub/skills/) (for example
`coding`, `file-ops`, `summarize`, `image-gen`); jira, docker, blender, emr and
routing were dropped with no skill replacing them. The standalone email agent was
removed too (#4825): mail is the flagship's read-only Gmail/Outlook tools (`email` in
`KNOWN_TOOLS`) plus the `inbox-triage` and `send-email` skills. Adding a capability
means writing a skill, not shipping an agent. Custom agents stay supported (`gaia agent
init/pack/publish`, `~/.gaia/agents/` discovery); the one reference package `gaia agent
init` mirrors is [`tests/fixtures/agents/hello-world/`](tests/fixtures/agents/hello-world/),
a test fixture, not a catalog agent.

`gaia telegram` is a messaging adapter, not an agent.

### Agent Registry & Tool Mixins

New agents are Python classes inheriting from `Agent` (see [`src/gaia/agents/base/agent.py`](src/gaia/agents/base/agent.py)). Register tools with the `@tool` decorator and compose reusable mixins. [`src/gaia/agents/registry.py`](src/gaia/agents/registry.py) exposes `KNOWN_TOOLS` — a curated map of reusable tool mixins that agents can compose by name:

| Tool name | Mixin | Purpose |
|-----------|-------|---------|
| `rag` | `gaia.agents.tools.rag_tools.RAGToolsMixin` | Document retrieval |
| `code_index` | `gaia.agents.tools.code_index_tools.CodeIndexToolsMixin` | Semantic code search (exact vector search) |
| `file_search` | `gaia.agents.tools.file_tools.FileSearchToolsMixin` | Fuzzy/glob file search |
| `file_io` | `gaia.agents.tools.file_io_tools.FileIOToolsMixin` | Read/write/edit files |
| `file_monitor` | `gaia.agents.tools.file_monitor_tools.FileToolsMixin` | Watch directories for new documents |
| `shell` | `gaia.agents.tools.shell_tools.ShellToolsMixin` | Sandboxed shell commands |
| `cli_setup` | `gaia.agents.tools.cli_setup_tools.CliSetupToolsMixin` | Install and sign in to a skill's CLI |
| `screenshot` | `gaia.agents.tools.screenshot_tools.ScreenshotToolsMixin` | Screen capture |
| `filesystem` | `gaia.agents.tools.filesystem_tools.FileSystemToolsMixin` | File system navigation |
| `scratchpad` | `gaia.agents.tools.scratchpad_tools.ScratchpadToolsMixin` | SQL scratchpad tables for data analysis |
| `browser` | `gaia.agents.tools.browser_tools.BrowserToolsMixin` | Web search, page fetch, download |
| `browser_use` | `gaia.agents.tools.browser_use_tools.BrowserUseToolsMixin` | Live-browser tools: open, observe, act, and sign in |
| `email` | `gaia.agents.tools.email_tools.EmailToolsMixin` | Read-only mailbox tools (Gmail / Outlook) |
| `sd` | `gaia.sd.mixin.SDToolsMixin` | Stable Diffusion image generation |
| `vlm` | `gaia.vlm.mixin.VLMToolsMixin` | Vision LLM / structured extraction |
| `skills` | `gaia.agents.tools.skill_library_tools.SkillLibraryToolsMixin` | Model-driven skill library (list/search/install/load/unload) |
| `skill_learning` | `gaia.agents.tools.skill_learning_tools.SkillLearningToolsMixin` | Persist lessons learned while running a skill |
| `audio` | `gaia.agents.tools.audio_tools.AudioToolsMixin` | Transcribe audio, video or a video link via Lemonade, label speakers, extract a timestamped list, export subtitles |
| `dictation` | `gaia.agents.tools.dictation_tools.DictationToolsMixin` | Turn a document into an MP3 or WAV with the local Kokoro voice |
| `audio_generation` | `gaia.agents.tools.audio_generation_tools.AudioGenerationToolsMixin` | Generate WAV music and sound effects via Lemonade |
| `wait` | `gaia.agents.tools.wait_tools.WaitToolsMixin` | `sleep` up to 300 s, e.g. until a rate limit resets; ends early on Stop |
| `app_help` | `gaia.agents.tools.app_help_tools.AppHelpToolsMixin` | `app_help`: answer questions about the GAIA app from its guides, and show a setting or an Open Settings button in the Agent UI |
| `plan` | `gaia.agents.tools.plan_tools.PlanToolsMixin` | `update_plan`: list a long task's stages and tick them off; the Agent UI shows them as the turn's checklist. The flagship offers it only with `step_list` on (the Agent UI and `--stdio`), never in a headless `-p` run |
| `user_input` | `gaia.agents.tools.user_input_tools.UserInputToolsMixin` | `request_user_input`: ask the user a question mid-turn; silence is never taken as an answer |
| `reasoning_effort` | `gaia.agents.tools.reasoning_tools.ReasoningEffortToolsMixin` | `set_reasoning_effort` low/medium/high per step, on models that grade reasoning (gpt-oss) |

When adding a new tool mixin, register it in `KNOWN_TOOLS` so other agents can compose it by name.

### Default Models
- The default chat model follows the hardware. `gaia init` adds `Qwen4-35B-A3B-GGUF` (`LARGE_DEFAULT_MODEL_NAME`, a Lemonade built-in MoE with 3B active since Lemonade 2026.50.3, run with thinking on) where it fits — 37.1 GB of weights and vision projector plus its KV cache at the window it loads with (25 KiB/token: 10 sparse-attention layers plus their indexer keys, at least 64K, so ~42 GB for models), and only where a GPU holds it: a 64 GB+ Strix Halo or a 48 GB GPU, not a 32 GB card or a CPU-only PC — and records it as `default_model` in `~/.gaia/config.json` once downloaded. Where Lemonade runs AMD's Loom runtime (Strix Halo or Radeon gfx120X, Lemonade 2026.50.10+) and the ~49 GB it holds fits beside other apps (a 128 GB Strix Halo), `Qwen4-35B-A3B-Loom` (`LOOM_DEFAULT_MODEL_NAME`, the same model compiled for Loom, charged `model_fit.LOOM_RUNTIME_FRACTION` of its download on top for loom-serve's runtime) is offered but never picked: it is in `EXPERIMENTAL_CHAT_MODELS` because it can crash mid-chat, so every picker tags it Experimental with a crash warning (`model_experimental` in `backend_support.py`, the `experimental` field, and `recommended_models.json` for the TUI), and a saved `default_model` of it stays. `ladder_verdict` still rules it out where Lemonade reports no usable Loom backend, and it is the one Loom model offered without the Untested backend tag. It replaced `Qwen3.6-35B-A3B-GGUF` (`RETIRED_LARGE_DEFAULT_MODEL_NAME`), which stays an optional model in both pickers but is never the pick; `gaia init` moves a saved `default_model` of it to Qwen4 once, where Qwen4 is the pick and not yet downloaded, and leaves it everywhere else. Qwen4 loads with its 11.5 GB per-layer token table in RAM, because one Vulkan buffer can't hold it. Every rung is judged against the memory left once other apps get theirs (`model_fit.with_app_headroom`): where the model shares the PC's RAM (iGPU, Mac, CPU-only) GAIA keeps max(10 GB, 25% of installed RAM) for the OS and other apps; a discrete GPU keeps its whole pool. Below Qwen4 that gives `Gemma-4-E4B-it-GGUF` (`DEFAULT_MODEL_NAME`, ~8.5 GB) on 24 GB+ PCs and 10 GB+ GPUs, `Qwen3.5-4B-GGUF` (`SMALL_DEFAULT_MODEL_NAME`, ~7 GB) on an 8 GB GPU, and `Qwen3.5-2B-GGUF` (`TINY_DEFAULT_MODEL_NAME`, ~3.8 GB, the ladder's floor) on every PC with 16 GB of RAM or less. Both Qwen3.5 models are Lemonade built-ins with vision, run with thinking off (the 2B thinks on each turn's first reply, `think_first_reply`, capped at 4,096 tokens), `compact` tier, with windows that grow with memory up to their native 256K; [`eval/analysis/small_models_2026-11.md`](eval/analysis/small_models_2026-11.md) is the benchmark and eval run that chose them. The pick and setup's options share `ladder_verdict`; free memory GAIA cannot read, memory busy right now, and a full disk rule out only models above Gemma, since the pick is saved for good. The same headroom caps how far any model's window grows (`context_for_capacity`). The setup plan sends `left_for_apps_gb` (RAM other apps keep with the pick loaded, the GPU carve-out never counted as free) and a per-model `tight` flag (fits, but leaves other apps less than the reserve; never the ladder's floor). Both apps mark tight models; the Agent UI asks before using one as the chat model, and the TUI gets the backend's 409 for a tight ladder model. The TUI picker mirrors the rule from `recommended_models.json`'s `fit` block. The NPU model is exempt: it is chosen explicitly (`--profile npu`) and judged against the NPU's own memory. With no `default_model`, agents fall back through `resolve_default_chat_model()` to Gemma, so `gaia init` always records a pick below Gemma, even when verify fails; and a PC with no saved choice that already has Gemma downloaded keeps it where Gemma fits (`ChatModelChoice.kept_over`, `_gemma_fits`), since installs from before the ladder went below Gemma saved none, so an update never sends them back to setup; Lemonade-only callers (the Lemonade provider, SDK config defaults, `gaia prompt`) use `resolve_local_chat_model()`, which never returns a Claude or cloud id. Gemma is also the vision model, so `gaia init` downloads it beside the chat model — except on a PC whose pick is a Qwen3.5 model, which reads images itself, and when the user has set `default_model`, which replaces it; image analysis then asks the user to download Gemma (`gaia download --agent vlm`) instead of downloading it inside the image tool. "Fits" is [`src/gaia/llm/model_fit.py`](src/gaia/llm/model_fit.py), read off Lemonade's `/system-info` and `/health`; the TUI picker applies the same rule from `tui/internal/lemonade/recommended_models.json` (a drift test pins the two). `user.Qwen3.8-Flash-Next-GGUF` (`FLASH_OPTION_MODEL_NAME`, 82.86 GB plus its KV cache at 64K — 24 KiB/token, 1.6 GB — so ~90 GB, multimodal, thinking on) is opt-in only on a 128 GB Strix Halo — never in `DEFAULT_MODEL_LADDER` — chosen with `gaia config set default_model`; `util/compare_local_models.py` measures both on real hardware.
- NPU: `gemma4-it-e4b-FLM` (`NPU_DEFAULT_MODEL_NAME`, 9.1 GB) is Gemma-4-E4B's FastFlowLM twin (`NPU_TWINS`) — native tool calls at a 64K–128K window, and it reads images itself (it is in `VISION_CHAT_MODELS`, and setup's vision test runs on it). No second model ever loads beside an NPU chat model: one that reads no images turns reading images off, and setup and chat say so (`VISION_OFF_ON_NPU`). It is judged against the NPU's memory (installed RAM less the GPU carve-out, `model_fit.npu_capacity`), never the GPU pool. It is the only entry in `NPU_MODEL_LADDER`: only models whose agent evals ran on the NPU go there (Qwen3.6's FLM build was too slow per turn). `gaia init --profile npu` picks it and records it as `default_model` and `last_model` (the model the Agent UI and TUI reopen on); the pickers offer it only on a PC with an available NPU (`npu_chat_models_that_fit`). Plain `gaia init` installs the FLM backend on any PC with an NPU so the pickers offer it; only `--profile npu` replaces a GPU `default_model`. `qwen4-35b-a3b-FLM` (`NPU_LARGE_MODEL_NAME`, in `NPU_OPTIONAL_CHAT_MODELS`) is unproven, so it is offered only with `experimental_backends` on, tagged Untested backend (`npu_build_untested` in `backend_support.py`, `untested` in `recommended_models.json` for the TUI), and never picked; even then only when Lemonade lists it and the NPU's memory holds its 45 GB download (a 64 GB PC). With the switch off, setup and the model switch refuse it unless it is already the saved `default_model` or `last_model`, which keeps loading. It loads against the 25 GB it holds in RAM (`ram_gb`).
- Lemonade lists no FLM model and refuses to pull one until its `flm:npu` backend is installed, so a download installs the backend first (`ensure_npu_backend`, and `Client.Pull` in the TUI). A pasted FastFlowLM link (`-NPU2` repo) resolves through that FastFlowLM release's `model_list.json` to the built-in, pulled by name.
- Feature tier: each `MODELS` entry sets `feature_tier`. Gemma E4B (GPU and FLM) and Qwen3.5 4B/2B are `compact`, which withholds the scratchpad, email, image-generation and skill-hub tools and the skills that need them; everything else is `full`. One table, [`src/gaia/agents/base/model_features.py`](src/gaia/agents/base/model_features.py); `GAIA_FEATURE_TIER` forces a tier. Give a compact model a feature back only once it passes that feature's evals.
- Agents that leave `model_id` unset call `resolve_default_chat_model()` — `default_model`, else `DEFAULT_MODEL_NAME`. That covers GaiaAgent and ChatAgent. Sharing one model id is what keeps switching agents from evicting and cold-reloading the resident model.
- Context window: a model that declares `max_ctx_size` and `kv_bytes_per_token` in `MODELS` ([`src/gaia/llm/lemonade_client.py`](src/gaia/llm/lemonade_client.py)) gets the largest window that fits the GPU memory Lemonade reports, less the RAM kept for other apps where the model shares it (`largest_context` in [`src/gaia/llm/model_fit.py`](src/gaia/llm/model_fit.py), after `with_app_headroom`), and the fit check charges the KV cache at that same window. Every other model gets its `min_ctx_size`, else `GPU_CTX_SIZE` (65536). FLM models size the same way, against system RAM (`gemma4-it-e4b-FLM` reaches 128K); `NPU_CTX_SIZE` (32768, FastFlowLM's default) is only the starting window for an FLM build with no memory figures, never a limit. Settings › Agent & model (`context_sizes`) and `GAIA_CTX_SIZE` override it on any device, up to the model's `max_context_window`. Every chat model's `max_ctx_size` is its native window (Gemma-4-E4B 128K, the Qwen3.5 models 256K), so a PC with the memory runs it at full size; `max_context_tokens` in `~/.gaia/config.json` caps every window, local and cloud, and history over it is compacted. Before every load, free memory is checked too (`check_free_memory` in `model_fit.py`): when it is short, the window drops in 8K steps to a 32K floor, and below that the load is refused with how much is needed and free.
- Cloud window: a hosted model gets the window its provider sets, the `max_context_window` in Lemonade's `/api/v1/models` entry (`cloud_context_window` in [`src/gaia/llm/context_choice.py`](src/gaia/llm/context_choice.py)), capped by `max_context_tokens`. `CLOUD_DEFAULT_CTX` (131,072) is only for a model whose entry lists no window. Never use it as a floor (`max(window, 131072)`), and never as a flat value for every cloud model: a 32K model must not be sent 131K, nor a 1M model cut to it. gaiacpp and gaiapy must both follow it.
- Vision: `Gemma-4-E4B-it-GGUF` is the default VLM where no vision-capable chat model is the default (`vlm/mixin.py`, `llm/vlm_client.py`, `vlm/structured_extraction.py`); `Qwen3-VL-4B-Instruct-GGUF` also supported. The RAG SDK and the image tools (`analyze_image`, `answer_question_about_image`) read scans and images with the chat model when Lemonade labels it `vision` and no `vision_model` is set, else a vision model already loaded (any local one labelled `vision`), else the default chat model when it has vision, else Gemma; while chat runs on the NPU, the NPU model itself when it is a tested vision model, else none (`resident_vision_model`, `resolve_default_vision_model`). When that pick isn't downloaded and the user chose no `vision_model`, the image tools and RAG read with a downloaded `VISION_CHAT_MODELS` entry, a loaded one first (`downloaded_vision_model`, from the VLM client's `check_availability` and `_refuse_missing_vlm`); with none on disk they ask for the download
- Image generation (SD): `SDXL-Turbo`

### IMPORTANT: Never hardcode how Lemonade is started — `lemonade-server serve` is dead

There are **three** launch forms, and only one is right for a given machine. Writing
any of them as a literal string in a message, doc, or start path is a bug:

| Form | Command | When |
|------|---------|------|
| Legacy CLI | `lemonade-server serve` | **Pre-10.7 only — dropped.** Errors with "command not found" on every modern install |
| Modern install | Win `LemonadeServer.exe --silent` · Linux `systemctl --user start lemond` · macOS the `lemond` daemon | A user-installed Lemonade |
| [Embeddable](https://lemonade-server.ai/docs/embeddable/runtime/) | `LEMONADE_API_KEY=KEY lemond ./ --port PORT` | A Lemonade GAIA bundles and owns |

**Resolve against the machine; never switch on `runtime.GOOS` or the platform.**
[`resolve_lemonade()` / `build_start_command()`](src/gaia/llm/lemonade_launcher.py) own
this decision and return a `StartSpec(argv, env)` — go through them. The embeddable form
takes a working directory and a port that the others don't, so **nothing may assume the
argv shape.** `tui/internal/ui/preflight/lemonade.go` is the reference for doing this
from Go, and its header comment explains why a GOOS table inherits the Python probe's
macOS blind spot.

For the embeddable form, the positional `./` is lemond's working directory (holding
`config.json`, `bin/`, `models/`), `LEMONADE_API_KEY` locks the endpoints to GAIA, and
every request then carries `Authorization: Bearer KEY` — which
`lemonade_auth_headers()` already emits. Readiness is `GET /v1/health`.

**Why this is a rule and not a note:** a remedy naming a command that errors is worse
than no remedy — the user has no path forward and no reason to doubt the instruction.
GAIA shipped `lemonade-server serve` in ~10 user-facing strings for releases after it
stopped existing, and it was found only when a user tried to follow it.

## CLI Commands

The parser is built in [`src/gaia/cli.py`](src/gaia/cli.py); some command groups register from their own module through `add_subparser` / `handle` (`knowledge_cli.py`, `cache_cli.py`, `connectors/cli.py`, `project_trust_cli.py`, `llm/custom_models_cli.py`) or `add_parser` / `run` (`engineering/cli.py`). Run `gaia -h` for the authoritative list.

**Agents & chat:**
- `gaia chat` - Interactive chat with RAG
- `gaia chat --ui` - Launch Agent UI (browser-based, requires `[ui]` extras)
- `gaia chat --ui --ui-port 8080` - Agent UI on custom port
- `gaia -p "<prompt>"` - One headless agent run on gaiacpp (`--harness gaiapy` or `gaiapy -p` for the Python agent): answer (or `--output-format json`) on stdout, exit 0/1; gaiacpp runs with full access (every tool, any path, no prompts; `--allow-dir` and `--accept-edits` narrow it), while the Python agent denies gated tools on the Python agent without `--dangerously-skip-permissions`
- `gaia talk` - Voice interaction
- `gaia prompt "<text>"` - Single prompt to LLM (with system-prompt support)
- `gaia llm "<text>"` - Simple LLM queries
- `gaia knowledge {search|extract|usage}` - Web knowledge via Tavily (search/extract)

**Servers & infrastructure:**
- `gaia daemon {start|status|stop|restart|agents|start-agent|stop-agent|logs}` - The headless daemon (one machine-wide custody process; supervises sidecar agents)
- `gaia api` - OpenAI-compatible API server
- `gaia mcp {start|stop|status|test|agent|serve|tui|list|tools|test-client|code-index|engineering}` - MCP bridge (add/remove moved to the connectors framework, #977)
- `gaia schedule {add|list|show|remove|pause|resume|run|daemon}` - Run a skill or prompt on a cron schedule
- `gaia telegram {start|stop|status}` - Telegram messaging adapter
- `gaia slack {setup|start|stop|connect|decline|status}` - Slack messaging adapter
- `gaia discord` - Discord messaging adapter (drive the agent from a Discord DM)
- `gaia automation` - Reminders, alerts, triggers and summaries GAIA runs on its own
- `gaia gateway` - Connect GAIA to the AMD LLM gateway (requires Lemonade >= 11.8)
- `gaia connectors` - Manage connectors (Google/GitHub OAuth, MCP servers) and per-agent grants
- `gaia cache {status|clear}` - Cache management

**Setup & utilities:**
- `gaia init` - Setup Lemonade Server and download models
- `gaia lemonade embedded {start|stop|status|install|install-backend|uninstall}` - GAIA's private, self-contained Lemonade instance (#3121)
- `gaia lemonade {connect|detect|status}` - Point GAIA at a Lemonade Server and check it
- `gaia uninstall` - Tiered cleanup of `~/.gaia` and caches
- `gaia config {show|get|set}` - Persistent config in `~/.gaia/config.json`
- `gaia trust {list|add|decline|forget}` (also `gaia project trust`) - Saved folder trust decisions
- `gaia skill` - Author and manage agent skills (`SKILL.md` capabilities)
- `gaia download` - Download a model
- `gaia model {check|add|remove|list}` - Add a chat model from a Hugging Face link
- `gaia engineering {setup|connect|share|status|revoke|approve-code|open|append}` - Developer-only bridge to a coding app
- `gaia kill` - Kill stray GAIA / Lemonade processes
- `gaia test` - Smoke tests
- `gaia youtube --download-transcript <url>` - YouTube utilities (transcript download)
- `gaia stats` - Show statistics from the most recent run
- `gaia memory` - Manage agent memory (onboarding bootstrap, status)
- `gaia repair {chats|settings|memory}` - Set a damaged chat database, `config.json` or memory database aside, keeping it, and recover what can be read
- `gaia diagnostics` - Bundle logs + system info into a tarball for bug reports
- `gaia agent {test|configure|health|status|export|import|install}` - Manage agents

`gaia hub` and `gaia agent {init|version|pack|publish|login}` still work for scripts
and release tooling but are hidden from `gaia -h`. **There is no user-facing Agent
Hub:** GAIA is one agent (the flagship) reached through two apps, the TUI and the
Agent UI. Don't propose catalog, browse or publish-your-agent features, and don't
name `gaia hub` in user-facing fix hints — a missing flagship is fixed by `gaia init`.
`hub.amd-gaia.ai` remains the download server behind `gaia init`, the daemon and
the installers. **Skills are the one exception:** each final release publishes
`hub/skills/` there (`release_skills.yml`), and amd-gaia.ai/hub lists them.

**Evaluation & analysis** (see [`docs/reference/eval.mdx`](docs/reference/eval.mdx)):
- `gaia eval agent` - Run the agent eval benchmark (`--fix` auto-fixes failures)
- `gaia eval {sessions|code|retrieval|memory|tasks}` - Other benchmarks: real Claude Code sessions, code generation, retrieval, long-run memory, outcome-scored tasks
- `gaia perf-vis` - Visualize performance results

**Standalone binaries** (separate `console_scripts`, not subcommands):
- `gaia-mcp` - Standalone MCP bridge binary

## Documentation Index

All docs are `.mdx` (Mintlify). [`docs/docs.json`](docs/docs.json) is the authoritative
navigation — consult it rather than a hand-maintained copy here. Where things live:

- **Guides** (`docs/guides/`) — one per feature: chat, agent-ui, email, talk, memory, install, custom-agent, hardware-advisor, npu.
- **SDK** (`docs/sdk/`) — `core/` (agent-system, tools, console), `sdks/` (chat, agent-ui, rag, llm, vlm, audio), `infrastructure/` (mcp, api-server).
- **Reference** (`docs/reference/`) — cli, dev, faq, troubleshooting, eval.
- **Specs** (`docs/spec/`), **Deployment** (`docs/deployment/`), **Integrations** (`docs/integrations/`).

## Roadmap & Plans

Planned work is tracked in [GitHub milestones](https://github.com/amd/gaia/milestones); [`docs/roadmap.mdx`](docs/roadmap.mdx) ([live site](https://amd-gaia.ai/docs/roadmap)) points there.
Plan documents live in [`docs/plans/`](docs/plans/) (run `ls docs/plans/` for the full
set — security-model, messaging, autonomy-engine, daemon-convergence, skill-format,
adaptive memory/skills/recovery, desktop-installer, browser-use, eval-hillclimbing, and more).
Browse the directory rather than a partial list here.

**Key architectural decisions (April 2026):**
- **GaiaAgent** rename (#696) landed, but resolved differently than planned: rather than renaming `ChatAgent`, `GaiaAgent` became the flagship (`hub/agents/gaia/python/gaiapy/agent.py`) and `ChatAgent` (`hub/agents/gaia/python/gaiapy/chat_agent.py`, folded into the flagship package in #6099) was kept as its base class — see [Agent Implementations](#agent-implementations)
- Voice-first is P0 enabling technology (#702)
- Context compaction folds a long chat's older turns into a summary instead of dropping them (`src/gaia/agents/base/history_compaction.py`, and `cpp/src/history_summary.cpp` for gaiacpp); memory + RAG still carry facts across chats
- Configuration dashboard + Observability dashboard as separate Agent UI panels
- MCP servers primary for email/calendar (not browser automation)

## Issue Response Guidelines

Writing anything that gets posted to GitHub — an issue reply, PR comment, discussion
response, or review? Use the **`github-issue-response` skill**
(`.claude/skills/github-issue-response/SKILL.md`). It carries the security-escalation
protocol, when to escalate to @kovtcharov-amd, per-response-type length caps, the
doc-link map, and worked good/bad examples.

Two rules are important enough to restate here:

- **Never discuss vulnerability details publicly.** Point the reporter at a private
  advisory (https://github.com/amd/gaia/security/advisories/new) and tag
  @kovtcharov-amd. No exploit steps, no proof-of-concept, in any public thread. A
  `🔒 SECURITY CONCERN` line and the maintainer tag always stay visible — never
  collapsed inside a `<details>` block.
- **Output style comes from [How You Communicate](#how-you-communicate)**, same as
  everywhere else. Plain language first, technical depth underneath.

### Filing issues

- **Search before you file.** Run `gh issue list -R amd/gaia --state all --search "<2-3 key terms>"`
  and read the closed results too. If one matches, comment on it or reopen it instead.
- **A re-scope closes its children in the same change.** When a plan retires a feature
  (e.g. agents → skills, #2995), list the issues that assumed it and close them with a
  one-line reason, or they sit open on a premise that no longer exists.

Automated PR-review *policy* — severity tiers, the nit cap, skip rules, length caps —
lives in [`REVIEW.md`](REVIEW.md), which is the single source of truth for review
scoring. Don't fork it into another file. Vetting a PR or issue that integrates an outside
company's product lives there too, under "Third-party integrations".

## Claude Agents

Specialized agents live in `.claude/agents/` (20 total). Each agent file is the authoritative source for its scope, when-to-use / when-NOT-to-use triggers, and conventions — the summaries below are a pointer, not a replacement.

### Development
- **gaia-agent-builder** — Creating a new GAIA agent (Python class). Not for tuning an existing agent's prompt or adding a single tool.
- **sdk-architect** — Public SDK surface design, cross-module consistency, breaking-change planning.
- **python-developer** — Idiomatic Python 3.10+ inside `src/gaia/` (not new agents — use gaia-agent-builder).
- **typescript-developer** — Type-safe TS for the Agent UI and Electron IPC.
- **cli-developer** — `gaia <subcommand>` work in `src/gaia/cli.py` and `docs/reference/cli.mdx`.
- **mcp-developer** — MCP servers, the MCP bridge, and tool/resource/prompt exposure.

### Quality & testing
- **test-engineer** — pytest, fixtures, CLI integration tests, hardware validation runs.
- **eval-engineer** — Evaluation framework (`src/gaia/eval/`), ground truth, batch experiments.
- **code-reviewer** — Per-file quality, AMD compliance, framework invariants; flags security privately.
- **architecture-reviewer** — Layering, dependency direction, mixin composition, breaking-change blast radius.

### Specialists
- **rag-specialist** — `src/gaia/rag/` and the `rag` tool mixin: chunking, embeddings, retrieval quality.
- **voice-engineer** — Whisper ASR, Kokoro TTS, Talk SDK, real-time audio.
- **lemonade-specialist** — Lemonade Server / provider adapter, NPU/GPU optimisation, model selection.
- **prompt-engineer** — System prompts, tool docstrings, eval-judge prompts inside GAIA.

### Infrastructure
- **frontend-developer** — React/Vite/Electron Agent UI and standalone apps.
- **github-actions-specialist** — `.github/workflows/` authoring and debugging.
- **github-issues-specialist** — Agent-ready issues/PRs, `AGENTS.md`, repo setup for AI agents.
- **release-manager** — Version bumps, changelog, publish/PyPI/installer workflows.

### Documentation & design
- **api-documenter** — Mintlify MDX docs under `docs/` (SDK specs, guides, CLI reference).
- **ui-ux-designer** — GAIA user flows, wireframes, accessibility, voice UX.

When invoking a proactive agent, name it in your response. If a user task straddles two agents' scopes, pick the primary owner and hand off rather than duplicating.

## Claude Code Plugins

The repo declares two plugins in [`.claude/settings.json`](.claude/settings.json) from the official Anthropic marketplace:

- **`frontend-design@claude-plugins-official`** — higher-quality UI generation
- **`superpowers@claude-plugins-official`** — structured dev methodology (brainstorm → plan → TDD → review → verify)

These are **not auto-installed silently**. First time a contributor opens the repo in Claude Code (v2.1.0+), they'll be prompted to install them. Accept once — see [`docs/reference/dev.mdx`](docs/reference/dev.mdx) "Step 6: Claude Code Plugins (Optional)" for details and the opt-out.

When a task fits a Superpowers skill (e.g. `superpowers:brainstorming`, `superpowers:writing-plans`, `superpowers:test-driven-development`, `superpowers:systematic-debugging`, `superpowers:verification-before-completion`), **use it** — these skills enforce the dev practices this repo expects.

## Learned Skills

**Read the matching skill before starting related work.** Every skill under
`.claude/skills/<name>/SKILL.md` is auto-discovered by its `description` and invoked with
the `Skill` tool — run `ls .claude/skills/` to see the current set. They cover releases,
testing, hub-agent integration, eval scorecards, the proactive audit rotation,
LemonadeClient changes, GitHub responses, and presentations.

This list is deliberately not enumerated here — a hand-maintained copy drifts the moment
someone adds a skill. If a skill exists, Claude already sees its description.

**Adding one?** It must be a directory with a `SKILL.md` inside
(`.claude/skills/<name>/SKILL.md`). A bare `.md` at the skills root is silently ignored —
it never loads and the `Skill` tool can't invoke it. (`gaia-presentation-assets/` has no
`SKILL.md` on purpose — it is a shared asset directory for the two presentation skills.)
