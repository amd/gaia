# Why the v0.28.1-rc8 bugs got past CI

**Status:** analysis, with the hardening PRs linked at the end · **Date:** 2026-12-17 · **Milestone:** v0.28.1

The rc8 release test found nine bugs that a green CI run had just waved through. None of
them needed new hardware or a new test tier to catch. Each one sat in a gap of a tier we
already run: a test that mocked the very boundary the bug lived on, a fixture that started
from a warm state, a generated file nobody checked, or a check that ran only after the
merge. This page says, per bug, which tier should have caught it, why it didn't, and the
cheapest check that would have. The PRs that add those checks are listed at the end.

## The tiers we run on every pull request

| Tier | Workflow | What it covers |
|------|----------|----------------|
| Python unit | `test_unit.yml` (Linux, Windows, macOS; a coverage-map selection on PRs) | `tests/unit/`, incl. the Agent UI backend with `TestClient` |
| Agent UI | `test_electron.yml` | Vitest components, type-check, `npm run test:rtl` (Playwright screenshots, RTL audit), Electron Jest |
| C++ | `build_cpp.yml`, `build_agents.yml` | gtest on three OSes, the gaiacpp chaos run (200 seeds), the Package jobs |
| Setup journey | `test_setup_journey.yml`, `test_gaia_init_hw.yml` | Clean-VM install and first run |
| Evals | `eval_flagship.yml` | Scenario evals, **RC tags only**, never on a PR |

## Bug by bug

**1. An 18 MB CSV became 18,647 chunks, took 45 minutes and slowed every other request
(#10930, fix #10934).** Tier: Python unit for the chunker, backend integration for the
slowdown. Why missed: `tests/unit/rag/` chunked small fixtures and asserted content, never
a chunk count or a time per megabyte; `tests/unit/chat/ui/test_indexing_errors.py` mocks
`RAGSDK` whole, so no backend test ever ran real chunking. The folder route is one HTTP
request for the whole folder (`routers/documents.py`, `index_folder`), which no test timed.
Cheapest check: a chunker budget (chunks and seconds per MB on a generated 100k-row CSV,
now in #10934) and a backend test that indexes a generated 18 MB CSV while timing
`/api/health` and a session create. On main today that test fails with a fake embedder:
at the issue's 600k rows, session creates take one to three seconds while the chunker
holds the interpreter, so the stall is reproducible without a model server. The minutes
users saw came on top from a server busy embedding 18k chunks, which is why the chunk
count is the real fix.

**2. A chat deleted elsewhere stayed open, headed "New chat" (#10931, fix #10941).**
Tier: Vitest plus a backend SSE test. Why missed: no `session_deleted` event existed, the
session event stream was tested only for `set_active_session`, and the store tests never
fed the app a server event. #10941 adds both ends (`App.deletedElsewhere.test.tsx` with a
fake `EventSource`, `test_delete_closes_open_views.py` subscribing to the emitter). The wire
between them is still mocked on both sides: nothing checks that the event the Python side
emits is the shape the TypeScript side parses. Cheapest check: one contract test that reads
`/api/sessions/events` with a real client, deletes a chat, and asserts the frame against the
webui's `StreamEvent` type.

**3. Correcting a saved fact kept the old one (#10932, fix #10940).** Tier: C++ gtest on
`MemoryStore` plus the agent loop. Why missed: `cpp/tests/test_memory_store.cpp` tested that
reads skip `superseded_by`, but every fixture started from a store already shaped right;
no case did "remember X, then remember the corrected X" from empty. The `memory` eval
category would show it, but evals run on RC tags only. Cheapest check: the eleven
from-empty cases #10940 adds. Nothing further.

**4. On the default local model "forget everything" ran no tool and claimed success
(#10933, fix #10943).** Tier: C++ gtest. Why missed: the test existed and asserted the bug.
`cpp/tests/test_gaia_agent.cpp` (`ReenablingMemoryOnCompactModelKeepsCompactWithheldMemoryTools`)
expected `forget` and `forget_everything` to be **absent** on a compact model, so the wrong
contract was green. The harness parity test (`tests/unit/test_gaiacpp_python_parity.py`)
never compared gaiacpp's withheld list with Python's `model_features.py`, where gaiapy never
withheld them. Cheapest check: one gtest that, for every feature tier, asserts the tool list
sent to the model contains the forget tools, plus the parity assertion.

**5. A 40-character unreadable message sent Gemma into a 4,096-token reasoning loop
(#10937, fix #10942).** Tier: C++ gtest and the chaos run. Why missed: the
`AgentReasoningBudget` cases in `cpp/tests/test_agent_resilience.cpp` test the budget when
one is set, but only `gaiacpp -p` sets one (`main.cpp`, 32768); the Agent UI sidecar runs
with none, so the path users run was untested. The chaos script's `reasoning` fault is a
think block followed by an answer; it has no "reasoning until the reply limit" fault.
Cheapest check: that chaos fault, and a gtest that a reasoning-only reply to a short prompt
ends within two model calls and never tells the user to break a one-line request into steps.

**6. `file_search` with an absolute Windows path found nothing (#10920, fix #10926).**
Tier: C++ gtest, which does run on `windows-latest`. Why missed: every `file_search` case in
`cpp/tests/test_file_tools.cpp` searched by bare name inside the workspace; none passed a
full path, with either separator. Cheapest check: parametrise the search cases over
relative, absolute and backslash forms (#10926 does).

**7. A raw Python exception rendered in a chat bubble.** Tier: Python unit. Why missed:
`src/gaia/ui/_chat_helpers.py` emits `agent_error` with `f"... {exc}"` in about ten places;
`tests/unit/chat/ui/test_plain_tool_wording.py` covers permission prompts only, and nothing
asserts the shape of an error's `content`. Cheapest check: route those sites through one
formatter and a test that no emitted `agent_error` content contains a traceback, a Python
exception type or a tuple repr.

**8. A stats tile jittered as Ethernet figures changed width (fix #10927).** Tier:
visual (`npm run test:rtl`). Why missed: `visual/rtl.visual.ts` audits overflow, direction
and leftover English, not layout stability across data changes; Vitest cannot see widths.
Cheapest check: a visual rule that renders the strip with two figures of different width
and asserts the tile's box does not move. Not implemented here; filed as a follow-up.

## The meta-problem: main was red for a day

Three fixes (#10917, #10921, #10929) repaired main after #10854 and #10907 landed. The
cause was not flaky tests. The GitHub record shows #10854 was merged at 15:38:04Z, and the
pull request's final CI run was *created* at 15:38:04Z: it was merged before any check on
its last push had run, and those checks then failed on `main` (Lint's C++ Doc Tables,
`C++ (…)`, the Package jobs, Unit Tests Linux). The hand-edited doc rows were a stale
generated table the lint check already knows how to catch; the chaos "flake" was a
deterministic contract change the Package job would have shown. `main` has no branch
protection and no required status checks (the API returns no protection; only an
enterprise visibility ruleset applies), so nothing stops a merge with checks pending, and
once `main` is red every PR's red is noise. Cheapest fixes: required checks on `main` (admin
work; filed), one generated-files workflow with no `paths:` filter so stale output fails
the PR whatever it touches, and a replay policy for the chaos run so a single random seed
is reported with its replay command instead of blocking every PR.

## What the hardening PRs add

- **Generated files** (`util/check_generated.py`, `generated_files.yml`): every generator's
  `--check` on every PR, and a unit test that a new `--check` generator must be registered.
- **Backend** (`tests/unit/chat/ui/test_backend_stays_responsive.py`,
  `test_agent_error_wording.py`): health and session requests answer while a large CSV
  indexes; no raw exception text reaches an `agent_error`.
- **gaiacpp** (`cpp/tests/test_gaia_agent.cpp`, `test_agent_resilience.cpp`,
  `cpp/tests/chaos/chaos_gaiacpp.py`): forget tools on every tier, a short unreadable
  prompt fails fast, a reasoning-only chaos fault, and failing seeds replayed once and
  reported.
- **Agent UI** (`tests/unit/chat/ui/test_session_events_contract.py`): the deleted-chat
  event on the real stream matches the webui's type.
