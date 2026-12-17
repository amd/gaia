# Trying Lemonade's Hybrid-Coder-Mode in GAIA

**Status:** proposed, nothing built · **Owner:** TBD · **Date:** 2026-11-16, facts updated 2026-12-15
**Source:** Lemonade branch [`fl0rianr/twoContextTest`](https://github.com/lemonade-sdk/lemonade/tree/fl0rianr/twoContextTest)
and its design doc [`docs/dev/hybrid-coder-mode.md`](https://github.com/lemonade-sdk/lemonade/blob/fl0rianr/twoContextTest/docs/dev/hybrid-coder-mode.md)
**Related:** [context-efficiency.md](context-efficiency.md),
sub-agent delegation ([#3383](https://github.com/amd/gaia/issues/3383))

> **Redo the code reading before Phase 0.** The collision table below was read from
> **gaiapy**, GAIA's Python agent. The flagship is now **gaiacpp**, the native C++ agent in
> `cpp/`, and this trial should run on it. The design still applies, but three things need
> work first:
>
> - Check each collision against gaiacpp's own code. The file and function names below are
>   gaiapy's.
> - GAIA now condenses a long chat's older turns into a summary (`cpp/src/history_summary.cpp`
>   in gaiacpp). That rewrites history too, so Lemonade's strict check is likely to refuse it.
> - Lemonade has since merged a separate telemetry field, `x_lemonade_context`
>   ([lemonade#4403](https://github.com/lemonade-sdk/lemonade/pull/4403)), that reports
>   context use without Hybrid. It may suit the context accounting in Phase 1 and the
>   baseline measurements in Phase 2. The Hybrid branch has also moved since this was written.

## Recommendation

**Run a measured trial before building an integration.** Hybrid-Coder-Mode could let GAIA
run long coding tasks without filling the model's memory with old tool output. It is also
the first cheap way to answer a question that matters for GAIA's planned sub-agents: does splitting the
work between a planner and a separate worker help at all? But GAIA rewrites the history it
sends in several places, and Lemonade's new mode rejects any rewrite. So step one is a
small, flag-gated opt-in that is enough to benchmark single-turn coding tasks. A wider
integration follows only if that benchmark shows equal or better code quality **and** a
real saving in context or time.

The trial has five phases. Phase 2 is a stop/go gate.

| Phase | What | Changes GAIA code? | Rough size |
|---|---|---|---|
| 0 | Private test bed: build the Lemonade branch, replay real GAIA requests against it | No | ~1 day |
| 1 | Experimental opt-in for one agent turn, behind an environment variable | Yes, small | ~3 days |
| 2 | A/B benchmark on coding tasks; **stop/go decision** | No | ~2 days of machine time |
| 3 | Only on "go": multi-turn chats, Agent UI context meter, docs | Yes | ~1–2 weeks |
| 4 | Written feedback to the Lemonade developer, whatever the result | No | ~½ day |

Sizes are rough guesses, not estimates from measurement.

---

## Background you need

**Lemonade.** The local model server GAIA talks to. GAIA sends it requests over an
OpenAI-style web API (`/v1/chat/completions`) and Lemonade runs the model on the PC's GPU or
NPU. GAIA ships against a pinned Lemonade release (`LEMONADE_VERSION` in
`src/gaia/version.py`, currently `2026.50.10`). Hybrid-Coder-Mode exists only on an
unreleased branch.

**llama.cpp and GGUF.** llama.cpp is the inference engine Lemonade uses for GPU models.
GGUF is its model file format. Hybrid-Coder-Mode works only with llama.cpp models. It does
**not** work with NPU models, which run on a different engine (FastFlowLM).

**Token.** A piece of a word, about 3–4 characters of English. Model limits and costs are
counted in tokens.

**Context window.** The most tokens one request can hold: instructions, conversation,
tool results and the reply together. A request that doesn't fit is refused. GAIA picks
the window when it loads a model. For example, Qwen4-35B-A3B on a large Strix Halo
gets at least 64K tokens.

**KV cache and slot.** While the model reads a prompt, it stores working state for every
token: the KV cache. This uses GPU memory in proportion to the window size. If the next
request starts with the same text, the model reuses that state and reads only the new
part. That is why an unchanged prefix is fast and an edited early message is slow. A
*slot* is one independent KV cache inside the llama.cpp server. Normally Lemonade uses
one slot per model.

**Prefill.** Reading the prompt before the first word of the reply. It gets slower as
the prompt grows, so a 60K-token prompt can take tens of seconds before anything appears.

**GAIA agent turn and step.** One user message starts a *turn*. A turn is a loop of
*steps*. Each step sends the model the system prompt, the tool descriptions, the
conversation so far and every earlier tool result. The model replies with either text
or a request to run tools. GAIA runs the tools, appends the results, and calls the
model again. In a long coding task, file contents, test output and logs pile up, and
every step re-sends all of them.

**Tool call and `tool_call_id`.** When the model asks for a tool, the request carries
an ID. GAIA runs the tool and returns the result tagged with the same ID, so the model
knows which result answers which call. GAIA does this natively for models that support
it, which includes Qwen4 and Gemma-4.

**What GAIA does today when history grows.** Five mechanisms change what gets
re-sent:

1. *Fitting earlier turns.* At the start of a turn, older turns that don't fit the budget
   are dropped or shortened (`select_history`, `clip_turn` in
   `src/gaia/agents/base/history.py`, used by the agent and the Agent UI).
2. *Overflow retry.* If Lemonade refuses a request as too long, GAIA moves old tool
   results out of the request and retries (`shrink_for_overflow`).
3. *Context eviction.* It optionally replaces old tool results with short stubs. This is
   off for local models.
4. *Large-result truncation.* One huge tool result is cut before it is first sent. This
   one is harmless here, because the cut version is the only one Lemonade ever sees.
5. *Compaction.* Older turns of a long chat are folded into a summary instead of being
   dropped.

---

## What Hybrid-Coder-Mode does

Lemonade loads **one** model with **two slots** and gives them two roles:

- **Orchestrator** (slot 0) keeps the overall task: the user's request, the plan and the
  progress so far. It talks to the user.
- **Worker** (slot 1) does one bounded piece of coding at a time. It can call the same
  tools the client (GAIA) provides.

How one request flows:

```
GAIA ──request (full history + tools)──▶ Lemonade
                                           │
                    Orchestrator reads only its own history
                    and decides: answer directly, or delegate
                                           │ delegate
                                           ▼
                    Worker gets a short task brief from the Orchestrator
                    and asks for a tool  ──▶ GAIA runs it, sends the result
                    back with the same tool_call_id, inside the full history
                                           │
                    Lemonade finds the NEW tool result in that history
                    and gives it only to the Worker
                                           │ … repeats until the Worker is done
                                           ▼
                    Worker's short result (≤ 8 KiB) goes to the Orchestrator.
                    The Worker slot is wiped for the next task.
                                           │
GAIA ◀──────────────── Orchestrator's reply ┘
```

GAIA keeps the full conversation on its side and keeps sending all of it. Lemonade
compares it with what it has seen, finds the new messages, and routes them to the right
role. **The model itself never re-reads the full transcript.** That is the saving.

Other behavior that matters for GAIA:

- **Opt-in twice.** The model must be loaded with `hybrid_coder_mode: true`, and each
  request must also say `hybrid_coder_mode: true`. Requests without it run normally on the
  same model.
- **Session ID.** `x_lemonade_hybrid_session` names a logical conversation. Lemonade keeps
  at most 8 sessions per model in memory. Switching sessions wipes and rebuilds both slots.
  Nothing survives a Lemonade restart.
- **Window is split.** The loaded window is the **total** for both roles. With 64K
  loaded, each role gets about 32K. To give each role 64K you load 128K, and the KV cache
  memory doubles.
- **Strict history check.** If an earlier user message, tool result, tool-call ID or
  instruction changes between requests, Lemonade **refuses** the request instead of
  guessing. A system message after the first user message is refused too.
- **Its own rollover.** When a role nears about 70% of its slot, Lemonade has the model
  write a progress summary, wipes the slot, and continues from the summary. That is
  compaction, done inside Lemonade.
- **One at a time.** Only one hybrid request per model runs at once. Others wait, and
  return a "busy" error after 15 seconds. An ordinary request on the same model reuses
  the two slots and throws away their cached state.
- **Telemetry.** Each hybrid reply carries an `x_lemonade_hybrid` object: per-role
  capacity, the last measured prompt size per role, rollover counts and per-role
  timings. The usual `usage` numbers add up **all** internal model calls, so they
  overstate what any one role holds.
- **New errors.** For example, `hybrid_output_incomplete` (the reply was cut off or
  empty), busy, and history-mismatch refusals.

Costs, by its own account: extra internal model calls (routing, handoffs, checkpoint
summaries), more KV memory if each role keeps today's window, and summaries that can
leave details out.

---

## Why it could matter for GAIA

- **Long coding tasks get slower and then fail.** Each step re-sends every earlier file
  read, test log and diff. Prefill grows, and the run eventually hits the window. Hybrid
  keeps the worker's pile of tool output in a slot that is wiped after each subtask.
- **It tests sub-agents cheaply.** GAIA plans its own read-only delegation
  ([#3383](https://github.com/amd/gaia/issues/3383)). This trial shows what a planner and
  worker split is worth on one model, with the orchestration already built by someone else.
- **The overlap.** Both GAIA and Lemonade would now summarize history. Only one of them
  should own that job at a time. Under hybrid it is Lemonade, so GAIA's compaction must be
  off for that session.

---

## Where it collides with GAIA today

These findings come from reading gaiapy's code in November 2026. Nothing was run.

**Already compatible:**

- GAIA sends native tool calls and results with their original `tool_call_id`s.
- GAIA sends exactly one leading system message. It drops later system-role messages
  (`_structure_history` in `src/gaia/chat/sdk.py`).
- Mid-turn nudges, such as "you changed code, run the tests", are appended as new user
  messages. Appending is allowed.
- Extra request fields already reach Lemonade: unknown keyword arguments go into the
  request body on both the streaming and non-streaming paths (`lemonade_client.py`).
  Adding the opt-in fields needs no new plumbing.
- The stream watchdog counts any received bytes as activity, so Lemonade's keep-alive
  comments during hidden worker generation should prevent a false "stalled" verdict.
  Phase 0 still checks this.

**Collisions:**

| # | What GAIA does | Lemonade's rule | Effect | Plan |
|---|---|---|---|---|
| 1 | Rebuilds the system prompt mid-session: after a memory update, a document index, an MCP server change or a skill load (`rebuild_system_prompt`) | A changed instruction is refused | The next request fails | Phase 1: start a new hybrid session when the prompt changes, and log and count it. Phase 3 decides whether to freeze it instead |
| 2 | Shortens, drops or summarizes earlier turns to fit the budget (`select_history`, `clip_turn`, compaction) | Changed user messages or tool results are refused | Multi-turn chats fail | Phase 1 is single-turn only. Phase 3 replays history unshortened under hybrid |
| 3 | Overflow retry rewrites old tool results (`shrink_for_overflow`) | Same as above | The retry itself is refused | Under hybrid, skip the retry and show the error with a clear message |
| 4 | Context eviction stubs old results | Same | Refused | Off for local models already. Hybrid refuses to start if it is forced on |
| 5 | Models without native tool calls get tool history as plain text (`text_tool_history`) | Worker needs real tool-call IDs | Nothing can be delegated | Hybrid is allowed only for native-tool llama.cpp models |
| 6 | Sizes its window, history budget and reply cap from the loaded window (`context_window`, `_max_output_tokens`) | Each role gets only part of that window | GAIA thinks it has twice the room each role has, and can ask for a reply that cannot fit | Use the per-role `capacity_tokens` Lemonade reports |
| 7 | The Agent UI context meter counts the whole outer transcript (`context_usage`) | Outer transcript is not the model's context | The meter shows "full" when it isn't | Phase 3: show orchestrator and worker usage instead |
| 8 | Side requests use the same model: memory extraction, chat titles, answer retries | Only the main loop should opt in. Ordinary requests discard the slots' cache | Side requests could get pulled into hybrid, or slow the main loop, or hit "busy" | Opt in only on main-loop calls. Measure how often side requests run during a coding task |
| 9 | Error classification doesn't know the new errors | — | Users see raw backend errors | Map them to plain, actionable messages. This is an eval-required area per CLAUDE.md |
| 10 | GAIA's coding rules (verify after change, report honestly) live in its system prompt | The worker sees only the orchestrator's brief, not the full prompt | The worker may skip GAIA's rules | This is the main quality risk. Phase 2 measures it, and the harness already scores truthfulness |
| 11 | The request timeout scales with the window (`request_budget_seconds`) | One hybrid request may contain several hidden model calls | Long internal work could hit GAIA's timeout | Check in Phase 0. Raise the timeout only under hybrid if needed |

---

## Phase 0 — Private test bed (no GAIA code changes)

1. Build Lemonade from the branch and run it as a **separate** server on its own port,
   with its own config folder. The user's installed Lemonade is not touched.
2. Load `Qwen4-35B-A3B-GGUF`, GAIA's default on large machines, with
   `hybrid_coder_mode: true`. Confirm the per-role windows with `GET /v1/slots`.
3. Capture the exact requests GAIA sends during one `gaia eval tasks run --harness gaiacpp` coding task. GAIA's
   saved transcripts are its own summary record, not the raw requests, so the capture
   uses a small throwaway logging proxy between GAIA and Lemonade. That script is not
   GAIA code. Then replay a multi-step tool loop against the test server with the
   hybrid fields added. Confirm:
   - the requests are accepted and tool-call IDs round-trip;
   - `x_lemonade_hybrid` comes back on both streaming and non-streaming replies;
   - a deliberately changed system prompt or tool result is refused, which confirms
     collisions 1–3 are real;
   - a long hidden worker step does not trip GAIA's stall watchdog or timeout.

**Exit:** hybrid accepts GAIA's real request shapes. Otherwise, write up what broke and
send it to the Lemonade developer (Phase 4) before going further.

## Phase 1 — Experimental opt-in (one agent turn)

Everything here sits behind one environment variable, `GAIA_LEMONADE_HYBRID=1`. Nothing
appears in Settings, the TUI or any picker. Per CLAUDE.md, GAIA offers only what it has
proven.

- **Load.** Pass `hybrid_coder_mode: true` when GAIA loads the model. The total window
  comes from the existing `GAIA_CTX_SIZE` override, so each benchmark arm sets its size
  explicitly.
- **Requests.** Only the agent loop's own model calls add `hybrid_coder_mode: true` and a
  session ID. Memory extraction, titles and retries never do. In this phase the session
  ID is unique per agent turn, because the benchmark tasks are single-turn.
- **System prompt changes.** When the system prompt changes mid-turn, start a new session
  ID and record that it happened (collision 1). This throws away the orchestrator's
  private notes, so it is counted, not hidden.
- **Refuse loudly instead of degrading.** Starting with hybrid on is an error, naming
  what to change, when the model is cloud, NPU or not native-tool, or when context
  eviction is forced on. Under hybrid, an overflow does not trigger the rewrite retry
  (collision 3). It surfaces as an error.
- **Context accounting.** Under hybrid, GAIA's window and reply cap use the per-role
  `capacity_tokens` (collision 6).
- **Telemetry.** Save each step's `x_lemonade_hybrid` into the turn's performance stats,
  where the benchmark reports already read numbers from.
- **Errors.** Classify `hybrid_output_incomplete`, busy and history-mismatch errors
  into plain messages (collision 9).
- **Tests.**
  - Unit tests check the *shape* of outgoing requests: the flag is on main-loop calls
    and absent from memory extraction and titles; the load body is correct; the session
    rotates when the prompt changes.
  - One real integration test runs against the Phase 0 server. Per CLAUDE.md, mocks prove
    only that a call was made, not that it is valid.

## Phase 2 — Benchmark and stop/go decision

**Agent.** gaiacpp, run with `gaia eval tasks run --harness gaiacpp`.

**Where.** The Strix Halo machine, one eval at a time. Only a large-memory machine can
hold Qwen4 with a doubled KV cache.

**Model.** `Qwen4-35B-A3B-GGUF`. Optionally add a small smoke run on
`Gemma-4-E4B-it-GGUF`. A small model may plan and delegate poorly, and that would be
worth knowing.

**Three arms:**

| Arm | Mode | Window | What it isolates |
|---|---|---|---|
| A | Normal | 64K | Today's baseline |
| B | Hybrid | 64K total (≈32K per role) | Same memory as today: does the split pay off with no extra memory? |
| C | Hybrid | 128K total (≈64K per role) | Same per-role window as today: best case, at double the KV memory |

**Tasks**, all from the existing outcome-scored harness `gaia eval tasks`
(`src/gaia/eval/flagship_tasks.py`, task list in `eval/tasks/`):

- Toybox coding tasks: bug fix, refactor, write tests. Also the "messy repo" variants:
  red suite, flaky test, dirty tree, big log, hanging test. *The big-log and long tasks are
  where context piles up.*
- Git tasks: merge conflict, bisect, detached HEAD.
- The TheRock tasks: real fixes in a large real repository, the closest thing to a long
  session.
- The SWE-bench Verified "smoke" and "hard" subsets (`eval/tasks/swebench_subsets.json`).

Each task runs **3 times per arm**. Results on these tasks already flip between runs, and
the Lemonade developer reports variable results too.

**What gets measured:**

- *Quality:* the task's own checks pass, no files it had to leave alone were changed,
  and the blind judge's quality and "truthful" scores. Truthful means it claimed no work
  it didn't do. The harness already scores all of these.
- *Context:* largest prompt any single model call read (outer transcript vs. per role);
  total tokens actually prefilled, i.e. not served from cache; number of rollovers.
- *Speed:* wall time per task, time to first visible output, model calls per GAIA step.
- *Reliability:* hybrid errors by type, busy errors, session rotations from prompt
  changes, timeouts.

A separate diagnostic pass with `LEMONADE_HYBRID_PROFILE=1` shows real slot occupancy.
It is kept out of the timed runs because it slows them down.

**Go to Phase 3 only if all hold:**

1. Quality is at least the baseline, within run-to-run noise.
2. Context or wall time is clearly better on the long tasks.
3. Every new failure type ends in a clear message, never a lost turn.

Otherwise stop. Report the negative result (Phase 4) and leave the experiment code
behind the flag, or remove it.

## Phase 3 — Multi-turn chat (only on "go")

- Session ID = the Agent UI / TUI chat session, so one hybrid session spans many turns.
- Under hybrid, replay earlier turns **unshortened**, because Lemonade now owns what the
  model sees (collision 2). Keep Lemonade's 32 MiB outer-request limit as a hard, clearly
  reported limit.
- Decide how to handle system prompt changes across turns (see open question 2).
- The context meter shows orchestrator and worker usage from `x_lemonade_hybrid`
  (collision 7).
- Eval categories that touch prompts, tools and error handling, per CLAUDE.md's
  eval-required list.
- Docs and tests updated together.
- It stays opt-in until it has passed evals on the hardware and the setup journey from a
  clean PC, and Lemonade has shipped it in a release GAIA pins.

## Phase 4 — Feedback to the Lemonade developer

Send whatever we learn, including negative results. Likely topics:

- Which GAIA behaviors collide with the strict history check, and whether Lemonade could
  accept an *appended* instruction change instead of refusing it.
- Whether the worker could optionally see the client's full system prompt (collision 10).
- `GET /v1/slots` shows only the most recently used model. A per-model form would help
  clients that run an embedder alongside.
- Quality, context and speed findings.

Per GAIA's practice, any change *to Lemonade* goes as feedback, not a pull request,
unless you decide otherwise.

---

## Open questions for you

1. **Arms.** Run both B (same memory) and C (same per-role window), or only one?
   Recommendation: both, because they answer different questions.
2. **System prompt changes.** For Phase 3, rotate the session (simple, but loses the
   orchestrator's notes) or freeze the prompt for the session and send changes as user
   messages (keeps notes, but changes GAIA's prompt behavior)? Phase 2's rotation count
   will show how often this happens.
3. **Gemma-4-E4B.** Include a small-model smoke run in Phase 2?
4. **Sharing numbers.** GAIA keeps eval figures out of public channels. Is a private
   message to the Lemonade developer the right place for the Phase 2 numbers, with only
   qualitative findings in public?

## Risks

- **The branch is moving.** Pin the commit used for each run and record it with the
  results.
- **Summaries drop details.** Rollover summaries are model-written. A lost detail shows up
  as a quality loss on long tasks, which is what Phase 2 measures.
- **Background work competes for the model.** Memory extraction during a coding task uses
  the same model and can slow or block hybrid requests. Phase 2 counts busy errors.
- **No restart recovery.** If Lemonade restarts mid-task, the hybrid session is gone.
  That is acceptable for a benchmark. For real chats it needs a clear message (Phase 3).
