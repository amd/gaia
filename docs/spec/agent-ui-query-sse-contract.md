# `/query` SSE Event Contract (Agent UI v2)

> **Internal design spec** — not published to the Mintlify docs site (`.md`, not
> registered in `docs/docs.json`), matching the sibling `docs/spec/*.md` design
> specs. Integrator-facing rendering lands with the agent's own docs in #2016.
>
> **Status:** Frozen (v2 wire contract). This document is the single source of
> truth for the `POST /v1/<agent>/query` request body and the Server-Sent Events
> (SSE) response stream. Every v2 surface — the sidecar `/query` endpoint, the
> daemon streaming relay, the frontend render map, the `gaia <agent>` CLI, and
> `gaia api` — codes against **this** vocabulary. Freezing it first stops each
> surface from inventing a private dialect.
>
> **Tracks:** [#2015](https://github.com/amd/gaia/issues/2015) (this spec),
> epic [#2014](https://github.com/amd/gaia/issues/2014) (Agent UI v2, Phase 0).
> **Design source:** the Agent UI v2 design (removed from the tree; this document is now the source of truth).
> **Consumer:** the flagship `gaia` sidecar serves this contract as
> `POST /v1/gaia/query`. The standalone email agent that first implemented it
> ([#2016](https://github.com/amd/gaia/issues/2016)) has been removed.

---

## 1. Scope and intent

The loop→SSE seam already exists in-process:
[`src/gaia/ui/sse_handler.py`](../../src/gaia/ui/sse_handler.py)
(`SSEOutputHandler(OutputHandler)`) turns every agent-loop `console.print_*`
call into a typed JSON event on a `queue.Queue` that a streaming endpoint drains.
**But the handler emits its own vocabulary**
(`status` / `step` / `thinking` / `plan` / `tool_start` / `tool_args` /
`tool_result` / `tool_end` / `chunk` / `answer` / `permission_request` / …),
which is **not** the v2 contract below.

This document defines two things and freezes the boundary between them:

1. **The target wire contract** (sections 3 to 5): the twelve canonical event types
   plus the `/query` request body. Integrators depend on this and nothing else.
2. **The translation map** (§6) — a total, source-exhaustive mapping from the
   in-process handler's vocabulary onto the twelve canonical types, so the v2
   translation layer (built in #2016) can be implemented with **no source event
   left unmapped**.

`/query` is therefore "run the agent with an SSE handler, translate its events to
the canonical vocabulary, and expose the queue as `text/event-stream`" — not
net-new agent instrumentation.

---

## 2. `POST /v1/<agent>/query` — request

**Method / path:** `POST /v1/<agent>/query`
**Request `Content-Type`:** `application/json`
**Response `Content-Type`:** `text/event-stream`

### 2.1 Request body

```json
{
  "query": "Triage my inbox and draft replies to anything urgent.",
  "run_id": "0f9c2b6e-2c4a-4b1e-9d6a-1e2f3a4b5c6d",
  "context": [
    {"role": "user", "content": "earlier turn"},
    {"role": "assistant", "content": "earlier reply"}
  ],
  "model": "Gemma-4-E4B-it-GGUF",
  "provider": "lemonade",
  "max_steps": 20,
  "session_id": "3c1b9e2a-...-uuidv4"
}
```

### 2.2 Field schema

| Field | Type | Required | Notes |
|---|---|---|---|
| `query` | string | **yes** | The natural-language request driving the agent loop. Non-empty. |
| `run_id` | string (UUIDv4) | **yes** | **Host-minted** streaming-run handle. See §2.3. |
| `context` | array of `{role, content}` objects | **yes** | The relevant transcript slice, **pushed in the body**. May be an empty array `[]` for a fresh conversation, but the field must be present. See §2.4. |
| `model` | string | no | Model id override. Omitted ⇒ the sidecar's default model. |
| `provider` | string | no | LLM provider override. The flagship (`gaia`) accepts `lemonade` / `claude`. Omitted ⇒ sidecar default. `openai` is rejected — #3899 retired the generic `openai`/`litellm` backends repo-wide. |
| `max_steps` | integer ≥ 1 | no | Agent-loop step ceiling. Omitted ⇒ the sidecar's configured default. |
| `can_answer_questions` | boolean | no | Whether **this caller** can render a `needs_input` event and POST the answer (§5.1). **Send only to a peer at contract ≥ 2.6** — an older sidecar 422s the unknown field (see §7). *The flagship (`gaia`) agent's field is `Optional[bool]` defaulting to `None`, and only an *explicit* `false` turns answering off — an omitted field behaves as answerable. A caller that cannot answer must send `false`, or the run parks until the question times out, which is indistinguishable from a hang. |
| `session_id` | string, `^[A-Za-z0-9_-]{1,128}$` | no | Opaque conversation id, host-minted once per conversation and reused across turns (#2829). **Send only to a peer at contract ≥ 2.12** — an older sidecar 422s the unknown field (see §7). Omitted ⇒ today's stateless behaviour: a throwaway agent per call. Present ⇒ the run resolves the SAME agent every other turn on this id used, so a reference to something an earlier turn surfaced (e.g. "reply to number 1") can resolve. See §2.4. |
| `reasoning` | boolean | no | **Flagship (`gaia`) only, contract ≥ 2.22** — an older sidecar 422s the unknown field (see §7). `true` streams the model's reasoning as `reasoning` events (§4) instead of folding it into `status` lines, for a client that shows reasoning on its own. Omitted ⇒ `false`, today's behaviour. |
| `documents` | array of strings (absolute file paths) | no | **Flagship (`gaia`) only, contract ≥ 2.16** (#4166) — an older flagship 422s the unknown field (see §7). The files the user attached to this conversation. Send the whole set on every turn; the agent indexes the ones it has not indexed yet before the turn runs, so a file attached mid-conversation is read on the next turn, and drops any file an earlier turn sent that this one leaves out (an empty list drops them all). Each path is granted as that exact file — never its folder — and a relative path is a 422. A file that is missing, a folder, or a secret the path policy refuses is named as not indexed in the turn's `index_documents` step, and the turn still runs. See §2.5. |
| `allowed_paths` | array of absolute path strings | no | **Flagship (`gaia`) only, contract ≥ 2.18** — an older flagship 422s the unknown field (see §7). Caller-computed conversation scope. A new session gets exactly this scope; a retained session gains newly supplied entries and keeps what the user granted; `GAIA_ALLOWED_PATHS` can only narrow it. A relative path is a 422. This is an access allowlist, not the chat working directory. Omitted ⇒ the agent's default scope. |
| `memory` | `"on"` \| `"private"` \| `"off"` | no | **Flagship (`gaia`), contract ≥ 2.18** — an older peer 422s the unknown field (see §7). Controls whether this turn may read or write memory. `private` and `off` suppress all reads and writes, including errors and lessons. Send it every turn when the caller owns the setting; omit it to retain the agent's current mode. |
| `changes_turn_id` | string matching `^\d{14}-[0-9a-f]{8}$` | no | **Flagship (`gaia`) only, contract ≥ 2.19** — an older flagship 422s the unknown field (see §7). Records file changes for this turn's Undo history. Requires `session_id`; omit it to record no changes. |
| `surface` | `"agent_ui"` \| `"tui"` \| `"cli"` | no | **Flagship (`gaia`) only, contract ≥ 2.20** — identifies the front-end so provider errors and feature wording fit the caller. Omit for headless callers. |
| `internet_off` | boolean | no | **Flagship (`gaia`) only, contract ≥ 2.23** — when true, filters recognised web tools and commands for this retained session. Scripts can still go online. A selected cloud model still receives messages. Send the flag every turn when the caller owns the setting. Omit it to retain the current mode. |
| `working_directory` | string (absolute path) | no | **Flagship (`gaia`) only, contract ≥ 2.24** — chat workspace for resolving relative file paths. It is separate from `allowed_paths`, which controls access. Relative paths are rejected with 422. |
| `turns` | array of arrays of objects | no | **Flagship (`gaia`) only, contract ≥ 2.25**: earlier turns as the model saw them, including tool calls and results. Send `turns` instead of `context`; `context` must then be `[]`. `turns: []` clears retained history and enables `final.model_messages` and the pre-answer `context_usage` event (contract ≥ 2.28). |
| `turns_complete` | boolean | no | **Flagship (`gaia`) only, contract ≥ 2.34**: `turns` is the whole chat, first turn first. With chat summaries on (`history_compaction` in `~/.gaia/config.json`, on by default; `GAIA_HISTORY_COMPACTION` overrides) and a `session_id`, the agent folds older turns that no longer fit into a stored summary instead of dropping them. The Agent UI sends it, with every turn, only when summaries are on as it reads them. `gaiacpp` reports 2.27 but takes it, listing `turns_complete: true` in `/version`'s `capabilities`; it needs `turns` and a `session_id` there (422 otherwise). |
| `time_limit`, `disallowed_tools`, `no_web`, `no_skills`, `skip_permissions`, `full_access` | integer ≥ 1, array of strings, booleans | no | **Flagship (`gaia`) only, contract ≥ 2.32** — the `gaia -p` flags, for a one-shot run: beside a `session_id` they are a 422, so no session inherits them. `skip_permissions` / `full_access` need an authenticated caller (403 otherwise). A `disallowed_tools` glob matching no tool is a 400. `final` reports `time_limit_reached` and `withheld_tools`. `gaiacpp` reports 2.27 but applies them, listing them on `/version` as `capabilities.one_shot_fields`: detect them by that or by 2.32. On `gaiacpp` an unmatched glob is an in-stream `error` of `status` 400. |
| `vision_model`, `vision_unavailable` | string (model id), string | no | **`gaiacpp` only**, listed on `/version` as `capabilities.vision_model: true`; the Python flagship picks its own and 422s the fields. `vision_model` is the model `analyze_image` reads pictures with this turn, on the same model server as the chat; `vision_unavailable` says why no model can, and `analyze_image` then answers with it and sends the picture nowhere. The Agent UI picks by the Python agent's rule (`vision_reader` in `lemonade_client.py`), and the daemon adds the same pick to a relayed turn that names a model and carries neither field, so a TUI turn gets it too. Both omitted ⇒ `--vision-model`, else the chat's own model. An empty string, a non-string, or both at once is a 422. |
| `reasoning_effort` | string (one word, e.g. `low`, `high`) | no | **`gaiacpp` only**, listed on `/version` as `capabilities.reasoning_effort: true`. How hard the model thinks this turn, sent to the model server as `reasoning_effort` on every request the turn makes. The Agent UI sends the level saved for the turn's model (`thinking_levels` or a native level in `chat_sampling`); the Python flagship's model client reads that setting itself. Without an explicit `sampling.enable_thinking` switch, omitted or null ⇒ as launched (`GAIA_REASONING_EFFORT`), else the level saved for the turn's model in `config.json` (`thinking_levels`), else a hosted model is sent `cloud_reasoning_effort` (dropped, with a warning, by one that refuses it) and a local model nothing; a saved level the model no longer takes ends the turn with an error naming the fix. One turn's level never carries into the next. An empty string, a non-string, or more than one word is a 422. |
| `sampling` | object | no | **`gaiacpp` only** when `/version` reports `capabilities.sampling: true`. Omit for `gaiapy` and older agents. Each field overrides the model defaults for this turn only. Zero is explicit. The Agent UI sends the local model's saved overrides from `chat_sampling`. The optional boolean `enable_thinking` is for local Lemonade models only. Either value replaces a launch or saved effort. Combining it with a `reasoning_effort` string, sending null for sampling or a member, or sending unknown or invalid members returns 422. |
| `ctx_size` | integer (tokens, 1024 or more) | no | **`gaiacpp` only**, listed on `/version` as `capabilities.ctx_size: true`. The context window the turn's model is loaded with. `gaiacpp` loads its own model and, sent none, reloads it at its launch window (`--ctx-size`, else 32768) after an idle unload or a crash. With no window from the request, `--ctx-size`, `GAIA_CONTEXT_SIZE` or `GAIA_CPP_CTX_SIZE`, a local model loads at the size chosen in GAIA (`GAIA_CTX_SIZE`, then `context_sizes`), else never below its own smallest window (`min_ctx_size`). The Agent UI sends the window this PC gives the turn's model (`resolve_ctx_size`: sized to memory, or the size chosen in Settings) for a local model, and none for a cloud model. A model already loaded with a larger window is kept. One turn's window does not carry into the next. |
| `reply_style` | `"text"` \| `"voice"` | no | **`gaiacpp` only**, listed on `/version` as `capabilities.reply_style: true`. `voice` marks a spoken turn (voice mode): the answer opens with `<spoken>…</spoken>`, which the client reads aloud, and a short status line comes before each tool call. It applies to one turn, and any other value is a 422. The Agent UI and the TUI start no voice turn on an agent without the capability and say to update GAIA. |
| `browser_pane_file` | string (absolute path) | no | **`gaiacpp` only**, listed on `/version` as `capabilities.browser_pane_file: true`. The discovery file of the GAIA desktop window the message came from, so the turn's browser tools use that window's browser pane. Absent, `gaiacpp` uses its own default. A relative path is a `422`. |
| `scripted_declines` | array of strings | no | **`gaiacpp` only**, listed on `/version` as `capabilities.scripted_declines: true`. Eval-only: shell commands the host's scripted user will decline. A matching `bash_execute` call is put to the host despite pre-approval, grants, and the sandbox executor, so the scripted decline reaches the permission path. Send the current list on each turn while a script is active. A missing or null field clears the current chat's script. |

```jsonc
// JSON Schema (draft 2020-12) — request body
{
  "$id": "gaia:/query:request",
  "type": "object",
  "additionalProperties": false,
  "required": ["query", "run_id", "context"],
  "properties": {
    "query":     { "type": "string", "minLength": 1 },
    "run_id":    { "type": "string", "format": "uuid" },
    "context": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["role", "content"],
        "properties": {
          "role":    { "enum": ["user", "assistant", "system", "tool"] },
          "content": { "type": "string" }
        }
      }
    },
    "model":     { "type": "string" },
    "provider":  { "type": "string" },
    "max_steps": { "type": "integer", "minimum": 1 },
    "can_answer_questions": { "type": "boolean", "default": false },
    "session_id": { "type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$" },
    "documents": { "type": "array", "items": { "type": "string" } },
    "allowed_paths": { "type": "array", "items": { "type": "string" } },
    "memory": { "enum": ["on", "private", "off"] },
    "changes_turn_id": { "type": "string", "pattern": "^\\d{14}-[0-9a-f]{8}$" },
    "surface": { "enum": ["agent_ui", "tui", "cli"] },
    "internet_off": { "type": "boolean" },
    "working_directory": { "type": "string" },
    "turns": {
      "type": "array",
      "items": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "role": { "enum": ["user", "assistant", "system", "tool"] }
          }
        }
      }
    },
    "reasoning": { "type": "boolean", "default": false },
    "time_limit": { "type": "integer", "minimum": 1 },
    "disallowed_tools": { "type": "array", "items": { "type": "string", "minLength": 1 } },
    "no_web": { "type": "boolean", "default": false },
    "no_skills": { "type": "boolean", "default": false },
    "skip_permissions": { "type": "boolean", "default": false },
    "full_access": { "type": "boolean", "default": false },
    "vision_model": { "type": "string", "minLength": 1 },  // gaiacpp only
    "vision_unavailable": { "type": "string", "minLength": 1 },  // gaiacpp only; not with vision_model
    "reasoning_effort": { "type": ["string", "null"], "pattern": "^[a-z][a-z0-9_-]{0,31}$" },  // gaiacpp only
    "sampling": {  // gaiacpp only
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "temperature": { "type": "number", "minimum": 0, "maximum": 2 },
        "top_p": { "type": "number", "minimum": 0, "maximum": 1 },
        "top_k": { "type": "integer", "minimum": 0, "maximum": 2147483647 },
        "min_p": { "type": "number", "minimum": 0, "maximum": 1 },
        "repeat_penalty": { "type": "number", "minimum": 0 },
        "enable_thinking": { "type": "boolean" }
      }
    },
    "ctx_size": { "type": "integer", "minimum": 1024 },  // gaiacpp only
    "browser_pane_file": { "type": "string" },  // gaiacpp only; absolute path
    "scripted_declines": { "type": "array", "items": { "type": "string" } }  // gaiacpp only; eval scripted-user declines
  },
  "not": {
    "required": ["sampling", "reasoning_effort"],
    "properties": {
      "sampling": { "required": ["enable_thinking"] },
      "reasoning_effort": { "type": "string" }
    }
  },
  "dependentRequired": {
    "changes_turn_id": ["session_id"]
  },
  "allOf": [
    {
      "if": { "required": ["turns"] },
      "then": { "properties": { "context": { "maxItems": 0 } } }
    }
  ]
}
```

### 2.3 The host mints `run_id` (cancellable from the instant the request is sent)

The **host mints `run_id`**, not the sidecar (§0.1). Cancellation
(`POST /v1/<agent>/query/{run_id}/cancel`, §0.13) and the confirmation flow
(§0.4) key off it. If the sidecar minted the id, a "Stop" pressed before the
first SSE event would have no id to cancel — a race window. Because the client
already knows `run_id` at request time, the run is cancellable from the instant
the request is sent, before any event has streamed back.

### 2.4 Context is pushed, never pulled

The host owns the transcript (§0.9) and passes the relevant slice as `context`.
The sidecar stays **stateless** and never reads other sessions back over the
`/host/v1/*` callback (§0.11 scoping forbids it anyway). A pushed slice and a
pulled one therefore can't disagree.

**Unless `session_id` is sent (#2829, schema 2.12).** Then the run resolves a
real, persistent agent keyed on that id instead of a throwaway one, so
whatever the agent itself accumulates outside `conversation_history` (e.g. a
just-surfaced reference an in-process tool cached) survives to the next turn.
`context` is still pushed and still REPLACES the agent's
`conversation_history` every turn — it is never read back from the sidecar —
so the two mechanisms complement rather than duplicate each other: `context`
is the host-owned transcript, the session is the agent's own working state.
A `session_id` the sidecar has never seen (e.g. it restarted mid-conversation
— the session registry is in-memory) is surfaced as a one-time `status`
event, never a silent cold start.

### 2.5 Attached documents (schema 2.16)

A relayed agent cannot see the host's session table, so the files a user
attached to a chat travel in `documents` (#4166). The Agent UI sends them only
to a flagship at contract ≥ 2.16, every turn, an empty list when none are
attached, so a document the user detached or deleted from the library leaves
the agent's index. Against an older flagship, a chat with
attached documents stops before the turn with an `agent_error` that says to
update the agent or remove the documents. Answering without them would read
as "no documents are indexed" about a file the user can see attached.

---

## 3. Response stream framing

- **Transport:** `text/event-stream`. One canonical event per SSE `data:` line,
  each line a single JSON object discriminated on `type`.
- **Terminal event:** exactly one `final` **or** one `error` ends a run. After it
  the server closes the stream. (The in-process handler's `None` queue sentinel
  in `signal_done()` maps to *stream close*, not to a wire event.)
- **Ordering:** `status`/`token`/`tool_call`/`tool_result` may interleave freely
  during a run. `needs_confirmation` pauses the logical run pending the §0.4
  handoff. A terminal `final`/`error` is always last.
- **Undo finalization:** recording finishes before the terminal event. If saving
  undo history also fails after a failed turn, a `status` warning reports the undo
  failure and the terminal `error` preserves the original turn error. A successful
  answer is likewise preserved when only undo saving fails. Both failures remain
  available in the server log.

---

## 4. The twelve canonical event types

The contract is exactly these `type` values (design §0.2 — the original seven,
plus `needs_input` added as an additive MINOR by #2469, `reasoning`, sent
only on request, by contract 2.22, `context_usage`, streamed before the
answer by contract 2.28, `draft`, a tool call's text as it is written, and
`speed`, streamed while a local model writes, by contract 2.33).
No others are valid on
the wire; a receiver applies the §7 unknown-type rule to anything else.

| `type` | Payload | UI effect |
|---|---|---|
| `status` | `{message, level?, phase?, words?, chars?, queue?, lines?, retracts_answer?, key?, params?}` (§4.4; the stdio transport adds model fields, §10.3) | progress line / spinner label. `level: "warning"` means the agent is warning the user (for example, configured MCP servers were dropped): show it as a warning, not only as the live line. With `level: "warning"` the event may also carry `key` (a locale message key) and `params` (its string-valued interpolations) so a client renders the warning in its own language, falling back to `message` for a key it does not know. `retracts_answer: true` (phase `answer_restart`) means the reply was cut off and the step starts over: drop the `token` text since the last `tool_call` and show `message` in its place. With phase `answer_check` it means the end-of-turn check is rewriting the answer: drop that text the same way, so the turn shows one answer |
| `token` | `{delta}` | stream assistant text |
| `reasoning` | `{delta, retracts_answer?}` | stream the model's reasoning, apart from the answer. Sent only when the request asked for it (`reasoning: true`, contract ≥ 2.22); pieces keep their own spacing, so a client joins them as they come. `retracts_answer: true` means the `token` text since the last `tool_call` was this reasoning (a model whose template opened the block sends only `</think>`): drop it from the answer shown so far |
| `tool_call` | `{tool, args}` | "using tool" card |
| `tool_result` | `{tool, render?, data}` | if `render` set (e.g. `email_pre_scan`), draw the typed card from `data`; else a generic result card |
| `context_usage` | `{window, used, turns_in_view, turns_hidden, measured?, ...}` | update the composer's context meter; **not terminal**. The sidecar streams it before the answer for a caller that sent `turns` (contract ≥ 2.28), in the same shape an in-process turn streams at turn start, so the meter fills during a long turn instead of waiting for `final`. It also follows every model call, so a long turn's growth (thinking sent back included) shows while it runs. With `measured`, `used` is Lemonade's own count of that request (`x_lemonade_context`: prompt plus reply) and `window` the window one request gets on the server; the parts are estimates fitted to it and `other` is what they leave over. From `gaiacpp` on an online model, `measured.source` is `"provider"`: `used` is the provider's own `usage` and `window` the one GAIA runs that model at. Without it every number is GAIA's estimate |
| `draft` | `{tool, text, target?}` | preview what a tool call is writing, such as a file `write_file` is about to save; **not terminal**. Each one carries the whole text so far, at most four a second, so a client replaces the last; `target` is the file it is for, once the call has named it. The `tool_call` that follows is what ran: a client with no preview ignores drafts |
| `speed` | `{tokens, ms}` | show how fast the model is writing; **not terminal**. `tokens` written after the first, over `ms` milliseconds since it, at most twice a second while the model writes (contract ≥ 2.33). Sent only for a model that streams one token per delta (llama.cpp's GGUF builds), never for a cloud model, and not while a tool call's arguments stream. The measured speed comes with the turn's `performance` |
| `needs_confirmation` | `{run_id, action, summary, confirm_id?, always_scope?, always_label?, risk?, tool_label?, args?, args_truncated?, prompt_context?, rerun_question?, needs_person?, confirm_url?}` | show approve/deny; on approve continue per §0.4. **Terminal** under the stateless model. `risk` is `read`, `write`, `execute` or `destructive` — what the call does, read from its arguments; absent when the agent has no reading, and the client then labels by tool. `args` is the gated call's arguments exactly as the model sent them, each value capped at 64,000 characters (`args_truncated: true` when one was cut): `summary` shortens long code, so a client shows `args` to let the user read all of it, and a policy client matches its rules on `args` alone. What the agent adds to the prompt goes in `prompt_context`, never `args`: `working_directory` (where a shell call runs, when the model's arguments don't say it) `risk_note` (why the agent's checks don't cover the call), `file_path` (where a relative write lands) and `script` (for `execute_python_file`, the file's content as read when the prompt was built, capped at 400 lines with the rest counted in `hidden_lines`, or `unreadable` saying why there is none). `rerun_question` is set when the call repeats an effect the user declined earlier in the same request: show it as the prompt's own text and offer allow once or deny, never "always" (no `always_scope` comes with it). `needs_person: true` means only a person's answer approves the call, never a grant or full access |
| `needs_input` | `{run_id, request_id, question, options, allow_free_text, sensitive?, respond_url, timeout_seconds?}` | show the question and its options; POST the answer to `respond_url`. **Not terminal** — the run resumes on the same stream (§5.1) |
| `final` | `{answer, usage?, failed?, failure?, provider_error?, failure_detail?, performance?, context?, context_error?, model_messages?, route?, session_created?, time_limit_reached?, withheld_tools?, skipped_tools?}` | finalize the message; terminal. `failed: true` means a model failure ended the turn and `answer` explains what happened and what is unfinished — record the run as failed, not done. `failure: "model_server_down"` means the local model server took no connection (cloud models go through it too), so offer to start it rather than blaming the cloud provider; older binaries never send `failure`. `failure: "reply_cut"` means the reply broke off part-way: `answer` is the text already written, a blank line, then a plain sentence saying what happened, so keep it all. A cloud provider that drops the connection, takes too long to answer or can't be reached (this PC offline, nothing accepting the connection, a secure connection that fails) is a `reply_cut` too, even before any text: `answer` is then only the sentence, which names the provider and what went wrong, quoting the connection error itself for a network fault it has no plain words for. It is sent even when the server then answers its health check with an error; only a server nothing answers at gives `model_server_down`, whose `answer` keeps the text the same way. `failure_detail`, sent with both, is the technical reason, including that health-check error: log it, don't show it. `performance` reports measured turn timings, `context` reports the context-meter payload, `context_error` explains why that measurement was unavailable, `model_messages` carries the model-facing trace when the caller sent `turns` (contract >= 2.25), `route` is a `hybrid` session's routing decision, whose `model` is the concrete model the turn ran on: bill and label the turn by it (contract >= 2.29), and `session_created: true` (contract >= 2.31) means the sidecar built a fresh agent for this turn — eviction, a restart, or first use — so a client tracking state that assumed the old agent instance survived (a path approved at a prompt) must drop only what it held *before this turn started*, not what this same turn's own prompt just approved. A one-shot run's `time_limit_reached: true` says its `time_limit` stopped the turn (treat it as incomplete), and `withheld_tools` lists the tools its restrictions withheld (contract >= 2.32). On a `surface: "cli"` run nobody can answer, a gated call is denied and the turn goes on; when a later tool call still succeeds, the answer stands with a note naming the skipped step and `skipped_tools` lists the denied tools |
| `error` | `{detail, status, session_created?}` | surface the actionable error verbatim; terminal. `session_created` (contract >= 2.31): same meaning as on `final` — the agent was rebuilt this turn whether or not it produced an answer |

On a failed `final`, `gaiacpp` can include `provider_error` with the full `model`
id and numeric `status_code` from the provider's stream. The Agent UI records
404 as `provider_model_missing`, 403 as `provider_refused` and 429 as
`provider_rate_limited` in `done.failure`. Only the last offers a retry.

A `:`-prefixed SSE comment may appear at any point as a heartbeat. It carries no
payload and every conformant reader skips it, but it MUST reset any read-idle
watchdog — a run parked on a `needs_input` question is otherwise
indistinguishable from a dead one.

### 4.1 JSON Schema per type

```jsonc
// status
{ "type": "object", "additionalProperties": false,
  "required": ["type", "message"],
  "properties": {
    "type":    { "const": "status" },
    "message": { "type": "string" },
    "level":   { "const": "warning" }, // optional; absent for progress lines
    "phase":   { "type": "string" },   // optional, §4.4
    "words":   { "type": "integer" },  // with phase "reasoning"
    "chars":   { "type": "integer" },  // with phase "tool_call"
    "queue":   { "type": "object" },   // with phase "model_queue", §4.4
    "lines":   { "type": "array", "items": { "type": "string" } },  // with phase "command_output", §4.4
    "retracts_answer": { "type": "boolean" },  // with phase "answer_restart" or "answer_check", §4.4
    "key":     { "type": "string" },   // optional, with level "warning": locale key for `message`
    "params":  { "type": "object", "additionalProperties": { "type": "string" } }  // optional, with `key`
  } }

// token
{ "type": "object", "additionalProperties": false,
  "required": ["type", "delta"],
  "properties": {
    "type":  { "const": "token" },
    "delta": { "type": "string" }   // an incremental chunk of assistant text
  } }

// tool_call
{ "type": "object", "additionalProperties": false,
  "required": ["type", "tool", "args"],
  "properties": {
    "type": { "const": "tool_call" },
    "tool": { "type": "string" },
    "args": { "type": "object" },    // {} when the tool takes no arguments
    "mcp_server":       { "type": "string" },  // optional, MCP tools only: mcp_servers.json key
    "mcp_server_label": { "type": "string" },  // optional: the connector's name, e.g. "Git"
    "mcp_tool":         { "type": "string" }   // optional: the server's own tool name
  } }

// tool_result
{ "type": "object", "additionalProperties": false,
  "required": ["type", "tool", "data"],
  "properties": {
    "type":   { "const": "tool_result" },
    "tool":   { "type": "string" },
    "render": { "type": "string" },  // optional card key, e.g. "email_pre_scan"
    "data":   {}                     // structured result; shape is render-specific
  } }

// needs_confirmation
{ "type": "object", "additionalProperties": false,
  "required": ["type", "run_id", "action", "summary"],
  "properties": {
    "type":        { "const": "needs_confirmation" },
    "run_id":      { "type": "string", "format": "uuid" },
    "action":      { "type": "string" },   // e.g. "send", "archive", "input"
    "summary":     { "type": "string" },   // the literal text the user approves
    "confirm_id":  { "type": "string" },   // echoed back by a live decision channel
    "always_scope": { "type": "string" },  // what an "always" answer grants; absent = don't offer it
    "risk":        { "enum": ["read", "write", "execute", "destructive"] },
    "tool_label":  { "type": "string" },   // the tool in plain words
    "args":        { "type": "object" },   // exactly the model's arguments, values capped
    "args_truncated": { "const": true },   // a value in args was cut
    "rerun_question": { "type": "string" }, // repeats a declined effect: the card's text; allow once only
    "needs_person": { "const": true },     // only a person's answer approves it
    "prompt_context": {                    // what the agent adds; never part of the call
      "type": "object", "additionalProperties": false,
      "properties": {
        "working_directory": { "type": "string" },
        "risk_note":         { "type": "string" },
        "file_path":         { "type": "string" },  // where a relative write lands
        "script":            { "type": "object" }   // execute_python_file: {text, hidden_lines} or {unreadable}
      } },
    "confirm_url": { "type": "string" }    // resume-model only (§0.4); omitted under stateless
  } }

// needs_input  (added #2469 — additive MINOR; resolves §9 Q3)
{ "type": "object", "additionalProperties": false,
  "required": ["type", "run_id", "request_id", "question", "options", "allow_free_text"],
  "properties": {
    "type":            { "const": "needs_input" },
    "run_id":          { "type": "string", "format": "uuid" },
    "request_id":      { "type": "string" },   // identifies THIS question within the run
    "question":        { "type": "string" },   // the literal text the user answers
    "options": {                               // 0-4 mutually exclusive answers
      "type": "array",
      "items": {
        "type": "object", "additionalProperties": false,
        "required": ["value", "label"],
        "properties": {
          "value":       { "type": "string" }, // what goes back on the wire
          "label":       { "type": "string" }, // what the user picks
          "description": { "type": "string" }  // what choosing it DOES
        }
      }
    },
    "allow_free_text": { "type": "boolean" },  // typed answers accepted too
    "sensitive":       { "type": "boolean" },  // the answer is a credential: mask it
    "respond_url":     { "type": "string" },   // /v1/<agent>/query/{run_id}/respond
    "timeout_seconds": { "type": "integer" }   // after this the run fails loudly
  } }

// reasoning (contract >= 2.22; emitted only when requested)
{ "type": "object", "additionalProperties": false,
  "required": ["type", "delta"],
  "properties": {
    "type":  { "const": "reasoning" },
    "delta": { "type": "string" },
    "retracts_answer": { "type": "boolean" }  // the tokens since the last tool_call were this reasoning
  } }

// context_usage (contract >= 2.28; not terminal)
{ "type": "object",
  "required": ["type", "window", "used"],
  "properties": {
    "type":          { "const": "context_usage" },
    "window":        { "type": "integer" },  // the model's admitted context, in tokens
    "used":          { "type": "integer" },  // what the next call holds, by kind
    "turns_in_view": { "type": "integer" },  // earlier turns the model still sees
    "turns_hidden":  { "type": "integer" },  // earlier turns it no longer sees
    "turns_summarized": { "type": "integer" },  // earlier turns a stored summary stands in for
    "thinking":      { "type": "integer" },  // reasoning sent back to the model
    "other":         { "type": "integer" },  // counted by the server, not itemized (chat formatting, ...)
    "estimated_used": { "type": "integer" }, // the parts' sum before fitting them to `measured`
    "measured":      { "type": ["object", "null"],  // the exact count of the latest request; null: estimates
                       "properties": {
                         "source":            { "enum": ["lemonade", "provider"] },  // provider: an online model's own usage (gaiacpp)
                         "model":             { "type": "string" },
                         "prompt_tokens":     { "type": "integer" },  // the whole templated prompt
                         "completion_tokens": { "type": "integer" },  // the reply, thinking included
                         "window":            { "type": "integer" },  // one request's window on the server
                         "cached_tokens":     { "type": "integer" },
                         "slot":              { "type": "integer" } } },
    "model":         { "type": "string" }    // present on the `final.context` copy
  } }  // carries the whole breakdown; a meter reads these keys and ignores the rest

// draft (not terminal)
{ "type": "object", "additionalProperties": false,
  "required": ["type", "tool", "text"],
  "properties": {
    "type":   { "const": "draft" },
    "tool":   { "type": "string" },  // the tool being called
    "text":   { "type": "string" },  // the whole text written so far
    "target": { "type": "string" }   // the file it is for, once the call names one
  } },

// speed (contract >= 2.33; not terminal)
{ "type": "object", "additionalProperties": false,
  "required": ["type", "tokens", "ms"],
  "properties": {
    "type":   { "const": "speed" },
    "tokens": { "type": "integer", "minimum": 0 },  // written after the first token
    "ms":     { "type": "integer", "minimum": 0 }   // since the first token
  } }

// final
{ "type": "object", "additionalProperties": false,
  "required": ["type", "answer"],
  "properties": {
    "type":             { "const": "final" },
    "answer":           { "type": "string" },
    "usage":            { "type": "object" },
    "failed":           { "const": true },
    "performance":      { "type": "object" },
    "context":          { "type": "object" },
    "context_error":    { "type": "string" },
    "model_messages": {
      "type": "array",
      "items": { "type": "object" }
    },
    "session_created":  { "const": true }  // contract >= 2.31; the agent was rebuilt this turn
  } }

// error
{ "type": "object", "additionalProperties": false,
  "required": ["type", "detail", "status"],
  "properties": {
    "type":             { "const": "error" },
    "detail":           { "type": "string" },   // actionable message, surfaced verbatim
    "status":           { "type": "integer" },  // HTTP-style status code for the failure class
    "session_created":  { "const": true }       // contract >= 2.31; see `final`
  } }
```

### 4.2 `render` replaces the in-process fence-injection hack

Before the #2109 cutover, `MessageBubble.tsx` rendered structured cards by
*fence-parsing* the assistant text (`STRUCTURED_PAYLOAD_LANGS`), fed by the
`_capture_render_payload` / `_drain_render_payloads` hack in `sse_handler.py`
(HACK, issue #1000). Both are now deleted: the sidecar declares the card type
explicitly via `tool_result.render`, so the host needs no per-tool knowledge
(pre-cutover session history containing fenced payloads degrades to a plain
JSON code block). Each `render` type still needs a frontend component; per
§0.15 a **custom `render` type is first-party / AMD-verified only in v1**, and an
unknown `render` degrades to the generic result card (see §7).

### 4.3 Generic render primitives (#2108)

Beyond agent-specific keys like `email_pre_scan`, the Agent UI registers eight
**generic primitives** any agent can emit on `tool_result.render` without
shipping its own frontend component. `data` must match the schema for the key:

| `render` | `data` schema |
|---|---|
| `table` | `{ title?: string, columns: string[], rows: Array<Array<string\|number\|boolean\|null>> }` |
| `key_value` | `{ title?: string, items: Array<{key: string, value: string\|number\|boolean\|null}> }` |
| `list` | `{ title?: string, ordered?: boolean, items: Array<string\|number> }` |
| `image` | `{ src: string, alt?: string, caption?: string, path?: string }` |
| `audio` | `{ src: string, caption?: string, path?: string, duration_seconds?: number }` — added (additive, MINOR) for generated music and sound effects (#540) |
| `diff` | `{ title?: string, unified: string }` — a unified-diff text; lines are styled by their `+` / `-` / `@@` prefix |
| `guide` | `{ kind: "guide", guideType: "recipe"\|"workout"\|"howto"\|"checklist"\|"itinerary", title: string, description: string, notes: string, servings: integer\|null, items: string[], steps: string[] }` — `items` are the ingredients, equipment, materials, checklist entries or packing list; `steps` are the recipe steps, exercises, how-to steps or one line per day ("Day 1 - Lisbon: …"), and `[]` for a checklist; `servings` is set only for a recipe. The bundled `guides` skill's `guides/show_recipe`, `guides/show_workout`, `guides/show_how_to`, `guides/show_checklist` and `guides/show_itinerary` emit it |
| `calculator` | `{ kind: "calculator", calculator: "tip", title: string, currency: string, inputs: { bill: number, tipPercent: number, people: integer } }` or `{ kind: "calculator", calculator: "loan", title: string, currency: string, inputs: { amount: number, annualRatePercent: number, years: number, downPayment: number } }` — starting numbers only; the card computes the tip, total and per-person share, or the monthly payment, total paid and interest, and recomputes as the person edits them. `title` may be `""`; `currency` is an ISO 4217 code such as `"EUR"`. The bundled `calculators` skill's `calculators/show_tip_calculator` and `calculators/show_loan_calculator` emit it |

Two more keys are not primitives an agent picks, but the host's own:

| `render` | `data` schema |
|---|---|
| `connect_account` | `{ kind: "connect_account", providers: string[], agent_id?: string, reconnect?: string[], scopes?: Record<string, string[]>, account?: Record<string, string>, success: boolean, status: "ok"\|"error", display_message: string }` — a tool found no usable account. `providers` are connector ids to offer a Connect button for, and only `google`, `microsoft` and `microsoft_work` are allowed: a card naming any other connector is dropped, not drawn; `agent_id` is the namespaced agent that gets access when sign-in completes; a host starts sign-in with no scopes and that agent in `grant_agents`, so consent covers only what the agent declares, and sends the user to More tools → Connectors in the sidebar when the agent does not declare the connector. `reconnect` lists the providers that were connected already (an expired or under-scoped connection), so a host does not read their being connected as the fix. `scopes` maps a provider to the access the failed call needs. `account` maps a provider to the account the failed call used, by its stable id or its address, so a host offers that account to sign in to again instead of guessing among several; a card that leaves it out gets a plain Connect button, or a Reconnect for the only account when that one needs signing in. Only GAIA's mail tools and a skill's tools get it, when their result carries a `connect_card` object (they add one when the caller's `surface` is `agent_ui`), so the button never depends on what the model writes. The same object in any other tool's result, an MCP server's included, draws no card. What counts is the registered name of the tool that ran, so a call that spells it another way (`List_Inbox`) still gets the button. `success`, `status` and `display_message` repeat the tool's outcome for a host that derives the tool row from `data` |
| `app_help` | `{ kind: "app_help", items: Array<{ setting: string } \| { open: string }>, success: boolean, status: "ok"\|"error", display_message: string }` — controls and ways into the app for a question about GAIA itself. `items` has 1 to 4 entries. `setting` names a control and `open` names a place; both lists live in `gaia/agents/tools/app_help.py`, mirrored in the Agent UI's `utils/appHelp.ts`. The payload carries names only, never a value, a label or a link: a host draws a control only for a name in its own table and reads the control's value itself, so no setting can be changed, or mislabelled, by what a model writes. A name the host does not know is not drawn, and a card with nothing to draw is an invalid payload. Settings that widen what GAIA may do (permissions, Local only, keys, the model server) are places only. The agent's own stream handler lifts it from the `app_help` tool's result alone, when the caller's `surface` is `agent_ui`. A host does not rely on that: a relayed sidecar's `render` and a reloaded chat's saved step are drawn as they arrive, so the host's own table of names is what limits a control to the allowed settings |

Rules every receiver implements and every producer can rely on:

- **Fallback, never nothing.** An unknown `render` key renders an explicit
  `Unsupported card type: "<render>"` card; a payload that fails its schema
  renders `Invalid <render> payload`. Both include a collapsible dump of the
  raw `data` so the turn stays debuggable. A card is never silently dropped
  and a bad card never blanks the message.
- **`image.src` accepts only inline base64 raster data** matching
  `^data:image/(png|jpe?g|gif|webp);base64,`, **or a generated-media
  reference** `/api/media/image/<name>` — SVG is deliberately excluded (it can
  carry script), and remote URLs (`http(s)://`) are rejected. Anything else is
  an invalid payload.
- **`audio.src` accepts only a generated-media reference**
  `/api/media/audio/<name>`. A generated-media reference names one
  URL-encoded file name (no separators, no `..`) that the Agent UI backend
  serves from GAIA's own generation folder (`GET /api/media/{kind}/{name}`);
  `path` is that file on disk. A terminal can show neither, so the TUI draws
  the caption, `path` and (for audio) the length instead.
- **No sidecar emits `image`-by-reference or `audio` today.** The Agent UI
  host builds them from a successful `generate_image` / `generate_music` /
  `generate_sound_effect` result's `image_path` / `audio_path` (carried in
  `tool_result.data`), whether the agent ran in-process or behind `/query`,
  so no sidecar `apiVersion` changes. An older sidecar that omits
  `audio_path` simply gets no audio card.
- **500-item render cap.** `table` rows, `list` items, and `key_value` items
  render at most 500 entries; the card shows a visible `+N more (truncated)`
  row when capped. Producers should pre-trim to what the user actually needs.
- **Values are rendered as plain text** — markdown/HTML inside cell, item, or
  key/value strings is NOT interpreted.

**Author guidance:** default to these primitives — they need zero frontend
work and render consistently. A custom `render` key requires a first-party /
AMD-verified frontend component in v1 (§0.15); until yours ships, emitting it
degrades to the unsupported-card fallback.

### 4.4 `status.phase` (additive)

A `status` may carry `phase`, naming what the model is doing while nothing else
is on the wire. It is sent when the phase actually starts, never on a timer, and
`message` says the same thing in words for a receiver that ignores the field.

| `phase` | Sent when | Count |
|---|---|---|
| `reading` | a model call is sent (again after a load finishes); while `extract_document_items` runs, before each page's call ("Reading page 4 of 12…") | — |
| `loading_model` / `downloading_model` | the agent starts loading (or first downloading) the model | — |
| `reasoning` | the model's first reasoning output, then about once a second | `words` reasoned so far |
| `tool_call` | a long tool call's arguments are still streaming | `chars` so far |
| `reconnecting` | GAIA's own Lemonade Server stopped mid-request or during a `/model` switch: sent once while the agent waits for the daemon to bring it back, then it retries. A server the user runs, or a remote `LEMONADE_BASE_URL`, is never waited on | — |
| `model_restart` | GAIA's own Lemonade Server stopped under a model call, the answer's or one a tool makes itself: sent while the step waits to retry and again while the daemon starts it (`message` "The model server stopped. GAIA is restarting it…"), or before the daemon starts a server that was never running ("Starting the model server…") | — |
| `model_retry` | a model call failed for another reason (the model service was busy, timed out, stopped sending, or the connection dropped) and is retried: once per retry, `message` naming the trouble, the wait and the attempt ("The model service is busy — retrying in 8s (2/4)") | — |
| `answer_restart` | a reply was cut off part-way (the model server stopped or the connection dropped) and the step starts over; carries `retracts_answer: true` | — |
| `answer_check` | the end-of-turn check is rewriting the answer already streamed; sent before the new text or the check's next tool call, and carries `retracts_answer: true`. A check that keeps the answer sends none | — |
| `model_queue` | the turn is queued for the model behind another request, then every ~2 s while it waits, then once when it gets the model | `queue` (below) |
| `command_output` | a tool call's command (a shell command; on `gaiacpp`, any tool that runs one) has printed something new while it runs, at most four times a second (twice on the Python agent). `lines` holds its last 5 lines that hold something, with stdout and stderr interleaved as they arrived, escape sequences dropped, each cut to 200 characters, and secrets masked as the call's finished result masks them; `message` is the last of them. Each one replaces the last. Like `helpers` it belongs on the running tool's own row, not on the live line, and the call's `tool_result` ends it. A command that prints nothing sends none. The Python agent on Windows sends none either: its readers hand over output only when the command ends. The Agent UI never replays it to a client that re-attaches: the next one follows within a second | `lines` |
| `helpers` | a `delegate_task` call is running and one of its helpers has just ended: once per helper, `message` counting those ended and those that failed ("2 of 4 helpers done", "3 of 4 helpers done, 1 failed"). It belongs on the running tool's own row, not on a separate status line, and is not ended by the rule below: it lasts until that tool's `tool_result` | — |
| `auto_check` | the Agent UI's own backend, in Auto mode, is asking the model whether a paused call needs the user (never sent by a sidecar) | — |
| `auto_checked` | that check has ended, whatever it decided: sent once per `auto_check`, before the approval prompt or the call runs. `message` narrates the call, and a receiver goes back to showing it | — |

`model_queue` is the one phase sent on a timer: the steady updates are what let a
receiver tell a queued turn from a dead one. Its `queue` object has `event`
(`queued`, then `granted`), `scope` (`daemon` for another process, `process` for
another request in the same agent), `position` and `queue_length` (1-based),
`holder` and `holder_model` (who holds the model, for what), `held_for_s` and
`waited_s`. Fields the wait cannot know are omitted. Show it as the live line
("Waiting for the model — `<holder>` is using it, #2 of 3 in line (14s)"); a
wait has no deadline of its own unless the user set `GAIA_MODEL_LEASE_WAIT_S`.

A phase lasts until the next phase, `token`, `tool_call` or `tool_result`. A
receiver that shows narration separately should treat a phased `status` as
state, not narration.

---

## 5. `needs_confirmation` and the confirmation model

`needs_confirmation` carries `run_id` so the host can correlate the pause with
the run it is cancelling/continuing. The **decision between the two §0.4 models
is pending sign-off** (epic decision D1); the contract is written to accommodate
either:

- **Stateless stop-and-hand-off (recommended v1):** the event *ends the stream*;
  `confirm_url` is **omitted**. The host performs the deterministic call itself
  (e.g. the agent's own write route with the single-use token) and issues a fresh
  `/query` carrying the approved-step state to continue.
- **Resume model:** the event includes `confirm_url =
  /v1/<agent>/query/{run_id}/confirm`; the run stays paused server-side and
  resumes emitting on the same stream after the host POSTs the token.

Until D1 is signed off, a destructive step may instead end with a `final`
"skipped — use the fixed-function endpoint" answer (per #2016).

### 5.1 `needs_input` and the resume seam (#2469)

A **question** is not an approval, and conflating them was blocking the thing
users actually need: an agent that can set up its own mailbox access instead of
printing `gaia connectors connect google --scopes <scopes>` at someone sitting in
a terminal chat.

`needs_input` is the eighth canonical type. It differs from `needs_confirmation`
on the one axis that matters on the wire:

| | `needs_confirmation` | `needs_input` |
|---|---|---|
| shape | binary approve/deny | a question + 0-4 labelled options + optional free text |
| terminal | **yes** (stateless model: the run ends, deny-by-default) | **no** — the run stays parked on the open stream |
| resumed by | nothing; the host re-issues a fresh `/query` | `POST /v1/<agent>/query/{run_id}/respond` |

Keeping them separate is deliberate: `needs_confirmation`'s terminal,
deny-by-default behaviour is a **security control**, and it must not become
conditional on whether some optional field happens to be present.

**`POST /v1/<agent>/query/{run_id}/respond`**

```json
{ "request_id": "…", "value": "google" }
```

`value` is an option's `value` (its `label` is also accepted, so a client that
echoes the label still resolves to the same branch) or free text when
`allow_free_text` is set. Responses:

| Status | Meaning |
|---|---|
| `200` | `{run_id, request_id, accepted: true, status: "ok"}` — the run continues on its ORIGINAL stream |
| `404` | no run with that `run_id` is in flight (it finished or was cancelled) |
| `409` | the run is live but is not waiting on that `request_id` — a **stale** answer, rejected rather than applied to whatever is pending now |

**A caller that cannot answer must never be asked.** `needs_input` is only
emitted when the request set `can_answer_questions: true`. Every non-interactive
front-door (one-shot CLI, batch, eval) leaves it false and gets an immediate,
actionable refusal instead of a run parked on a question no one can see.

**An unanswered question must fail loudly, not hang.** The agent side blocks with
a bounded timeout (`timeout_seconds`); when it expires the step raises and the
run terminates with an `error`. A paused run that never resumes and never ends is
not an acceptable state.

**Approvals should eventually ride this primitive** — an approval is a question
whose options are Approve and Deny — so receivers should implement one question
UI, not two. That migration is a separate change: it alters the security
behaviour above and must be made deliberately.

### 5.2 Adding to a run already in flight (schema 2.15)

**`POST /v1/<agent>/query/{run_id}/followup`**

```json
{ "text": "actually, only the unread ones" }
```

The third thing a host can send against a live `run_id`, and the only one that
neither stops it nor waits on it. `cancel` ends the run; `respond` answers a
question the run is parked on; this one adds to a run that is busy working, and
the run never notices a pause: the agent folds the text into the turn's context
at its next agent-loop step boundary (the same boundary the cooperative cancel
is checked at) and answers it alongside the work already in progress. A turn
that has already formed its answer takes one more step to address it, so a turn
answering in a single step is not a hole in this — the one exception is a turn
already at its step limit, which leaves the message queued rather than
consuming it into a context no model call will read.

Framing is part of the contract, not a detail of one agent: the text enters as a
**user** message labelled as arriving mid-task. Unlabelled, a user message
appearing in the middle of a tool sequence is indistinguishable from a new
request, and the model abandons the work it was doing.

| Status | Meaning |
|---|---|
| `200` | `{run_id, delivered: true}` — the run has it and keeps going on its ORIGINAL stream |
| `404` | no run with that `run_id` is in flight (it finished or was cancelled) |
| `409` | the run is live but its agent does not accept mid-turn input |

Both refusals are loud for the same reason `respond`'s are: the host has already
taken the message from the user, so a silent accept leaves them watching a
conversation their words never entered.

**The host still owns the transcript.** `/query` is stateless (§2.4) — the
agent's copy of the conversation is overwritten by the `context` pushed on the
next turn. A delivered follow-up therefore has to be recorded host-side, between
that turn's question and its answer, or it vanishes from the conversation the
moment the next turn starts.

**Send only to a peer at contract ≥ 2.15**; an older sidecar 404s the path
itself, which a client must not misread as "the run ended" (see §7).

### 5.3 Listing and revoking "always" answers (schema 2.26, flagship)

**`GET /v1/gaia/sessions/{session_id}/grants`** →
`{session_id, grants: [{key, label}]}` and
**`DELETE /v1/gaia/sessions/{session_id}/grants[?key=<key>]`** → the same shape
after revoking one grant, or all without `key`.

An `always` answer to `needs_confirmation` is held by the session, so a host
that offers it must be able to show the user what it granted and take it back.
`label` is the prompt's `always_scope`; `key` is the handle to revoke it by.
The list includes answers given in a turn still running, and a revoke applies
from the very next gated call, including one in that turn. An unknown session,
or a `key` the session does not hold, is a `404`. **Offer `always` only to a
peer at contract ≥ 2.26**: an older one grants it with no way to list or revoke
it.

### 5.4 Listing a session's tools (schema 2.27, flagship)

**`GET /v1/gaia/sessions/{session_id}/tools`** →
`{session_id, tools: [{name, description, category}]}`.

The tools the session's own agent can call now, in registry order, skills
loaded in earlier turns included. `description` is the text the model is
given. `category` is a `KNOWN_TOOLS` mixin name (`rag`, `file_io`, `shell`,
...), `mcp`, `skill`, or `agent` for a tool the agent class defines itself. An
unknown session is a `404`: the route never builds an agent just to answer,
since that agent would not be the one the session talks to. **Ask only a peer
at contract ≥ 2.27**; an older one 404s the path itself.

### 5.5 Ending a session (schema 2.30, flagship)

**`DELETE /v1/gaia/sessions/{session_id}`** → `{session_id, deleted: true}`.

Ends the session and closes its agent, which stops the MCP servers it started.
A host calls it when the user deletes the conversation; otherwise the session
and its servers live until it idles out. An unknown session is a `404`; one
running a turn is a `409` (cancel the run, then delete again). **Call it only on
a peer at contract ≥ 2.30, or one whose `/version` lists
`capabilities.end_session: true`** (`gaiacpp`, which reports 2.27); any other has
no such route.

### 5.6 The shared memory store (`gaiacpp` only, found by capability)

`gaiacpp` and the Python flagship share one memory file (`memory.db`), so what
one remembers the other knows. The Agent UI backend reads that file itself;
these routes serve it to a host that talks to `gaiacpp` directly.

- **`GET /v1/gaia/memory[?q=<keywords>&category=<one>&limit=<1..1000>]`** →
  `{available: true, stats, contexts, shown, total, items, store}`. `limit`
  defaults to 300; without `q` the newest come first; sensitive entries are
  included. `total` counts the whole store, `shown` the rows returned. Each
  item is `{id, category, content, entity, context, confidence: null,
  sensitive, created_at, updated_at, last_used: null}`. Before anything was
  remembered: `{available: false, reason, store}`.
- **`POST /v1/gaia/memory`** `{content, category?, sensitive?, entity?,
  due_at?}` → `{status: "created", id}`. `category` is one of `fact`,
  `preference`, `error`, `skill`, `note`, `reminder` (default `fact`).
- **`PUT /v1/gaia/memory/{id}`** `{content}` → `{status: "updated", id}`. Only
  the text can change.
- **`DELETE /v1/gaia/memory/{id}`** → `{status: "deleted", id}`.

Empty or credential-shaped text, or an unknown category, is a `422`; an unknown
id is a `404`; both carry the reason in `detail`.

`store` is `{agent: "gaiacpp", path, capabilities: ["search", "create", "edit",
"delete"]}`. **Detect these routes by `store.capabilities`, never by contract
version.** The flagship contract is already at 2.31 and `gaiacpp` reports 2.27,
so no version number could mark the routes that `gaiacpp` could honestly claim.
A `GET /memory` reply with no `store.capabilities` comes from a peer that can
only list (an older `gaiacpp`, or the Python flagship's plain memory list): it
ignores `q`, `category` and `limit`, and a host must not send it a write.

### 5.7 Events from the host (`gaiacpp` only, experimental)

The Python flagship has no such route. On `gaiacpp` a host
hands a session's agent an event, something that happened outside the
conversation, which the model reads as a notice from `source` and not as user
input.

**`POST /v1/gaia/events`** `{session_id, source, payload}` →
`{session_id, queued: true, delivery}`. `delivery` is `"running"` while a turn
of that session is in progress (it takes the event at its next step; if it ends
first, the event waits) and `"next_turn"` when the session is idle (its next
`/query` carries the event in its first model request). The route never starts
a turn and adds nothing to any SSE stream.

| Status | When |
|---|---|
| `400` | The body is not a JSON object; a field is missing or not a string; `session_id` is not a session id; `source` is not 1-64 of `A-Z a-z 0-9 . _ : / -` |
| `401` | Missing or wrong bearer token |
| `404` | No such session, or its first turn has not built its agent yet. A request sent without a `session_id` has no session to post to |
| `409` | 64 events already wait for that session |

A `payload` over 4 KiB is cut and ends `[truncated: N more bytes]`. Events are
held in memory only. The route may change or go without a contract bump.

---

## 6. Translation map — in-process handler → canonical contract

This is the total mapping the v2 translation layer implements. **Source of
truth:** [`src/gaia/ui/sse_handler.py`](../../src/gaia/ui/sse_handler.py) on
`main`. Every top-level `type` the handler emits appears below with an explicit
**map / fold / drop** decision — nothing falls through.

> **Vocabulary-count correction.** A naive
> `grep '"type":"..."'` over `sse_handler.py` returns 18 strings, but two of
> them — `file_list` and `search_results` — are **nested** `result_data.type`
> values *inside* a `tool_result` event, not top-level event types. The handler
> emits **17 distinct top-level event types** (listed below), plus the `None`
> queue sentinel (stream close, not a wire event).

### 6.1 The four clean maps (named in the issue)

| Source event | → Canonical | Transform |
|---|---|---|
| `tool_start` | `tool_call` | Rename; carry `tool`. `args` filled from the paired `tool_args` (§6.3). `detail` dropped (host derives its own label). An MCP tool's `mcp_server`, `mcp_server_label` and `mcp_tool` ride along (additive): only the agent knows which connector a prefixed tool name belongs to. |
| `chunk` | `token` | `content` → `delta`. |
| `answer` | `final` | `content` → `answer`; `elapsed`/`steps`/`tools_used`/`tokens`/`ttft`/`tok_per_s`/`input_tokens`/`cached_tokens` → `usage`. An `answer` marked `streamed` (text pulled out of a streaming JSON reply, mid-turn) maps to a `token` instead: the agent's printed answer is the one `final`. |
| `permission_request` | `needs_confirmation` | `tool` → `action`; render `args` as `summary` (for a shell command whose `risk` is `write` or `execute`, plus one plain line on what it can do; for a call GAIA's checks don't cover — `args._risk_note` set — the exact command unshortened, `in <folder>`, then that note, and no `always_scope`); the wire `args` are the source's `call_args` (what the model sent) when present, else its `args` without the prompt-only `_risk_note` / `_scratch_dir`; a folder or note the agent added goes to `prompt_context`; carry `run_id`; `confirm_url` per §5. |

### 6.2 Every remaining top-level source event

| Source event | Emitters (`sse_handler.py`) | Decision | → Canonical | Rationale |
|---|---|---|---|---|
| `status` | `print_processing_start`, `print_goal`, `print_warning`, `print_info`, `start_progress`, `print_repeated_tool_warning`, `print_completion`, confirm-timeout | **map** | `status` | Already the canonical shape; keep `message`, carry `status: "warning"` as `level: "warning"` and any warning `key`/`params` alongside it so a client can localize the warning, drop the other `status` values and the `steps`/`elapsed` sub-fields (progress-only). |
| `step` | `print_step_header` | **fold** | `status` | Step counter is progress narration; render as a `status` line (e.g. `"Step 3/20"`). No dedicated canonical type. |
| `thinking` | `print_thought`, `print_streaming_text` (`<think>…</think>`) | **fold** / **map** | `status`, or `reasoning` | Reasoning narration, not final assistant text — never `token` (which is answer text the UI commits to the message). Folds to `status` unless the request set `reasoning: true` (contract ≥ 2.22), which maps it to `reasoning` unchanged, `retracts_answer` included. See §9 Q1, now resolved. |
| `commentary` | `_emit` (before a `tool_start`) | **drop** | — | Re-derived from the `token` text by the receiving host's own handler, so the sidecar's copy would double it. |
| `plan` | `print_plan` | **fold** | `status` | Plan preview is progress narration; join `steps` into one `status` message. |
| `tool_args` | `pretty_print_json` (`title == "Arguments"`) | **fold** | `tool_call` | Merged into the preceding `tool_call` as `args` (§6.3), not a standalone event. |
| `tool_result` | `pretty_print_json` (result branch) | **map** | `tool_result` | Direct. `result_data` (incl. nested `file_list` / `search_results`) → canonical `data`; `render` set from the sidecar's declared card type (replaces the #1000 fence hack). |
| `tool_end` | `print_tool_complete` | **fold** | `tool_result` | Redundant terminator. The `tool_result` is the completion signal; if `tool_end` fires with no preceding result (skipped), synthesize a minimal `tool_result{tool, data:{}}` so completion is never lost. |
| `agent_error` | `print_error` | **map** | `error` | `content` → `detail`; `status` set to the failure class (500 for an agent-loop error). Non-terminal loop warnings that today ride `agent_error` should use `status`. |
| `policy_alert` | `print_policy_alert` | **map** | `error` | A governance **block** is an actionable, must-surface refusal. `reason` → `detail`; `decision`/`rule_ids`/`policy_version`/`receipt_id` → a structured tail on `detail` or dropped. See open question Q2 (per-tool vs terminal). |
| `user_input_request` | `request_user_input_blocking` | **map** | `needs_input` | `request_id`/`message`/`options`/`choices`/`allow_free_text`/`sensitive`/`timeout_seconds` map straight across; `choices` strings become `{value, label}` options so a bare choice list is still pickable. `respond_url` is derived from `run_id`. (Was folded into `needs_confirmation` before #2469 — see §9 Q3, now resolved.) |
| `tool_confirm_denied` | `confirm_tool_execution` (background mode) | **fold** | `status` | Unattended auto-deny is informational — the run continues and the agent retries. Surface the actionable `message` as a `status` line, not an `error` (the run did not fail). |
| `skill_use` | `print_skill_use` | **fold** | `status` | "Using skill: _name_" when GAIA loaded the skill for one of its `loads_with` tools, or it was already loaded. Dropped when the model called `load_skill` itself, which already went out as a `tool_call`. |
| `context_usage` | `_restore_model_history` (`_chat_helpers.py`), `report_context` (`sse_handler.py`) | **map** | `context_usage` | Already the canonical shape, streamed at turn start and after every model call; passed through unchanged. A caller that sends `turns` gets the same event from the sidecar before its answer (contract ≥ 2.28). The Agent UI replays only the newest one to a client that re-attaches. |
| `draft` | `report_draft` (`sse_handler.py`) | **map** | `draft` | Already the canonical shape: `tool`, `text`, and `target` when the call names a file. The Agent UI shows it as a live preview; the TUI ignores it, since the `tool_call` that follows reports the call. |
| `speed` | `report_speed` (`sse_handler.py`) | **map** | `speed` | Already the canonical shape; passed through with whole `tokens` and `ms`, and a malformed one raises. The Agent UI never replays it to a client that re-attaches: the next reading follows within a second (contract ≥ 2.33). |
| `agent_created` | none (no in-process emitter remains) | **drop** | — | Registry-refresh signal with no chat-stream meaning. Must move to a **host control channel**, not the `/query` event stream. Dropping it here is a contract decision, not a silent loss — call it out in #2016. |
| `None` (queue sentinel) | `signal_done` | **n/a** | *stream close* | Not a wire event. The canonical stream ends after the terminal `final`/`error`; the sentinel maps to closing the `text/event-stream` response. |

### 6.3 `tool_start` + `tool_args` → one `tool_call`

The in-process handler emits `tool_start` (name only) and then, separately,
`tool_args` (arguments) once they're known. The canonical `tool_call` carries
`{tool, args}` **together**. The translation layer buffers the `tool_start`,
attaches `args` from the following `tool_args`, and emits a single `tool_call`.
Every call the agent loop makes sends `tool_args` before the tool runs, with
`args: {}` for a tool that takes no arguments, so the `tool_call` is on the
wire while the tool is still running. A host must treat that `tool_call` as a
running tool: the messaging bridge stops counting idle time from it until the
`tool_result`. If a producer sends `tool_start` with no `tool_args` at all,
the next event (or stream close) flushes it as `tool_call{tool, args:{}}`.

---

## 7. Contract evolution (§0.15)

The seven types are the frozen v1 vocabulary. Evolution rules:

- **Unknown top-level event `type` → visible "unsupported event", never silently
  dropped.** A newer agent emitting a new top-level `type` to an older host must
  surface a visible *"unsupported event"* placeholder (the frontend render map's
  default branch; the CLI prints a one-line notice). This is the CLAUDE.md
  no-silent-fallback rule applied to the wire, and it is symmetric with the
  unknown-`render` fallback (§4.2).
- **Unknown `render` type → generic result card.** An unrecognized
  `tool_result.render` degrades to the generic result card, never a blank.
- **A client MUST NOT send an optional request field the peer has not agreed
  to.** Sidecar request models are strict (`extra="forbid"`), so an unknown
  field is a hard `422` on *every* request — the correct fail-loudly behaviour on
  the receiving side, and the reason the sending side has to ask first. The two
  halves of a feature reach users on different clocks: a host/TUI change ships
  when the host builds, a sidecar change only when a new agent is **published**
  and the user installs it, so a current host routinely talks to an older
  sidecar. Read `GET /v1/<agent>/version` (`{apiVersion, agentVersion}`),
  compare against the version that introduced the field, and omit it below that
  floor — `omitempty` alone is not enough, because the interesting value is
  often `true`. Not claiming an absent capability is **negotiation**, not a
  silent fallback; when the missing capability changes what the user can do, say
  so where they can act on it.
- **A new ROUTE is negotiated like a new field.** A path the peer does not have
  answers `404` — which is also what a live route says about a run that already
  ended, so a client that has not probed cannot tell "this sidecar is old" from
  "your run finished". Probe the version first and say which one it is; both
  have a different thing for the user to do about them.
- **Additive is MINOR; removal needs a sunset window.** Adding an event type,
  a `render` type, or a request field is a backward-compatible **MINOR**.
  Removing one requires a stated **deprecation/sunset window**, not a silent
  break. The install-time contract-**MAJOR** gate (§0.15) rejects out-of-range
  agents loudly; it cannot express additive-vs-deprecation on its own, so both
  are governed by this rule.
- **Version the callback API too.** The mirror case (an old installed sidecar
  calling a changed `/host/v1/*`) is covered by §0.15, out of scope for this
  document but noted so the SSE contract isn't versioned in isolation.

---

## 8. Docs that move with a contract change

The first implementation of this contract was the standalone email agent's
`/query` route ([#2016](https://github.com/amd/gaia/issues/2016)); that agent
has since been removed, and the flagship `gaia` sidecar is the one that serves
it. Per the #1841 "update every doc that describes it" rule, a contract MINOR
moves these **together**: this spec, the flagship's OpenAPI document
(`hub/agents/gaia/python/openapi.gaia.json`, regenerated by
`gaiapy/export_openapi.py`), its contract version, and the npm
`SPEC.md` / `README.md` / `SKILL.md` / `CHANGELOG.md` under
`hub/agents/gaia/npm/`.

The translation layer (§6) is the reusable piece: it is built once against
this contract, and every surface (#2014 relay, CLI, `gaia api`) consumes the
same canonical stream and never re-derives the mapping.

---

## 9. Open questions

- **Q1 — dedicated reasoning stream? RESOLVED (contract 2.22).** A client that
  sends `reasoning: true` gets the model's reasoning as `reasoning` events, an
  additive MINOR. Without the field, `thinking` still folds into `status`.
- **Q2 — `policy_alert` terminal vs per-tool.** Mapped to `error`, but a
  governance block is per-*tool* (the run may continue), whereas the canonical
  `error` is documented as terminal. Either the translation layer distinguishes
  via `status` code, or governance blocks warrant a dedicated additive type.
  Needs a call before #2016 wires governance into `/query`.
- **Q3 — free-text `user_input_request` vs approve/deny. RESOLVED (#2469).**
  Interactive input became load-bearing (agent-led mailbox onboarding), so the
  additive-MINOR path was taken: `needs_input` is now its own type with its own
  resume route (§5.1). `needs_confirmation` keeps its terminal, deny-by-default
  approval semantics unchanged.
- **Q4 — confirmation model (D1).** `confirm_url` presence in
  `needs_confirmation` depends on the stateless-vs-resume decision (§5), still
  pending epic sign-off.

---

## 10. The stdio transport (TUI ↔ flagship agent)

Besides its HTTP `/query` surface, the flagship agent has a stdio transport: the
TUI spawns it as a child process (`gaiapy/stdio.py`) and talks
newline-delimited JSON over its stdin/stdout. Events on stdout use the canonical vocabulary above. stdin and the
`status` extension are specific to this transport and are defined here.

The machine-readable twin of this section is
[`tests/fixtures/stdio/gaia_stdio_wire.json`](../../tests/fixtures/stdio/gaia_stdio_wire.json).
The Python agent (`hub/agents/gaia/python/tests/test_stdio_wire_contract.py`)
and the Go TUI (`tui/internal/client/wire_contract_test.go`,
`tui/internal/event/wire_contract_test.go`, `tui/test/mockagent/main_test.go`)
are both tested against it. To change the protocol, edit the fixture and both
sides in the same change.

### 10.1 stdin: queries

- A plain line is one query.
- `{"gaia_query": "<text>"}` is one query whose text may contain newlines.
  `"reply_style": "voice"` beside it asks for a spoken reply to that query, when
  the status ping lists it in `reply_styles`.
- Three sentinel queries never reach the chat:
  - `"\u0000gaia:clear_conversation\u0000"` clears the agent's conversation
    history and forgets the session's "always" grants (full access stays). The agent answers with `{"type": "final", "answer": "conversation_cleared"}`,
    and the TUI keeps the transcript on screen unless it gets exactly that answer.
  - `"\u0000gaia:memory_dump\u0000"` returns a snapshot of the agent's memory
    as JSON in the `answer` of a `final`.
  - `"\u0000gaia:warm_up\u0000"` does the first turn's one-time work before
    the chat opens: memory upkeep, tool embeddings, and one priming request
    carrying the real system prompt with a one-token budget, which loads the
    model and leaves the prompt prefix in llama.cpp's cache. Each step is a
    `status` event; the answer is `warmed_up`, or `warm_up_skipped` for a remote
    model (nothing loads locally). A failure is an `error` event. Nothing is
    added to the conversation history.

### 10.2 stdin: control messages

A line is a control message only if it parses as a JSON object carrying
`gaia_control`. The agent reads these on its own thread, so they land while a
turn is running. A control message never writes to stdout.

`gaiacpp --stdio` reads two more verbs, `post_event` and `process_events`
(experimental; they answer with a `status` carrying `event_inbox`). They are not
part of this contract: the TUI never sends them, the Python agent logs them as
unknown, and the shared fixture lists only the `event_inbox` field, so that
`gaiacpp`'s output stays checkable against it. See
`docs/cpp/gaia-agent.mdx`.

| `gaia_control` | Fields | Effect |
|---|---|---|
| `tool_decision` | `decision`, `confirm_id?` | Answers the pending `needs_confirmation`. `decision` is `allow`, `deny`, `always` or `timeout`; `timeout` denies but tells the agent nobody answered, so it does not report a refusal. Any other value is treated as `deny`. |
| `full_access` | `enabled` | Turns full access on or off for the session: gated tools run unasked and the shell guardrails come off. (`bypass`, the retired name, turns it off.) |
| `accept_edits` | `enabled` | Turns "accept edits" on or off: file edits inside the agent's starting folder run unasked; everything else still asks, and so do `.py` and pytest config files while a loaded skill grants `python` or `pytest`. |
| `workspace` | `enabled` | Turns workspace mode on or off: file edits inside the agent's starting folder run unasked as under `accept_edits`, and so do shell commands that start there, inside an OS sandbox (bubblewrap, Linux) with no network that can write only that folder, and nothing in it that runs code on its own (hidden files and folders, git's hooks and config, a project's `mcp_servers.json`). Everything else asks as in ask mode. `--workspace` starts the process in it. Offered only by an agent whose model ping lists it in `permission_modes`. |
| `cancel` | — | Stops the running turn but keeps the process, so skills, grants and history survive. |
| `clear_history` | — | Clears history and the session's "always" grants after the current turn. The agent accepts it, but the TUI sends the `clear_conversation` sentinel instead, because only the sentinel gets an acknowledgement. |

### 10.3 `status` extension fields

The agent sends a model-state `status` event at startup and after every
successful `/model` switch. It carries these fields in addition to `message`.
They are not part of the frozen `/query` contract, so the §4.1 `status` schema
does not list them. A plain progress `status` omits them.

| Field | Type | Meaning |
|---|---|---|
| `model_id` | string | The model actually resolved for chat. Its presence is how a receiver tells this ping from an ordinary progress line. |
| `model_display` | string | Short name for the header, or `model_id` when there is none. |
| `model_backend` | string | `lemonade`, `claude`, or the cloud provider serving the model. |
| `model_remote` | bool | `true` while inference runs off the machine. |
| `lemonade_reachable` | bool | Whether the local Lemonade server answered a health check. It is reported even for a remote chat model, because embeddings still run on Lemonade. A receiver must tell a missing field (an older agent) apart from `false`. |
| `lemonade_status` | string? | Why Lemonade can or can't be used: `ok`, `bad-address` (the address can't be used), `unauthorized` (the key was rejected, 401/403), `server-error` (a 5xx reply), `unresponsive` (it accepted the connection but didn't answer in time), `unreachable` (the connection itself failed: refused, no route, or a connect timeout) or `not-running`. gaiapy doesn't send `not-running`, because its health check can't tell a stopped server from an unreachable one. A missing field means the reason is unknown (an older agent, or a failure the agent can't name, such as an unexpected reply), not that Lemonade is healthy. |
| `lemonade_version` | string? | The Lemonade version, when the health check reported one. |
| `lemonade_base_url` | string | The Lemonade URL that was probed. |
| `agent_version` | string | The running agent's own release version (`gaiapy.__version__`). The TUI header shows this and no other source, so an agent that omits it gets a header with no version. |
| `gaia_version` | string | The GAIA core version the running agent has loaded. |
| `permission_modes` | string[] | The permission modes the agent can be put in (`ask`, `accept_edits`, `workspace`, `full_access`). A receiver offers `workspace` only when it is listed; a missing field offers none of the newer modes. |
| `reply_styles` | string[]? | The `reply_style` values a `gaia_query` may carry. Voice mode needs `voice`; absent means none. |
| `commands_ask` | string? | Why workspace mode's shell commands still ask on this PC: `unsupported_os`, `not_installed` (no bubblewrap) or `blocked` (the sandbox can't start). Absent when they run in the sandbox. |

A turn whose history no longer fits the model's context sends one more `status`
before it starts: `history_cut` is `{"turns": N, "tokens": T}`, the completed
turns (and their estimated tokens) no longer replayed to the model, and
`message` is the line the TUI keeps in the transcript. It is sent only when more
turns are hidden than in the last reported view (the newest turn moved the cut,
or a smaller model or longer prompt shrank the budget), so a stable cut is
reported once. The model is told on every such turn, not once: the oldest user
message it is sent opens with a one-sentence note that earlier turns exist and
are no longer shown.

A turn that runs a plan sends `plan` on a `status` each time the plan is made or
its current step moves: `{"steps": [...], "current_step": N}`, where each step is
`{tool?, description?, args?}` (string arguments clipped to 300 characters) and
`current_step` is 0-based. `message` is then the plan headline, or empty when it
repeats the last one. The TUI draws it as a checklist and replaces it when the
steps change.

Once a turn is recorded, and before its terminal event, the agent sends
`context_usage`: the same event, in the same shape, the HTTP server streams by
contract 2.28 (§4), measured for the next message; and after every model call
of a turn. With `measured` (Lemonade or an online model's provider counted
the request) the TUI's meter reads `used` against `window`: what the request held. Without it, the TUI's meter reads
`system + tool_definitions + history_used` against
`system + tool_definitions + history_budget`, so 100% is where older turns start
to drop, not the end of the window. `at_risk` previews the turns the next ones
will push out of view; the TUI warns once each time it grows, and `history_cut`
still reports the cut once it has happened.

### 10.4 Session listing

Launched with `--history-file <dir>/<id>.sqlite3 --session-kind <kind>`, the
agent keeps a listing beside the transcript so a host can show and reopen the
session without reading SQLite. `<id>.json` holds `version`, `id`, `title` (the
first line of the first question), `kind`, `status`, `created_at`, `updated_at`,
`pid` and `turns`, and is replaced atomically on every change. `status` is
`running` while a turn runs, `waiting` while it is parked on a
`needs_confirmation`, then `done` or `failed` by the turn's terminal event; `pid`
is cleared to 0 on a clean exit. `<id>.jsonl` gains one line per finished turn:
`{"user", "answer"}` or `{"user", "error"}`. `clear_conversation` empties it.
The agent holds an exclusive lock on the first byte of `<id>.lock` for its whole
life; that lock, not `pid`, is how a host tells an open session from a closed
one, since it dies with the process and a reused pid cannot fake it. Reopening
a session takes the lock and rewrites `<id>.json` at once (a status left at
`running` or `waiting` becomes `failed`); if another process still holds the
lock after a short wait (a host's probe takes and drops it), the agent refuses
to start. `<id>` must be hex, as the TUI mints it.
Only real turns move the listing — sentinels and `/model` do not. Without
`--session-kind` nothing is written. The TUI passes `chat`; other launchers name
their own kind (`eval`, `scheduled`), which the TUI hides by default.

Over stdio the agent never sends `needs_confirmation.confirm_url` or
`error.source`. The TUI decodes them for other transports, and it sets `source`
itself on an error it synthesizes. It does send `tool_result.render` for the
card tools (`guide`, `calculator`), and the TUI draws both: every line of a
guide, and a calculator's results computed from its starting numbers.

A stdio agent serves the terminal app, as if every turn had sent
`surface: "tui"`: `app_help` answers from the terminal app's guide, and a mail
or calendar tool that needs an account says to connect it in the desktop app
under Settings → Connectors rather than naming a command. Another launcher names
its front-end in `GAIA_AGENT_SURFACE` (`tui`, `agent_ui`, `cli` or
`messaging`); the messaging bridge sets `messaging`, which gets both guides and
no card. Any other value stops the agent with an error naming the allowed ones.
