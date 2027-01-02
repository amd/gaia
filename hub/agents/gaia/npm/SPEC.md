# `@amd-gaia/gaia` — technical reference

Companion to [`README.md`](./README.md), which is the
user-facing doc. This file specifies the wire and file formats the package
depends on and the guarantees it makes.

---

## 1. Scope

`@amd-gaia/gaia` is a **binary delivery and process-lifecycle package**. It ships
no agent logic. It owns:

- resolving the host platform to a lock key,
- resolving saved GAIA settings to the native engine,
- downloading and **SHA-256 verifying** that agent and the terminal UI,
- caching them in stable, versioned locations,
- launching the terminal UI, or the agent sidecar directly.

The GAIA daemon's lifecycle and the agent's behavior are outside this package.
The launcher owns the sidecar it starts directly.

---

## 2. `binaries.lock.json`

Ships inside the published package (`files` includes it). It is the single source
of truth for what is downloaded and what it must hash to.

### 2.1 Schema (`schemaVersion` `3.0`)

```jsonc
{
  "schemaVersion": "3.0",
  "agentVersion": "0.4.0",
  "components": {
    "gaiacpp": {
      "componentVersion": "0.28.1",
      "baseUrl": "https://github.com/amd/gaia/releases/download/v0.28.1",
      "platforms": { "<platformKey>": { /* entry */ } }
    },
    "sidecar": {
      "componentVersion": "0.4.0",
      "baseUrl": "https://hub.amd-gaia.ai/agents/gaia/0.4.0",
      "platforms": { "<platformKey>": { /* entry */ } }
    },
    "tui": {
      "componentVersion": "0.28.2",
      "baseUrl": "https://hub.amd-gaia.ai/agents/terminal-hub/0.28.2",
      "platforms": { "<platformKey>": { /* entry */ } }
    }
  }
}
```

A component lane:

| Field              | Type     | Meaning                                                    |
| ------------------ | -------- | ---------------------------------------------------------- |
| `componentVersion` | `string` | That component's own released version                       |
| `baseUrl`          | `string` | Where **that component's** artifacts are served from        |
| `platforms`        | `object` | Platform key → entry                                        |

An entry:

| Field        | Type     | Meaning                                                     |
| ------------ | -------- | ----------------------------------------------------------- |
| `filename`   | `string` | Artifact name as published under **its component's** `baseUrl` |
| `executable` | `string` | Basename it is written as on disk (with the platform extension) |
| `sha256`     | `string` | Lowercase hex SHA-256 the download must match                |
| `size`       | `number` | Informational. **Not** enforced                              |

All three components are required; a lock without one is rejected at load.

**Why per-component, and why `3.0`.** `2.0` had one top-level `baseUrl` shared by
every component. That stopped being true once the TUI became the published
`terminal-hub` component (§2.2): the two live in different hub lanes at different
versions. A shared base URL cannot express that, so `2.x` is rejected at load with
an error naming the schema — never read as `3.x` with a missing field.

A `1.x`-shaped lock (a flat `binaries` map, one binary from one lane) is likewise
rejected.

### 2.2 Where each component comes from

| Component | Source                                | Published by            |
| --------- | ------------------------------------- | ----------------------- |
| `gaiacpp` | GitHub release `v<componentVersion>` of `amd/gaia` | the core GAIA release |
| `sidecar` | `agents/gaia/<agentVersion>/`         | this package's release  |
| `tui`     | `agents/terminal-hub/<componentVersion>/` | the core GAIA release |

The TUI is **consumed, not built here**. It is the same `tui/cmd/gaia` binary the
core release publishes as the `terminal-hub` component and a core install runs as
`gaia-cli` — so behaviour is identical by construction rather than by convention.
Building a second copy under this package's lane would put the same bytes at a
different version under a third naming convention, and the two would drift.

`gaiacpp` is consumed too: the same file, from the same release, that `gaia init` and
the daemon download (`gaia.daemon.sidecars.gaiacpp_fetch`).

The release resolves the **newest published** version of both when it runs
(`packaging/release_pins.py`) and never moves a pin back. A final core release then
fails unless the committed lock pins that core version's terminal UI and a `gaiacpp`
no older than the previous final (`util/check_flagship_release.py`). `gaiacpp` can
trail by one release because a core release's own `gaiacpp` is attached only after its tag.

The `tui` lane's origin is pinned in the lock rather than derived from the release
pipeline's hub-origin variable, so the release verifies the exact URL the shipped
lock will send users to. A release pointed at a non-default origin therefore moves
the sidecar lane and **not** the TUI lane; re-point `components.tui.baseUrl` too if
you need both.

### 2.3 Platform keys

`` `${process.platform}-${process.arch}` `` — e.g. `win32-x64`, `darwin-arm64`,
`linux-x64`. This matches `gaia.daemon.sidecars.platform.current_platform_key()`,
which normalises Python's `sys.platform` / `platform.machine()` into the same
namespace so the daemon and this package agree on a cache key.

**The `win32` ↔ `win` mapping.** The `terminal-hub` lane names its Windows
artifacts `gaia-win-x64.exe` / `gaia-win-arm64.exe` (Go's `GOOS` vocabulary), while
our keys come from `process.platform`, which says `win32`. The lock keeps the
`win32-*` key and carries the hub's spelling in `filename`:

| Platform key   | `tui` `filename`         |
| -------------- | ------------------------ |
| `win32-x64`    | `gaia-win-x64.exe`       |
| `win32-arm64`  | `gaia-win-arm64.exe`     |
| `darwin-x64`   | `gaia-darwin-x64`        |
| `darwin-arm64` | `gaia-darwin-arm64`      |
| `linux-x64`    | `gaia-linux-x64`         |
| `linux-arm64`  | `gaia-linux-arm64`       |

The mapping therefore lives in **data**, not in a code path — nothing branches on
the platform to build a name. `TUI_ARTIFACT_NAMES` (in `src/platform.ts` and in
`packaging/gen_binaries_lock.py`) is the authority both the shipped lock and the
release pipeline are checked against, because a wrong name here is not a build
failure anywhere: it is a 404 on a user's first run.

### 2.4 Platform coverage

| Platform key   | `gaiacpp` | `sidecar` | `tui` |
| -------------- | :-------: | :-------: | :---: |
| `win32-x64`    |    yes    |    yes    |  yes  |
| `darwin-arm64` |    yes    |    yes    |  yes  |
| `darwin-x64`   |    yes    |    yes    |  yes  |
| `linux-x64`    |    yes    |    yes    |  yes  |
| `linux-arm64`  |  **no**   |  **no**   |  yes  |
| `win32-arm64`  |  **no**   |  **no**   |  yes  |

`GAIACPP_ARTIFACT_NAMES` maps Intel macOS to `gaiacpp-darwin-x64`, first
built for GAIA 0.28.3. Check `gaia version` for the actual entries in the
installed lock. For a missing native pin, use a release
that includes the asset or set `GAIA_GAIACPP_PATH` to a trusted local
build. Without either, a native fetch raises `PlatformError`.

`sidecar` names the optional packaged Python wrapper. Its Linux x64 build
requires glibc 2.34 or newer. Linux arm64 and Windows arm64 have a TUI
artifact only. Neither the wrapper nor the TUI implements an agent loop.

### 2.5 Placeholder hashes

A pre-release checkout may use placeholder hashes for the unpublished
wrapper. Published packages require real hashes for all components.
The release pipeline computes wrapper hashes from the published artifacts,
verifies the terminal against the `terminal-hub` manifest, and verifies
`gaiacpp` against `gaiacpp-SHA256SUMS.txt`. It then checks the bytes at
the public URLs against the generated lock.

`isPlaceholderSha()` treats a value as a placeholder when it is all zeros or
contains `PENDING` (case-insensitive). A placeholder **blocks the fetch before any
network call** with a `PlatformError`. There is no flag, env var, or option that
relaxes this.

### 2.6 Which agent is installed

`gaia run`, `gaia fetch` and `fetchForRun()` resolve the saved
`flagship_agent` in GAIA's configuration. Both `gaiacpp` and the legacy
value `gaiapy` select `gaiacpp`. This is also the default with no saved
choice. Unknown names cause the CLI to report that it fetched only the TUI.
An unreadable configuration raises `ConfigError`. For another platform,
the launcher disregards the host's preference and stages the native engine
with the TUI.

`gaia serve` uses `fetchGaiacpp()` and starts the engine's own HTTP
server. Passing `--sidecar-dir` explicitly requests the wrapper, which
receives the same engine path through `GAIA_GAIACPP_PATH`.
`fetchAll()` downloads the engine, wrapper and TUI. `startSidecar()`
runs the supplied `binaryPath`. The caller is responsible for selecting
a trusted binary, typically the result of `fetchGaiacpp()`.

---

## 3. Integrity

The SHA-256 check is the package's security boundary.

- Stream the download to a temporary file and compare its SHA-256 with
  the lock before renaming it into place.
- On mismatch, delete the temporary file and raise `IntegrityError` with
  the expected and actual hashes.
- Re-hash cached binaries on every fetch. A matching copy needs no
  download unless forced.
- Set execute permission on POSIX.

Downloads always require a verified hash. Explicitly supplied local builds
and installations retained under the rules in section 4.2 are separate
trust decisions.

---

## 4. Filesystem layout

| Component | Default directory              | Executable          |
| --------- | ------------------------------ | ------------------- |
| `gaiacpp` | `~/.gaia/bin/`                 | `gaiacpp[.exe]`     |
| `sidecar` | `~/.gaia/agents/gaia/`         | `gaia-agent[.exe]`  |
| `tui`     | `~/.gaia/npm-cache/gaia-<agentVersion>/` | `gaia-cli[.exe]` |

The engine and wrapper follow `GAIA_HOME`, then `GAIA_CONFIG_DIR`, then
`~/.gaia`. Blank values count as unset, and a leading `~` and environment
variables are expanded. The terminal cache stays under `~/.gaia` unless
overridden by `--cache-dir`.

### 4.1 The `.installed` sentinel

Installing the optional wrapper writes `.installed` beside it for
compatibility with the Hub installer. A verified cache hit also refreshes
the record. Only a fetch for this host writes the sentinel, so staging
a foreign binary leaves local discovery unchanged.

```json
{
  "id": "gaia",
  "version": "<sidecar componentVersion>",
  "language": "python",
  "installed_at": "<ISO-8601 UTC>",
  "artifact_sha256": "<the verified SHA-256>",
  "path": "<install directory>",
  "artifact_kind": "binary",
  "executable": "gaia-agent[.exe]"
}
```

The shape is a cross-repo contract with `InstalledAgent.to_dict()` in
`gaia.hub.installer`. Three fields are load-bearing:
`gaia.daemon.sidecars.fetch._hub_installed_binary` ignores the install unless
`artifact_kind` is `binary` and `executable` and `artifact_sha256` are non-empty,
and it **re-hashes the binary and raises `IntegrityError` if the file no longer
matches `artifact_sha256`** — so the recorded hash is the one actually verified,
never the lock's nominal value. `executable` must be a bare filename;
`installer.read_sentinel` discards a sentinel whose executable contains a path
separator, which reads as "never installed".

The native engine has its own record. Launching the TUI does not depend
on the wrapper or its sentinel.

The TUI directory is keyed by `agentVersion` — this package's version, not the
component's — so a bump of either never reuses the previous release's executable.

The TUI executable is renamed to `gaia-cli` on install, **never** `gaia`: the
`terminal-hub` artifact is `gaia-<platform>` and npm installs a `gaia` bin shim on
`PATH`, so keeping the hub's name would shadow the shim. `filename` (what is
downloaded) and `executable` (what is written) are separate fields for exactly this
reason, and `test/lock.test.ts` asserts it for every platform.

Both of these are overridable (`--sidecar-dir`, `--cache-dir`). The `gaiacpp`
directory is not: the daemon looks nowhere else for a download.

### 4.2 `gaiacpp` and its record

`gaiacpp` goes into `<GAIA home>/bin`, with `gaiacpp.install.json` beside it:

```json
{ "version": "0.28.1", "sha256": "<the verified SHA-256>", "tag": "v0.28.1" }
```

This is the record `gaia init` and Settings write. The daemon refuses a binary whose
bytes don't match it, so it is written just before the binary moves into place and put
back if that move fails.

The fetcher preserves newer versions, even with `--force`, and refreshes
the record for pinned bytes. An unreadable or mismatched record causes
replacement. With no record it checks `--version` and preserves unrecognized
builds. Older versions are upgraded. An equal version can be replaced with
`--force`. A set `GAIA_GAIACPP_PATH` overrides engine downloads; if it names no
executable file, the fetch raises `BinaryNotFoundError`.

`--platform` for another host stages `gaiacpp` in the TUI's cache directory, with no
record.

---

## 5. Sidecar HTTP surface

The HTTP server lives in `cpp/agents/gaiacpp/sidecar.cpp`. The native engine
owns the agent, sessions and tool execution. The optional `gaiapy` wrapper
forwards to this engine. Use `GET /version` on the running binary to discover
the contract. The current source reports `apiVersion: "2.27"`. Features added
within this major version have explicit capability flags. A release lock may
pin an older binary, so check the capabilities your client needs.

See also the [gaiacpp wire protocol](https://amd-gaia.ai/docs/spec/gaiacpp-wire-protocol#daemon-sidecar-http-and-sse).

### 5.1 Endpoints

The server binds to loopback. Only the first three probes are public.
Use the bearer token for all other requests, including readiness checks.

| Method and path | Result or request |
| --- | --- |
| `GET /health` | `status`, `service`, `active_runs`. Liveness only. |
| `GET /version` | `apiVersion`, `agentVersion`, `capabilities` and `harness_settings`. |
| `GET /v1/gaia/version` | The same contract and capabilities, with `agent: "gaia"` and the build version in `version`. |
| `GET /v1/gaia/init` | Model readiness. HTTP 503 includes a `hint` when unavailable. |
| `POST /v1/gaia/query` | Start a turn and stream Server-Sent Events. |
| `POST /v1/gaia/query/{run_id}/cancel` | Stop a run. A cancel can arrive before its query. |
| `POST /v1/gaia/query/{run_id}/respond` | Reply to `needs_input` with `request_id` and `value`. |
| `POST /v1/gaia/query/{run_id}/tool_decision` | Reply to `needs_confirmation` with `confirm_id` and `decision`. |
| `POST /v1/gaia/query/{run_id}/followup` | Send `text` to a running turn. |
| `POST /v1/gaia/sessions/{id}/workspace` | Set `enabled` and `folders`. Check `commands_ask` in the response. |
| `POST /v1/gaia/sessions/{id}/internet` | Change `internet_off` during the turn. |
| `POST /v1/gaia/sessions/{id}/bypass` | Set `enabled` for full access in this chat. |
| `GET /v1/gaia/sessions/{id}/tools` | Tools in the chat. |
| `GET` or `DELETE /v1/gaia/sessions/{id}/grants` | Read the session's saved decisions or revoke a grant by `?key=`. |
| `DELETE /v1/gaia/sessions/{id}` | Release the session when `capabilities.end_session` is true. |
| `GET` or `POST /v1/gaia/memory` | List or create shared memories. |
| `PUT` or `DELETE /v1/gaia/memory/{id}` | Update or remove a memory. |
| `GET /v1/gaia/skills` | List installed skills. |
| `POST /v1/gaia/events` | Experimental delivery of `session_id`, `source` and `payload`. |

#### `/query` request body

```json
{
  "query": "What makes a rainbow?",
  "run_id": "turn-1",
  "session_id": "chat-1",
  "context": [],
  "turns": [],
  "can_answer_questions": false
}
```

Send a nonblank `query`, a fresh `run_id` and an array in `context`.
The optional `session_id` associates a chat with its state. Identifiers
use 1–128 characters from `A–Z a–z 0–9 _ . : -`. A UUID works for either.

| Option | Contract |
| --- | --- |
| `context` | Earlier user and assistant messages. Supply an empty array for the first turn or when using `turns`. |
| `turns` | An ordered list of message arrays. Include the previous replies' `model_messages` to preserve tool calls and results. Supplying both `turns` and a nonempty `context` returns 422. |
| `turns_complete` | Use only with `turns` and `session_id` when sending the complete transcript and the version advertises this capability. Allows history compaction. |
| `model`, `provider` | Choose a model on Lemonade. Omit `provider` or send `lemonade` or `local`. Other providers return 400. |
| `vision_model`, `reasoning_effort`, `ctx_size` | Check the corresponding capabilities. Effort is a single word. Context size is an integer of at least 1024 tokens. |
| `sampling` | Requires `capabilities.sampling: true` on `gaiacpp`. Omit for `gaiapy` and older agents. Send only the fields to override on this turn. |
| `max_steps` | Positive integer limiting agent steps. |
| `can_answer_questions` | Set to `true` only when the client will handle interactive events. A session is required. |
| `reasoning` | Request separate reasoning deltas. |
| `reply_style` | `text` (the default) or `voice`, for this turn only. Requires `capabilities.reply_style: true`. A `voice` answer opens with `<spoken>…</spoken>`, one or two sentences to read aloud, and a short status line comes before each tool call. Remove the tags before showing the answer. Any other value returns 422. |
| `documents` | Absolute paths of the current attachments. Send the complete set each turn and an empty list after removing them. |
| `working_directory` | An existing absolute directory for relative paths. Read access is configured separately. |
| `allowed_paths` | The chat's file access scope, using absolute paths. |
| `memory` | Use `on`, `off` or `private`. Apply the chat's preference each turn. |
| `internet_off` | Set `true` to filter recognised online tools and commands. Scripts can still use the network. Set `false` to remove the filter. A retained session keeps the last value if omitted. Use the session route for a change during the turn. |
| `workspace_folders` | Requires a session and `capabilities.workspace_folders`. Existing absolute project folders enable scoped changes. Send `[]` to revoke or omit to preserve the current grant. |
| `changes_turn_id` | Request undo snapshots for tracked edits in a session. Use a fresh ID of 14 digits, a hyphen and eight lowercase hex digits. |

For example, `"sampling": {"temperature": 0, "top_p": 0.9}` keeps all other
model defaults. The object accepts `temperature` (0–2), `top_p` and `min_p`
(0–1), `top_k` (integer 0–2147483647) and `repeat_penalty` (0 or higher).
For local Lemonade models, `sampling.enable_thinking` accepts `true` or
`false` and replaces any launch or saved effort. Sending this switch with
a `reasoning_effort` string returns 422, as do unknown fields, nulls or
invalid values inside `sampling`.

Workspace access permits eligible edits. Commands still require confirmation
when the workspace guard is unavailable. Check `capabilities.workspace_commands_ask`
for a reason. Sandboxed commands require a supported Linux host with bubblewrap.
Keep read scope, workspace and full access as separate choices.

For undo, use a session ID containing only letters, digits, underscores, dots
and hyphens, without a trailing dot. The engine records `file_write` and
`file_edit` in `GAIA_HOME/snapshots/<session_id>/<changes_turn_id>` before
mutation. A snapshot failure prevents the write. Check the recorded hash
before restoring and tell users which other changes are untracked.

#### One-shot requests

Omit `session_id` and inspect `capabilities.one_shot_fields`. Use only the
advertised options. The current engine recognizes `time_limit` in whole
seconds, `allowed_tools` and `disallowed_tools` as lists of tool globs,
`no_web`, `no_skills`, `skip_permissions` and `full_access`. A supplied
`allowed_tools` needs at least one pattern. Active one-shot options on a
chat return 422. The engine refuses `full_access` with `GAIA_ALLOWED_PATHS`
set. A client must obtain permission before expanding access.

#### Stream and completion

Consume `data: <json>` records separated by blank lines. Ignore keepalive
comments. Disconnecting cancels the run. Check the HTTP status before
decoding SSE, then read through the terminal event. A successful HTTP
response alone does not establish that the turn succeeded.

- `status` includes a message and may carry a phase. On `retracts_answer`,
  discard the provisional answer since the last tool call.
- `token.delta` contributes to the answer. `reasoning.delta` is separate.
  `speed` and `context_usage` report progress when measurements exist.
- `tool_call` and `tool_result` report the tool with arguments or results.
  `draft` previews a file. Replace its preview unless `append` is true.
- `needs_input` asks a question. Send the matching `request_id` and up to
  8192 UTF-8 bytes of non-sensitive text as `value` to `/respond`.
  An unknown run returns 404, a stale request 409 and invalid input 422.
- `needs_confirmation` pauses for a decision. See below.
- `followup_taken` and `followup_returned` report follow-up delivery.
- `final` carries the authoritative `answer`. Check `failed` and `failure`
  before reporting success. Keep any partial answer and its explanation.
  Optional fields include `usage`, `performance`, `context` or
  `context_error`, `time_limit_reached`, `withheld_tools` and `model_messages`.
- `error` carries `detail` and `status`. Surface the failure to the caller.
  End of stream without a terminal event is also an error.

#### `needs_confirmation` arguments

Display `action`, `summary`, `args`, `risk` and any `prompt_context`.
A batch of writes can use `action: "write_files"` with `args.folder` and
`args.files`. For reads, `allow_path_access` can describe several paths.
Show the complete scope before asking for a choice.

Send the event's `confirm_id` with `decision` to `/tool_decision` on the
matching run. Choices include `allow`, `deny`, `always`, `always_changes`
and `timeout`. Offer a standing answer only for the scope advertised by
the event, including `changes_scope` for `always_changes`. A reply to a
question cannot authorize a tool.

A turn without a session, or with `can_answer_questions: false`, runs
unattended. It ends at a gated call with a failed `final` instead of
waiting for a decision that cannot arrive.

#### Provider refusals

On `gaiacpp`, a provider refusal inside a stream can include
`final.provider_error` with `model` (the full provider-qualified ID) and
`status_code` (404 for a missing model, 403 for a refused request or 429
for a rate limit). Only a 404 warrants marking that model unavailable.

### 5.2 `session_id` and agent retention

Reuse one session ID for a chat. POST the transcript each turn even when
the same process still owns the session. For tool-aware history, start
with `context: []` and `turns: []` and append each completed turn's
`model_messages` array to the next request's `turns`.

If a terminal event reports `session_created: true`, the engine created
a session or recreated it after eviction. Clear stale grants in the
client. For a complete transcript, check `capabilities.turns_complete`
before sending `turns_complete: true`. Summary behavior follows the
engine's `history_compaction` setting.

When closing a chat, check `capabilities.end_session` and call
`DELETE /v1/gaia/sessions/{id}` to free state and stop the session's
MCP servers. An unknown session returns 404. A busy one returns 409.
Finish or cancel the active turn before retrying.

### 5.3 Version gate

`checkVersion()` reads `/version` and compares the **major** of `apiVersion`
against this package's `API_VERSION`. A differing major is a breaking contract
change and raises `VersionMismatchError`. A higher minor with the same major is a
backward-compatible addition and is accepted.

### 5.4 Caller authentication

`startSidecar` creates a fresh session token by default. The launch
environment carries a file path in `GAIA_GAIA_SIDECAR_TOKEN_FILE`.
The launcher writes the token to a temporary file with mode `0600` on
POSIX and cleans up the directory on exit. A host can supply `authToken`
or the legacy `GAIA_GAIA_SIDECAR_TOKEN` in its options. The child receives
the file path even in those cases.

Use `Authorization: Bearer <token>`. Keep the token out of logs, URLs and
command arguments. `serve` prints the private file's path. Programmatic
callers use the returned `authToken`. The server checks loopback `Host`
and `Origin` headers. An invalid token on a protected route returns 401.

### 5.5 Other transports

The TUI starts `gaiacpp --stdio`. Python callers can use `gaiapy.Session`
or `gaiapy.run` to drive the same native engine. Use the HTTP sidecar
above for the Node integration. The OpenAI-compatible `gaiacpp serve`
command has a different interface from `npx @amd-gaia/gaia serve`.

### 5.6 Adding to a turn already running

POST `{"text":"Also include the date."}` to
`/v1/gaia/query/{run_id}/followup` while keeping the query stream open.
The client should watch for `followup_taken` and return any unsent
`followup_returned.texts` to the user. For cancellation, POST to the
matching `/cancel` route and consume the terminal event.

### 5.7 Mail

Configure the connector and grant access before requesting mail tools.
Use the session's `/tools` route to discover available operations. Handle
approval events before any sensitive action. See the
[email guide](https://amd-gaia.ai/docs/guides/email).

## 6. Process ownership

Two distinct paths, deliberately:

### 6.1 `gaia run` — the normal path

The launcher fetches and verifies the native engine and TUI, starts
the TUI and propagates its exit code. The TUI owns its stdio connection
to `gaiacpp` and starts or attaches to the daemon for host services.
The npm launcher starts no HTTP listener on this path.

### 6.2 `gaia serve` — the direct path

The launcher fetches `gaiacpp` and starts its HTTP server directly.
With `--sidecar-dir` it starts the compatibility wrapper around the same
engine. Both paths check the port, spawn the process, wait for health,
check the API version, then supervise the process through shutdown.

If the process exits without a stop signal, `serve` prints a
`SidecarExitedError` with its exit code or signal and exits `1`. It does not
restart the process, so run it under a supervisor that restarts on failure.

The port is checked **before** the spawn, and a taken port raises
`PortInUseError` without starting anything. That ordering is the guarantee: the
frozen sidecar spends seconds unpacking before it attempts its bind, while an
incumbent answers `/health` in milliseconds — so a post-spawn check alone would
see a healthy port and a still-alive child, and hand back a handle for a server
it does not own. `assertOurs` and the re-probe after a failed health wait remain
as backstops for the narrower window where something binds after the pre-flight.

### 6.3 Tree-kill

A wrapper may start an engine child. Terminating the parent alone could
leave the listener alive on port `8141`. Teardown targets the process tree.

- **POSIX** — spawned `detached` so the child leads its own process group;
  `process.kill(-pid, SIGTERM)`, escalating to `SIGKILL` after the timeout.
- **Windows** — `taskkill /PID <pid> /T /F`.

`autoCleanup` (default `true`) also reaps on `exit`, `SIGINT`, `SIGTERM`,
`SIGHUP`, `uncaughtException`, and `unhandledRejection`. A `SIGKILL` of the parent
is the one case no in-process handler can catch. A host with its own handler for a
signal keeps ownership of it, and the sidecar is left running for that handler.

`gaia serve` uses both: Ctrl+C before it is ready kills the sidecar at once and
ends `serve` by that signal; once ready, it shuts the sidecar down gracefully.

`startSidecar()` shuts the sidecar down before rethrowing on any failure, so a
failed start never leaks a process.

---

## 7. Exit codes

| Code    | Meaning                                                                 |
| ------- | ----------------------------------------------------------------------- |
| `0`     | Success                                                                 |
| `1`     | A typed failure: `IntegrityError`, `PlatformError`, `HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `PortInUseError`, `SidecarExitedError`, `MalformedResponseError`, `ConfigError`, or an unexpected error; also `serve` on Ctrl+C when the sidecar survives the forced kill (the message names its pid and the kill command), or when the sidecar exits without being asked to stop |
| `2`     | Usage error: unknown command, an unknown option, invalid `--port`, or a flag the command does not read (`run --port`, `serve --component`, `serve --cache-dir`, `run`/`serve` `--platform`), `--sidecar-dir` when the agent is `gaiacpp`, an unknown `--component`, or a non-https `--base-url` without `--allow-insecure-base-url` |
| *other* | From `run`: the TUI's own exit code, propagated verbatim                 |

A TUI killed by a signal propagates as `128 + signum` (the shell convention), so a
Ctrl+C is distinguishable from a clean `0`.

---

## 8. Errors

All extend `GaiaError`, so `instanceof GaiaError` catches any of ours.

| Class                  | Raised when                                                    |
| ---------------------- | -------------------------------------------------------------- |
| `IntegrityError`       | A download's SHA-256 does not match the lock, or a resolved binary's does not |
| `PlatformError`        | Unsupported platform, missing/incomplete entry, placeholder hash, malformed lock |
| `HealthTimeoutError`   | The sidecar did not report healthy within the timeout          |
| `VersionMismatchError` | `apiVersion` major differs from this package's                 |
| `BinaryNotFoundError`  | A binary is absent from disk when spawning, or `GAIA_GAIACPP_PATH` names no executable file |
| `PortInUseError`       | The bind port was already taken; nothing was spawned            |
| `SidecarExitedError`   | The spawned sidecar died while the port answered — something else owns it |
| `HttpError`            | A non-2xx from a sidecar probe                                 |
| `MalformedResponseError` | A 2xx from a sidecar probe whose body is not JSON            |
| `ConfigError`          | GAIA's `config.json` can't be read, so the chosen agent is unknown |

Per the repo's no-silent-fallbacks rule, every message names what failed, what to
do, and where to look next.

---

## 9. Timeouts

| Operation             | Default   | Why                                              |
| --------------------- | --------- | ------------------------------------------------ |
| Download (per binary) | `300000`ms | The frozen sidecar is a large artifact           |
| Health wait           | `60000`ms  | A cold one-file build unpacks before it binds    |
| Health poll interval  | `250`ms    |                                                  |
| `/health` probe       | `1000`ms   |                                                  |
| `/version` probe      | `5000`ms   |                                                  |
| Shutdown grace        | `5000`ms   | Then `SIGKILL` / forced                          |

---

## 10. Public API

Exported from the package root — see `src/index.ts`.

**Fetch:** `fetchForRun`, `fetchGaiacpp`, `fetchAll`, `fetchBinary`, `verifySha256`, `fileSha256`,
`binaryExists`, `defaultCacheDir`, `daemonSidecarCacheDir`,
`gaiacppDir`, `INSTALLED_SENTINEL_NAME`, `GAIACPP_RECORD_NAME`, `SIDECAR_AGENT_ID`.

**Lifecycle:** `spawnSidecar`, `startSidecar`, `waitForHealth`, `checkVersion`,
`health`, `version`, `shutdown`, `runTui`, `resolveSidecarPath`, `resolveTuiPath`,
`sidecarExecutableName`, `tuiExecutableName`, `generateSessionToken`.

**Platform:** `currentPlatformKey`, `loadLock`, `resolveEntry`, `componentLock`,
`componentBaseUrl`, `platformsFor`, `defaultLockPath`, `isPlaceholderSha`,
`COMPONENTS`, `SCHEMA_MAJOR`, `GAIACPP_ARTIFACT_NAMES`, `TUI_ARTIFACT_NAMES`,
`SUPPORTED_SIDECAR_PLATFORMS`, `SUPPORTED_TUI_PLATFORMS`, `SUPPORTED_PLATFORMS`.

**Constants:** `AGENT_ID`, `API_VERSION`, `DEFAULT_HOST`, `DEFAULT_PORT`,
`RESERVED_PORT`, `TOKEN_FILE_ENV_VAR`, `TOKEN_ENV_VAR`.

`resolveSidecarPath` checks the optional wrapper. `resolveTuiPath` checks
the TUI. Both compare the cached file with its lock hash before returning
a path to launch. Use `fetchGaiacpp` to resolve the engine itself.
These checks read the entire file, so resolve once at startup. Pass
`{ verify: false }` only for a trusted local build. Pass `{ lock }`
to reuse an already-loaded lock.

---

## 11. Logging

`DEBUG=gaia` (or `DEBUG=*`) enables debug output. **Everything goes to stderr** —
stdout belongs to the TUI once it is exec'd, and to machine-readable JSON for
`fetch` / `version`.

## Developer engineering mode

- **Opt-in.** The agent enables it with `--developer-mode`, `GAIA_DEVELOPER_MODE=1`
  in the host process, or `developer_mode: true` in `~/.gaia/config.json` (the
  Developer mode switch in both apps); `GAIA_DEVELOPER_MODE=0` turns a saved
  switch off.
- **Model gate.** It runs only when the chat model is `fireworks.deepseek-v4p1-flash-1214`.
  On any other model the skill and tools are not loaded, and after a mid-chat
  model switch each tool refuses until the chat is back on it. `gaia engineering` and the engineering MCP server accept only
  the explicit `--developer-mode` flag. It is separate from diagnostic `--dev`.
- **Surface.** Only in that mode does the agent load the `gaia-harness-engineering`
  skill and the `share_engineering_context`, `append_engineering_context`,
  `approve_engineering_code`, `engineering_status`, `open_engineering_app`,
  `revoke_engineering_context`, `start_gaia_fix` and `gaia_fix_status` tools.
- **Fixing itself.** `start_gaia_fix` asks for approval, then runs a coding agent
  (the coder saved as `developer_coder`, GAIA on DeepSeek unless the user chose
  the Claude Code CLI; its `coder` argument names one for a single fix) in a new
  git worktree of the checkout
  GAIA runs from and returns a `fix_id` at once; `gaia_fix_status` reports
  `running`, `finished` or `failed` with the worktree, branch and files changed.
  It needs a source checkout and applies nothing to the running GAIA. Sessions without it have none of them.
- **Consent.** Sharing, appending and code approval each ask for a fresh approval of
  the exact content or scope shown. None of them can be remembered or auto-approved.
  Snapshots are recipient-bound and expire; revoking stops future reads.
- **Pairing.** Configure the coding app's MCP connection from a Python GAIA install
  with the `[mcp]` extra. The frozen binary this package ships can reuse that
  configuration but cannot launch the Python MCP server itself.
- **Code.** Fixes happen in the coding app, in worktrees from GAIA's managed source
  cache. Preview results are reported by that app, not verified by GAIA. Nothing
  self-assesses or updates the installed GAIA.

See the [usage guide](https://amd-gaia.ai/docs/guides/harness-engineering).
