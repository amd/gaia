# `@amd-gaia/gaia` — technical reference

Version **0.3.10**. Companion to [`README.md`](./README.md), which is the
user-facing doc. This file specifies the wire and file formats the package
depends on and the guarantees it makes.

---

## 1. Scope

`@amd-gaia/gaia` is a **binary delivery and process-lifecycle package**. It ships
no agent logic. It owns:

- resolving the host platform to a lock key,
- picking the agent program GAIA starts on this PC (§2.6),
- downloading and **SHA-256 verifying** that agent and the terminal UI,
- caching them in stable, versioned locations,
- launching the terminal UI, or the agent sidecar directly.

It does **not** own the GAIA daemon's lifecycle, the sidecar's supervision, or
any agent behaviour. See §6 for where those boundaries sit.

---

## 2. `binaries.lock.json`

Ships inside the published package (`files` includes it). It is the single source
of truth for what is downloaded and what it must hash to.

### 2.1 Schema (`schemaVersion` `3.0`)

```jsonc
{
  "schemaVersion": "3.0",
  "agentVersion": "0.3.10",
  "components": {
    "gaiacpp": {
      "componentVersion": "0.28.1",
      "baseUrl": "https://github.com/amd/gaia/releases/download/v0.28.1",
      "platforms": { "<platformKey>": { /* entry */ } }
    },
    "sidecar": {
      "componentVersion": "0.3.10",
      "baseUrl": "https://hub.amd-gaia.ai/agents/gaia/0.3.10",
      "platforms": { "<platformKey>": { /* entry */ } }
    },
    "tui": {
      "componentVersion": "0.28.1",
      "baseUrl": "https://hub.amd-gaia.ai/agents/terminal-hub/0.28.1",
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
| `darwin-x64`   |  **no**   |    yes    |  yes  |
| `linux-x64`    |    yes    |    yes    |  yes  |
| `linux-arm64`  |  **no**   |  **no**   |  yes  |
| `win32-arm64`  |  **no**   |  **no**   |  yes  |

The `linux-x64` sidecar is built on a glibc 2.34 floor (#5545), so it needs
glibc 2.34 or newer at run time (Ubuntu 22.04, Debian 12, RHEL 9 or later).
On an older distro it fails at launch. It does not bundle ALSA (LGPL): speaker
labelling loads the host's `libasound.so.2`, and on a host without it raises a
`DiarizationError` naming the package to install (`libasound2`, `libasound2t64`
on Ubuntu 24.04+, or `alsa-lib`). The transcript is still produced, and nothing
else needs the library.

`terminal-hub` publishes all six. The sidecar is a PyInstaller freeze, produced on
the platform it targets, and there is no arm64 Linux or arm64 Windows freeze.
Resolving `sidecar` on those two keys raises `PlatformError` naming the platform
and the supported set — it is not silently skipped, and the TUI is not launched
without an agent behind it.

### 2.5 Placeholder hashes

The committed lock carries real hashes, never placeholders: the desktop-installer
build verifies the sidecar it bundles against it, and a placeholder there fails
that build on every platform (#3932). The release pipeline regenerates the file
with real hashes: for the sidecar, computed from the artifacts it just published;
for the TUI, computed from the `terminal-hub` artifacts it downloaded and
cross-checked against that lane's own recorded hashes
(`agents/terminal-hub/manifest.json`, which the hub computes server-side at publish
time); for `gaiacpp`, computed from the release's files and cross-checked against its
`gaiacpp-SHA256SUMS.txt`. All are then re-fetched from the public origin and re-hashed before the
release is allowed to ship, and the release then opens a PR that commits the same
file to `main`.

`isPlaceholderSha()` treats a value as a placeholder when it is all zeros or
contains `PENDING` (case-insensitive). A placeholder **blocks the fetch before any
network call** with a `PlatformError`. There is no flag, env var, or option that
relaxes this.

### 2.6 Which agent is installed

`gaia run` and `gaia fetch` install the program the GAIA daemon starts, by the same
rule as `gaia.harnesses.default_harness`:

1. `flagship_agent` in GAIA's `config.json` (`GAIA_CONFIG_FILE`, else
   `GAIA_CONFIG_DIR`, else the GAIA home), when set: `gaiacpp` → `gaiacpp`,
   `gaiapy` → `sidecar`. Any other name installs no agent and prints a notice. A
   config file that can't be parsed is a `ConfigError`, never a guess.
2. Otherwise `gaiacpp` on every platform the lock lists it for, else `sidecar`.

`--platform` skips step 1: the saved choice belongs to this PC.
`test/agent-program.test.ts` checks the shipped lock against the daemon's tables.

`gaia serve`, `fetchAll()` and `startSidecar()` always use `sidecar`: §5 is its REST
surface.

---

## 3. Integrity

The SHA-256 check is the package's security boundary.

- Downloaded bytes are hashed in memory and compared against the lock **before
  anything is written to the cache path**.
- On mismatch: `IntegrityError`, message naming expected vs actual, nothing left
  on disk.
- Writes go to `<path>.download.<pid>` and are `rename`d into place, so a crash
  mid-write never leaves a partial file that a later run treats as verified.
- A cache hit requires re-hashing the on-disk file and matching the lock.
  A cached file whose bytes drifted is re-downloaded, not reused.
- POSIX installs `chmod 0o755` after the rename.

There is no unverified path, no "warn and continue", and no way to disable the
check.

---

## 4. Filesystem layout

| Component | Default directory              | Executable          |
| --------- | ------------------------------ | ------------------- |
| `gaiacpp` | `~/.gaia/bin/`                 | `gaiacpp[.exe]`     |
| `sidecar` | `~/.gaia/agents/gaia/`         | `gaia-agent[.exe]`  |
| `tui`     | `~/.gaia/npm-cache/gaia-<agentVersion>/` | `gaia-cli[.exe]` |

The sidecar directory is a **cross-repo contract** with
`gaia.daemon.sidecars.fetch.default_cache_dir("gaia")`, so it follows the GAIA
home as the daemon does: `$GAIA_HOME/agents/gaia/` when `GAIA_HOME` is set, else
`$GAIA_CONFIG_DIR/agents/gaia/` when that is set, else the default above. A blank
value counts as unset, and a leading `~` and variables are expanded. The `tui`
directory does not move. The daemon spawns and
supervises the sidecar and does its own SHA-256 check on the binary it finds
there; installing an already-verified binary at that path turns the daemon's fetch
into a cache hit instead of a second multi-hundred-megabyte download.

### 4.1 The `.installed` sentinel

Installing the sidecar also writes `.installed` beside it
(`~/.gaia/agents/gaia/.installed` by default), the record
the daemon and the TUI both read to answer "is this agent installed?". It is
written on a **cache hit as well as a fresh download**, so an install staged by
an earlier release repairs itself on the next run, and only when the fetch
produced a runnable local install — that is, for the `sidecar` component (the
TUI is not a hub agent) **and** for this host's own platform. A `--platform`
fetch stages a binary for a different host; recording it would hand the daemon a
wrong-architecture executable that re-hashes correctly and then fails to exec.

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

Without the sentinel the daemon sees no install and the TUI falls back to running
`gaia-agent` as its own stdio child — spawning the REST sidecar over stdio and
filling the chat with uvicorn's startup log.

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

An installed `gaiacpp` is replaced only when it is older than the pin, or when its
record is unusable or doesn't match it. A newer one is kept even with `--force`. A copy
without a record (`install.sh` leaves none) is asked for its `--version` and kept if it
can't answer. When `GAIA_GAIACPP_PATH` names a build, nothing is downloaded.

`--platform` for another host stages `gaiacpp` in the TUI's cache directory, with no
record.

---

## 5. Sidecar HTTP surface

Served by `gaiapy.server`. Bound to `127.0.0.1` only.

Every request must carry a loopback `Host` header. A `Host` that is non-loopback,
absent or empty is refused with `400` before routing — that check is what defeats
DNS rebinding, so it fails closed rather than serving a request that simply omits
the header.

| Property           | Value                                   |
| ------------------ | --------------------------------------- |
| Default port       | `8141` (`DEFAULT_PORT` in `server.py`)  |
| Reserved port      | `4001` — refused with a `RangeError`    |
| Contract version   | `API_VERSION = "2.36"`                  |
| Agent id / prefix  | `gaia` → `/v1/gaia/...`                 |

### 5.1 Endpoints

| Method | Path                             | Purpose                                        |
| ------ | -------------------------------- | ---------------------------------------------- |
| `GET`  | `/health`                        | Liveness. `{ "status": "ok", "service": "gaia-agent-gaia", "active_runs": 0 }`; `active_runs` counts turns running or waiting on an answer |
| `GET`  | `/version`                       | Contract probe. `{ "apiVersion", "agentVersion" }` |
| `GET`  | `/v1/gaia/version`               | The TUI's negotiation probe                    |
| `GET`  | `/v1/gaia/init`                  | Readiness detail (Lemonade, model, connectors) |
| `GET`  | `/v1/gaia/memory`                | The `/memory` snapshot (contract ≥ 2.13)       |
| `GET`  | `/v1/gaia/skills`                | The skills the agent can load (contract ≥ 2.17) |
| `POST` | `/v1/gaia/query`                 | The streaming surface (`text/event-stream`)    |
| `POST` | `/v1/gaia/query/{run_id}/cancel` | Cancel a run by its host-minted `run_id`       |
| `POST` | `/v1/gaia/query/{run_id}/respond`| Answer a mid-run question                      |
| `POST` | `/v1/gaia/query/{run_id}/tool_decision` | Answer a confirmation-gated tool (≥ 2.14) |
| `POST` | `/v1/gaia/sessions/{session_id}/bypass` | Turn full access on or off for one session (≥ 2.14): gated tools run unasked, the shell runs any command and Python runs any code. On a run the caller can answer, the file tools are granted out-of-scope paths unasked (still inside `GAIA_ALLOWED_PATHS`) |
| `POST` | `/v1/gaia/sessions/{session_id}/workspace` | Turn workspace access on or off for one session (≥ 2.35): `{ "enabled", "folders" }`. File edits in the folders, and shell commands that start there, run unasked, the commands inside the OS sandbox; everything else still asks. Returns `commands_ask` when the sandbox can't run on this PC. Needs the caller-auth token to turn on; an unknown session is a `404` |
| `POST` | `/v1/gaia/sessions/{session_id}/internet` | Turn one session's internet on or off from its next tool call, including in a turn already running (≥ 2.23) |
| `GET`  | `/v1/gaia/sessions/{session_id}/grants` | The session's "always" answers, `{ key, label }` each (≥ 2.26) |
| `DELETE` | `/v1/gaia/sessions/{session_id}/grants` | Revoke one (`?key=`) or all of them (≥ 2.26) |
| `GET`  | `/v1/gaia/sessions/{session_id}/tools` | The tools the session's agent can call now, `{ name, description, category }` each; an unknown session is a `404` (≥ 2.27) |
| `DELETE` | `/v1/gaia/sessions/{session_id}` | End the session: close its agent and stop the MCP servers it started. An unknown session is a `404`; one running a turn is a `409` (≥ 2.30) |
| `POST` | `/v1/gaia/query/{run_id}/followup`| Add to a run already in flight (contract ≥ 2.15) |

#### `/query` request body

The full, machine-readable contract — every field, type, and which are
required — is the committed
[`openapi.gaia.json`](https://github.com/amd/gaia/blob/main/hub/agents/gaia/python/openapi.gaia.json),
regenerated from the live routes by `python -m gaiapy.export_openapi` and
checked for drift in CI. Required: **`query`**, **`run_id`**,
**`context`** — `additionalProperties: false`, so an unrecognized field or a
missing required one is `422` before the agent runs. `run_id` must parse as a
UUID (`uuid.UUID(v)`); a non-UUID string is also `422`. Everything else
(`model`, `provider`, `max_steps`, `session_id`, `can_answer_questions`,
`documents`, `allowed_paths`, `working_directory`, `memory`, `internet_off`,
`workspace_folders`, `changes_turn_id`, `surface`, `reply_style`, and the
one-shot fields below) is optional.

A `query` that starts with `/research` is a research turn: the agent loads its
`research-report` skill (or reuses it) and keeps the skill's instructions in the
prompt for the turn and the next few. The topic after `/research` becomes the
user's message, so memory and the conversation keep what the user asked, and
the turn's context gets a research brief: cite, inline, a page fetched in the
conversation for every factual claim, and end with a Sources list. Bracketed
notes a caller puts before the command (the Agent UI's `[This chat is working
in the folder …]`) stay in front of the topic. A bare `/research` asks the user
for a topic. `/research-report`, the skill's own `/<skill-name>` command, is the
same research turn, brief and citation check included.
Before a research turn's answer is final, its cited links are checked against
the conversation's `search_web`, `fetch_page` and `download_file` results (a
PDF counts once its downloaded file is read): a link that was never fetched, or that appears in
no result at all, is sent back to the model once to fetch or drop. Links still
unbacked after that are listed in the `final` answer under "I couldn't confirm
all of this". An answer that cites nothing is sent back only when that turn
fetched pages of its own, so a follow-up in a research chat that does a task
(drafts a memo) answers with its own result.
The agent needs `search_web` and `fetch_page` for it; a profile without them
ends the turn with an `error` naming the missing tools. Any other `query` runs
unchanged.

`max_steps` (≥ 1) caps agent-loop steps for this turn. Omit it and the default
is **1000** (`FLAGSHIP_MAX_STEPS`). A value in this body, or
`GAIA_AGENT_MAX_STEPS` in the sidecar's launch environment, still wins.

`context` is the transcript you push. It replaces the agent's history for the
turn. If it doesn't fit beside the agent's prompt and tools in the model's
window, the agent drops the oldest whole turns until it does, and streams a
`status` event saying older messages are out of the model's view. The model is
told as well: the oldest user message it still reads opens with one bracketed
sentence saying earlier turns exist and are no longer shown, so it says it can
no longer see them instead of denying them. `turns` is fitted the same way. The
agent only knows about turns it was sent: a caller that leaves turns out before
calling (the Agent UI does) adds the same sentence itself. A single turn
bigger than the whole budget is kept, not dropped: its longest messages are cut
with a note saying how many characters are missing, so its answer stays in view.

`documents` (contract ≥ 2.16) carries the absolute paths of the files the user
attached to the conversation. Send the whole set on every turn. Before the turn
runs, the agent indexes the ones it has not indexed yet, so a file attached
mid-conversation is read on the next turn, and drops from the session's index
any file an earlier turn sent that this one leaves out, so a detached or deleted
file is no longer searched. Its grant goes with it, so it can no longer be read either, unless a folder the caller granted holds it. Send an empty list when none are attached. A conversation searches at most 100 documents or 10,000 passages at once: past that the rest are granted but not loaded, the `index_documents` step says how many and which limit was reached, and the agent loads one when asked about it by name. Each path is granted as that exact
file, never its folder. A relative path is a `422`. A missing file, a folder, or
a secret the path policy refuses is reported as not indexed in the turn's
`index_documents` step, and the turn still runs. Pre-2.16 binaries `422` the
field, so probe `/version` before sending it.

`allowed_paths` (contract ≥ 2.18) carries the conversation's file scope as the
caller computed it, so the agent works in the folders the caller's UI shows. A
new session is built with exactly that scope; a retained session gains any
entry it lacks and drops none until the session ends — neither what the user
granted mid-chat nor an entry the caller has since stopped sending. `GAIA_ALLOWED_PATHS`
still narrows it, and a bad entry stops the sidecar at startup (§5.4). In the
normal permission mode, a path outside the supplied scope is asked about before
it is granted. If the session has full access
(enabled through the session bypass route) and the caller can answer for the
session, that path is granted without a separate path prompt; this is the same
full-access behavior as in-process. Full access does not override
`GAIA_ALLOWED_PATHS`, the secret-path denylist, the write denylist, the
refusal of grants that cover the home folder or a drive root, or GAIA's chat
data (`$GAIA_HOME/chat`: every chat's attachments and document copies), where
the file tools open only a path sent in this turn's `documents` or
`allowed_paths`, and only to read (full access still runs shell and Python
code unchecked). A refused path there, or a file taken off the chat, is
reported to the model with "attach it to this chat (again)" as the remedy. Omit
`allowed_paths` for the agent's default scope. Pre-2.18 binaries `422` the
field. Whatever the scope, its existing folders are named once in the session
context at the start of the first user message, when the session is built, with GAIA's documents folder first; a folder
added to a retained session later is usable but not named. A caller that omits
the field, like the TUI, gets the default scope (the user's home folder) named.

`working_directory` (contract ≥ 2.24) is the absolute chat workspace used as the
base for relative file paths. It is separate from `allowed_paths`: the latter is
an access allowlist, while this field determines where a bare `notes.txt` lands.
New and retained sessions use it for relative reads, writes, edits and approval
prompts, so the path shown to the user matches the file that is actually changed.
A relative or empty value is a `422`; send it only when `/version` reports 2.24 or
later.

`memory` (contract ≥ 2.18) is `"on"`, `"private"` (a private chat) or `"off"`
(memory turned off in the caller's settings). Under `"private"` or `"off"` the
turn saves nothing to memory, including the errors and lessons the agent saves
on its own. A retained session keeps the last value, so send it every turn;
omit it to leave memory as the agent has it. `"on"` never turns memory on when
the agent has none (no store, or `GAIA_MEMORY_DISABLED=1`). Pre-2.18 binaries
`422` the field.

`internet_off` (contract ≥ 2.23) is `true` when the caller's chat has the
Internet switched off and `false` when it is on. With `true` the turn refuses
web search and page fetches, the browser, connector (MCP) and Agent Hub
tools, mailbox reads, drafts and sends, calendar access, and any call or shell command that contacts a host other than the agent's own machine, and
the refusal tells the model the internet is off for this chat. A retained
session keeps the last value, so send it every turn; omit it to leave the
agent as it is. Pre-2.23 binaries `422` the field, so a caller whose chat has
the internet off should check `/version` and refuse the turn on an older
binary rather than answer it online, and cancel an older binary's running
turn when the switch goes off.

`internet_off` is read when a turn starts. To change it for a turn already
running, `POST /v1/gaia/sessions/{session_id}/internet` with
`{ "internet_off": true }` (or `false`): the session's next tool call follows
it, and so do later turns until a `/query` sends another value. An unknown
session is a **404** rather than a new one.

Send it only once `/query` has answered. The response starts after the turn's
own `internet_off` is applied, so a switch posted earlier is replaced by the
body's value, and on a session's first turn it is a **404** because the
session does not exist yet. A caller whose user can flip the switch while a
turn starts re-reads it when `/query` answers and posts it if it changed.

`reply_style` (contract ≥ 2.36) is `"voice"` for a turn that will be spoken
aloud, else `"text"` (the default). A voice turn adds a note to that turn's
user message, not the system prompt, so the cached prompt for typed turns is
unchanged. The note asks for one short status line before each tool call and
for the final answer to open with `<spoken>…</spoken>`: one or two plain
sentences, at most 40 words, with no markdown, paths, URLs or code. The caller
strips the tags; a voice answer that arrives without them is a format slip to
report, not an error. The value applies to that turn only: omitting it on a
retained session's next turn means `"text"`. Pre-2.36 binaries `422` the field.

`workspace_folders` (contract ≥ 2.35) is the chat's workspace: absolute folders
turn workspace access on for them before the turn runs, so its first gated tool
is already covered, and `[]` turns it off. File edits in the folders run unasked
(a file that runs code on its own still asks), and so do shell commands that
start there, inside an OS sandbox (bubblewrap, Linux) with no network that
can read the PC but write only the folders, the agent's scratch folder and a
private `/tmp`, and in the folders nothing that runs code on its own (hidden
files and folders, git's hooks and config, `PATH` folders: what a command
creates there is set aside into GAIA's home when it exits, and what can't be
checked or set aside makes the result an error naming it), with GAIA's data,
credential files and folders, the session sockets and the PC's service sockets
(`/run` is emptied) hidden. A command that
names a path outside the folders, installs into the system, pushes, reaches the
local network or needs the internet (`pip install`, `git fetch`, `curl`) still
asks, as do Python and every other gated tool; deletes stay refused. Without bubblewrap, and on Windows and macOS, the commands ask.
It needs `session_id`, and the caller-auth token to turn on; a home folder or a
drive root is a `422`. A retained session keeps the last value; to reach a turn
already running, `POST /v1/gaia/sessions/{session_id}/workspace`. Pre-2.35
binaries `422` the field.

`changes_turn_id` (contract ≥ 2.19) asks the agent to record the turn's file
changes for undo. Before a tool writes, edits, creates or deletes a file, the
agent saves a copy of it under `<GAIA home>/snapshots/<session_id>/<changes_turn_id>/`,
the store the Agent UI's Changes view, Outputs and Undo read. The recording is
complete before the terminal `final` or `error` event is sent, even while the
agent finishes post-answer work, so a caller may read or restore it as soon as
the stream ends. It needs `session_id` (`422` without one) and must look like
`file_snapshots.new_turn_id()` makes it — 14 digits of local time, a hyphen and
8 hex digits — so a session's turns sort in the order they ran; anything else
is a `422`. Work the agent cannot copy, such as a shell command, is noted in
the turn as untracked. Omit the field to record nothing. Pre-2.19 binaries
`422` it.

`surface` (contract ≥ 2.20) is the front-end the turn comes from: `"agent_ui"`,
`"tui"` or `"cli"`. With `"agent_ui"` the agent points recurring requests at the
Agent UI's **Scheduled tasks** page instead of saying it cannot schedule; that
instruction travels with the session's first user message, so every `surface`
shares one system prompt and one cached read of it. It is
read when a session is built and kept for that session. It also picks where a
model-provider error tells the user to fix it: each front-end gets its own
settings screen, and a headless caller, which omits it, is pointed at the model
server the GAIA host uses (`LEMONADE_BASE_URL`). A failed model request also
names the `host:port` it went through; on a base URL the user set, a local
model's failure reads "the model server at `host:port`", not "Lemonade on this
machine". Pre-2.20 binaries `422` the field and word every such error for the
TUI. With `"cli"`, a gated tool on a run nobody can answer is denied and the
run goes on. If a tool call succeeds after the last denial, `final` keeps the
answer and ends it with a note naming the skipped step; otherwise `final` is
`failed: true` with a refusal. Both name the `gaia -p` flag that allows the step
(`--dangerously-skip-permissions`, or `--full-access` for a path outside the
run's scope).

**One-shot run fields** (contract ≥ 2.32) are the `gaia -p` flags, for a
request with no `session_id`; with one they are a `422`, so none of them can
outlive the run or reach a chat. `time_limit` (seconds, ≥ 1) gives the turn a
wall-clock budget: the agent wraps up before it, a stop ends the turn at it,
and a model call still running 5 s later is abandoned; `final.time_limit_reached`
is `true` when the limit stopped the turn. `disallowed_tools` (tool-name globs),
`no_web` and `no_skills` withhold tools for the run and tell the model so, as
the CLI flags do; a
glob that matches no tool is a `400`, and `final.withheld_tools` lists what was
withheld. `skip_permissions` runs confirmation-gated tools without asking, with
the shell guardrails still on and out-of-scope paths still refused;
`full_access` also lifts the guardrails and grants out-of-scope paths. Both need
an authenticated caller (§5.4, a `403` otherwise), apply to this run's handler
only, and are logged. A chat's full access is the session bypass route.
Pre-2.32 binaries `422` the fields. The native harness (`gaiacpp`) reports an
older contract but applies them all, and says so on `/version` as
`capabilities.one_shot_fields`; there `time_limit` stops the turn at the limit
without warning the model first, and a `disallowed_tools` glob that matches no
tool ends the stream with an `error` event of `status` 400, because its tools
are known only once the run starts. So check `/version`, and refuse the run on
a binary that neither speaks 2.32 nor lists the field rather than run it
unrestricted.

`turns` (contract ≥ 2.25) is the conversation so far as the model saw it,
oldest first. Each entry is one earlier turn's `final.model_messages`, which
holds the assistant's tool calls and the tool results, or a user/assistant text
pair for a turn that recorded none. The agent replays the newest whole turns
that fit its context window and says in a `status` event when older ones drop
out. Sent, it replaces `context`, which must then be `[]` (anything else is a
`422`); `turns: []` means no earlier turns, and clears a retained session's
history. A request that sent `turns`, even `[]`, gets `model_messages` on its
`final` so the caller can store it with the reply; a request without `turns`
never does, because the record holds every tool result in full. The record is
sealed as the agent prints the answer, so a run still storing memory when
`final` goes out still carries it, and that turn does not replay as text only.
`performance` is the one part that needs the loop to return, so it is absent
when the run had not finished 15 s after its answer. Pre-2.25 binaries `422`
`turns`.

`turns_complete` (contract ≥ 2.34) says `turns` is the whole chat, first turn first, not a window of it. With chat summaries on and a `session_id`, the agent then folds older turns that no longer fit into one summary instead of dropping them, keeps that summary under the session id for later turns, and says so in a `status` event. Summaries are on by default, in every harness mode; `history_compaction` in `~/.gaia/config.json` turns them off and `GAIA_HISTORY_COMPACTION=on|off` overrides it. Send the flag only with every turn, since a summary only matches a chat sent from its first turn. `DELETE /sessions/{id}` deletes the stored summary too.

A caller that sends `turns` is also streamed a `context_usage` event before the
answer (contract ≥ 2.28):
`{ "type": "context_usage", "window", "used", "turns_in_view", "turns_hidden", ... }`.
It is the same event an in-process turn streams at turn start, so a composer's
context meter fills during a long turn instead of staying blank until `final`.
The counts are the shared estimate; the `final.context` copy that follows is
measured with the loaded model's own tokenizer when it can be.
The same event follows every model call of the turn. When Lemonade counted
that request (its `x_lemonade_context`), `measured` carries the count and
`used` is the server's total, prompt plus reply with any thinking sent back
included, against `window`, the window one request gets on the server (with
parallel requests, its share). The parts stay estimates, fitted to that total,
with `thinking` and `other` (what the estimate cannot itemize) beside them.
`measured.source` says who counted: `"lemonade"`, or `"provider"` when
`gaiacpp` runs an online model, where `used` is the provider's own `usage` and
`window` the one GAIA runs that model at.
Until the next request goes out, every later `context_usage` and
`final.context` shows that count. Without one, every number is the estimate.

While a local model writes, the stream also carries `speed` events, at most
twice a second (contract ≥ 2.33): `{ "type": "speed", "tokens", "ms" }`, the
tokens written after the first over the milliseconds since it. They come only
from a model that streams one token per delta (llama.cpp's GGUF builds), never
from a cloud model, and stop while a tool call's arguments stream. They are not
terminal; the measured speed comes with `final.performance`.

`reasoning` (contract ≥ 2.22), when `true`, streams the model's reasoning as
`reasoning` events, `{ "type": "reasoning", "delta": "…" }`, so a client can
show it apart from `status` lines and from the answer's `token`s. Each delta
keeps its own spacing: join them as they arrive. A model whose chat template
opens the reasoning block sends only its closing `</think>`, so its reasoning
streams as `token`s until that tag arrives; the `reasoning` event that follows
carries `"retracts_answer": true`, and the client drops the `token` text since
the last `tool_call` from the answer. Without the field, reasoning folds into
`status` lines as before. Pre-2.22 binaries `422` it.

A reply can also be taken back without `reasoning`. When GAIA's model server
stops part-way through a reply (or the connection drops), the step is sent
again, and a `status` with `"phase": "answer_restart"` and
`"retracts_answer": true` comes first: the client drops the `token` text
since the last `tool_call` and shows the status `message` in its place. While
the daemon restarts the server, `status` lines carry `"phase":
"model_restart"`. If it is not back within the retries, `final` carries
`failure: "model_server_down"`. A tool's own model calls report the same
restart, and `extract_document_items` sends `"phase": "reading"` before each
page's call ("Reading page 4 of 12…").

An answer the end-of-turn check rewrites is taken back the same way: a
`status` with `"phase": "answer_check"` and `"retracts_answer": true` comes
before the new text or the check's next `tool_call`, and the client drops the
`token` text since the last `tool_call`, so a turn shows one answer. A check
that keeps the answer sends no retraction.

While a shell command runs, a `status` with `"phase": "command_output"`
carries `lines`: the command's last 5 lines that hold something, stdout and
stderr as they arrived, escape sequences dropped, each cut to 200 characters,
and masked as the finished result is. `message` is the last of them. One comes
at most four times a second (twice on the Python agent), only when the lines
change; each replaces the last, and the call's `tool_result` ends them. A
command that prints nothing sends none, and neither does the Python agent on
Windows, whose readers hand over output only at the end.

A warning `status` (`level: "warning"`, for example configured MCP servers
that were dropped or memory that is unavailable) may also carry `key`, a locale
message key, and `params`, its string-valued interpolations, so a client can
show the warning in its own language. A client that doesn't know the key shows
`message`, the English sentence, as before.

```json
{
  "query": "What's in this directory?",
  "run_id": "5b1f6e2a-7c34-4b4d-9b3e-2b6d9a7a1c3e",
  "context": [],
  "session_id": "my-session-1",
  "can_answer_questions": true
}
```

#### `needs_confirmation` arguments

A `needs_confirmation` event carries the gated call in `args`: exactly the
arguments the model sent, each value capped at 64,000 characters with a note
saying how much was cut, and `args_truncated: true` when any was. `summary`
shortens long code, so show `args` when the user should read all of it; a
policy client matches its rules on `args` and should not auto-approve a call
with `args_truncated`. The agent never adds a key to `args`. What it adds to
its own prompt is in `prompt_context`: `working_directory` (where a shell call
runs, when the model's arguments don't say it), `risk_note` (why the
agent's checks don't cover the call, which is then approved once) and
`file_path` (the absolute path a write lands at, when the model gave a relative
one) and `script` (for `execute_python_file`, the file's content as read when
the prompt was built: `{ text, hidden_lines }` with up to 400 lines or 48,000
characters and a count of the lines left out, or `{ unreadable }`, one of
`missing`, `not_text`, `too_large`, `unreadable`). Show `script` to the user:
the path alone does not say what will run. A credential file, or a path no
approval can grant, never reaches a prompt: the call is refused first and the
file is not opened. A file that changes after the
prompt was built is not run; the call returns an error and the agent asks
again. A prompt
the agent raises on its own, such as `allow_path_access`, has the path it asks
about in `args`, or `args.paths` when `gaiacpp` asks about several files at once.
`gaiacpp` asks about new files written in one step outside the folders as one
`write_files` prompt, with every file in `args.files`. Its prompt may also carry
`changes_scope`, a second standing answer given with the decision `always_changes`.

`/health` is liveness only. It says nothing about whether Lemonade is up or a
model is loaded — `/v1/gaia/init` answers that.

`GET /v1/gaia/memory` returns the read-only snapshot behind the TUI's
`/memory` view: `{ "available", "reason", "stats", "contexts", "shown",
"total", "items" }`. `available: false` means the session has no live memory
store (Lemonade down, embedding model not pulled, disabled via env, or turned
off under Settings › Abilities › Features) — `reason`
names why, so an outage never renders as "you have no memories". This is the
daemon-transport counterpart of the stdio `MEMORY_DUMP_QUERY` sentinel; both
paths call the same `build_memory_dump()` and return the identical shape.

`GET /v1/gaia/skills` (contract ≥ 2.17) lists the skills the agent can load:
`{ "skills": [{ "name", "description", "version", "tier", "tools", "path",
"source" }], "invalid": { "<folder>": "<why it failed to parse>" } }`. It reads
the agent's roots — its bundled skills, `~/.gaia/skills`, Claude Code skill
folders — so a host without the Python package (the bundled skills live inside
the binary) can still show them. In a project folder the user has not trusted,
the listing still shows that project's `claude-project` skills and the plugins
its `.claude/settings.json` turns on, but the agent will not load them until the
user runs `gaia trust add <folder>`; a listed skill is not proof it is loadable. `source` names the root a skill
came from: `agent-bundled`, `user`, `claude-project` (contract ≥ 2.26: the
`.claude/skills` of the project the agent works in) or `claude-import` (other
Claude Code skill folders), or `null` for any other root. An agent that predates
`source` omits the field; a host must treat a list where any skill lacks it, or
carries a value the host does not know, as ungrouped and show it flat, never
drop the skill. A skill root that cannot be read is a `500` naming it.

A `tool_result` from a card tool carries `render` (`guide` or `calculator`)
on `/query` and over stdio, with the card in `data`. Those tools come from the
bundled `guides` and `calculators` skills and register as `<skill>/<tool>` when
the skill loads. A failed call carries no `render`, so a client never draws an
invalid card ahead of the model's retry.

The `app_help` tool answers a question about the GAIA app from its guides. On
`/query` with `surface: "agent_ui"` its `tool_result` carries
`render: "app_help"` and `data` of `{ kind: "app_help", items }`, where each
item is `{ setting: <name> }` or `{ open: <name> }`: names of controls and
places the Agent UI draws itself. The card carries no value and no label, and
the agent has no tool that changes an app setting. Any other `surface` gets the
guide text and no card.

`/query` streams the answer as `token` events before its terminal `final`. A
run cancelled mid-answer (`/cancel`, or a dropped connection) ends with an
empty `final` and sends no `token` after the cancel, so a host keeps the text
the `token` events already delivered. Answer text the model produced but the
stream had not yet sent when the cancel landed is discarded with the
half-written tail.

A session on the `hybrid` model id gets `final.route` (contract ≥ 2.29): the
turn's routing decision, with `model` naming the concrete model it ran on. Bill
and label the turn by `route.model`, not by `hybrid`.

`final` and `error` carry `session_created: true` (contract ≥ 2.31) when the
sidecar built a fresh agent for this turn instead of finding a live one: the
session's first turn, a session evicted from the retention table (§5.2), or a
sidecar restart. Whatever the client kept for the old agent, such as files
approved at a prompt, belonged to an agent that no longer exists. Drop only the
client state from before this turn started, never what this turn's own prompts
just granted. The field is absent otherwise, and older binaries never send it.

`final` carries `context` (contract ≥ 2.21): what the next model call holds
if the caller pushes this turn back as history — the same payload the Agent
UI's Context panel shows. `window` is the model's context window in tokens,
`used` the tokens taken, and `system`, `tools`, `documents`, `history` split it
by kind; `categories` lists the panel's rows (their tokens add up to `used`),
`tool_loading` which tools ride every request, and `tokenizer.exact` whether
the counts came from the loaded model's own tokenizer or the shared estimate.
A caller that sends `turns` gets it measured over those turns plus this turn's
`model_messages`, tool results included, so `turns_in_view` and `turns_hidden`
count whole turns; turns the caller left out itself are not in either count.
Turns a stored chat summary stands in for count in `turns_summarized`, not
`turns_hidden`, and the history counts the summary in their place.
A turn that was stopped or ended on a model failure carries no `context`; a
measurement that failed, or did not finish within 15 s, carries
`context_error`, one sentence saying why, and the answer still stands. The
measurement runs over the record sealed at the answer, so a run still storing
memory when `final` goes out still gets one. Older binaries send neither, so
read `context` only when `/version` reports 2.21 or later.

`final` also carries `performance`: the turn's step timings, as
`{ "timing_summary", "conversation" }`. `timing_summary` holds the run's model
and tool seconds and its model call count; `conversation` holds one
`{ "role": "system", "content": { "type": "stats", ... } }` entry per model
call, with that call's token counts and speed. The Agent UI turns it into the
Context panel's "Under the hood" figures. A run that timed nothing
carries none, and older binaries never send it, so read it only when present.
A request without `turns` does not wait for timings: its `final` carries them
only when the loop had already returned.

A `final` with `failed: true` ends a turn that did not do what was asked: a
model call broke, or a confirmation-gated tool was refused on a run nobody can
answer (§8). Its `answer` says what was and wasn't done. When the cause is one a front-end can fix, `failure`
names it. `"model_server_down"` means the local model server took no
connection. Cloud models go through that server too, so the provider was never
reached; the turn fails at once instead of retrying, and its `answer` names the
server, not the provider. Offer to start the server. Older binaries never send
`failure`, so read it only when present.

`"reply_cut"` (from `gaiacpp`) means the reply broke off part-way, for example
because the model server stopped. Its `answer` is the text already written, a
blank line, then a plain sentence saying what happened, so show all of it. A
cloud provider that drops the connection, takes too long to answer or can't be
reached (this PC offline, nothing accepting the connection, a secure connection
that fails) is a `reply_cut` too, even before any text: `answer` is then only
the sentence, which names the provider and what went wrong, quoting the
connection error itself for a network fault it has no plain words for. It is
sent even when the server then answers its health check with an error. If
nothing answers there, `failure` is `"model_server_down"` and `answer` still
keeps the text. Either way `failure_detail` holds the technical reason,
including that health-check error: log it, don't show it.

A one-shot run's `final` carries `time_limit_reached: true` when its
`time_limit` stopped the turn (treat the answer as incomplete), and
`withheld_tools` when `disallowed_tools`, `no_web` or `no_skills` withheld any
(contract ≥ 2.32).

A `surface: "cli"` run nobody can answer denies a gated tool call and goes on.
When a later tool call succeeds, `final` keeps the answer, with a note naming
the skipped step, and `skipped_tools` lists the gated tools that were denied;
show the answer as a result that left those steps undone. When none succeeds,
`final` is `failed: true` with the refusal and has no `skipped_tools`. Older
binaries never send it, so read it only when present.

#### The "not confirmed" note on `final.answer`

When the turn's own tool log shows work that is not confirmed, the agent loop
ends the answer with one plain-English line, for example
`I haven't confirmed this works — the tests didn't pass.` It appears when a
check failed, a check was blocked before it could run, a file was changed and
nothing checked it afterwards, or the answer claims something the tool record
does not support. An answer that itself reports failed tests, and claims no
success, gets no line for them; the turn's `verification` data still records
the failure. It is capped at 200 characters and added at most once per
turn. A turn where every check passed, or nothing needed checking, carries
nothing. It is part of `final.answer` and of the streamed text, so it is also
what you store and replay in the next turn's `context`. A client that wants the
answer without it can drop the line that starts `I haven't confirmed this works`
(the older label `Verification:` is dropped the same way). The agent applies
`strip_verification_scope` from `gaia.agents.base.verification` to its own
history.

### 5.2 `session_id` and agent retention

`POST /v1/gaia/query` accepts an optional `session_id` in the request body.
**Pass it on every call in a conversation, and reuse the same value for the
whole conversation.** Contract ≥ 2.12 resolves `session_id` to a *retained*
agent instead of a throwaway built fresh per call — indexed documents and
`load_skill` state only survive between turns when the same `session_id`
threads them together. A `session_id` must be 1–128 characters from
`A-Z a-z 0-9 . _ -`, not only dots (a UUID works); any other value is a **400**
naming the allowed characters, on `/query`, `/sessions/{session_id}/bypass` and
`/sessions/{session_id}/internet`.
Omitting it is a valid, explicit one-shot: nothing persists past that single
turn, and the agent is not told otherwise.

A retained session rebuilds its agent at the start of its next turn when the
Lemonade Server or the embedder chosen in Settings changed, or an MCP connector
was turned on or off or (de)activated for GAIA, since it was built. The rebuilt
agent keeps the conversation, loaded skills, the internet switch, the memory
mode, granted folders and documents, and the working folder.

Internal explicit deletion follows the same idle-only rule as eviction: it returns
`False` for an absent or busy session and preserves a running agent. Successful
deletion claims the turn lock before removal and closes outside the registry lock.

A skill **captured** in-conversation (the `capture_skill` tool — itself
confirmation-gated, so over `/query` it needs a session that can answer) loads
**instruction-only** until a human runs `gaia skill promote <name>` in a
terminal: `load_skill` injects its body but defers registering any tools it
declares, and reports the deferral in its result. Integrators must not expect
a captured skill's `<skill>/<tool>` names to exist before that promote.

A retained skill stays *loaded* but its body is not necessarily in the prompt
every turn: the agent selects per turn which loaded bodies match the query and
collapses the rest to a one-line menu entry (re-activated by calling
`load_skill` again). `GAIA_DYNAMIC_SKILLS=0` disables the selection;
`GAIA_DYNAMIC_SKILLS_TAU=<float>` overrides its threshold; an embedder outage
disables it for the session and every body renders.

A query that names an installed skill as `/<skill-name>` runs on that skill,
as in Claude Code: the agent loads it exactly as `load_skill` would (same gates,
same refusals) and keeps its body in the prompt for the turn. The command is a
whole word, in any case, at the start of the query or after any whitespace, and
may end in sentence punctuation (`with /pdf.`). Only the first installed skill
named runs. A command that starts the query is cut from it, and the rest is the
request; one later in a sentence stays in the request, which is sent whole.
Host notes in front of the query (one `[…]` line each, then a blank line) are
kept. Anything else, such as `/tmp/notes.txt` or a URL, is sent unchanged. A load that is refused is
reported to the user with its fix, and the request is not attempted. This holds
on `/v1/gaia/query`, over stdio and in `process_query`.

A retained session also carries a **project map** — up to 600 prompt tokens of
directory shape, entry points, installed commands and platform quirks, present
whenever the agent's working directory resolves to a code repository (a VCS
directory or a recognised manifest at its root). `GAIA_PROJECT_ROOT=<path>`
picks the project when the working directory is not it. If that repository has
no code index, the first `search_code_index` starts building one in the
background and reports its progress until it lands;
`GAIA_PROJECT_MAP_AUTO_INDEX=1` builds it in a background thread at task start
instead. The same repository check also
makes `run_shell_command` always-on for the session instead of semantically
selected. Neither affects the wire contract — they change what the agent
knows, what tools it is offered, and what the first turn costs.

A second `/query` for a `session_id` that already has a turn in flight gets
`409 Conflict` — cancel the running turn or wait for it, then retry. Once that
turn has been cancelled, the new `/query` is held until it finishes its
in-flight model call (up to **240 s**) and then runs, instead of getting `409`;
only a cancelled turn that outlasts the wait still gets `409`. A
`/query` that needs a **new** session while every retained slot is busy and
none is idle enough to evict gets `503` with the reason in `detail` — a
temporary, retryable condition, not a bug: wait for a turn to finish (or
close an idle session) and retry. A `/query` that fails before its run starts
because the model server is unavailable (for example GAIA's own server can't
start) also gets `503`, with `detail` worded for the request's `surface`:
what failed and the fix, never the raw connection error. When that fix is to
repair GAIA's setup, retrying the same request fails the same way. A `503`
whose `detail` says there is no model by that name is not retryable either:
pick another model. A
`session_id` can also be evicted from the retention table under an idle
timeout (**4 hours** without a turn) or an LRU cap on concurrent sessions
(**100**) — the two knobs that decide when the `503` above can happen at all
(`session_registry.py`). Eviction is idle-only: a conversation still in use is
never timed out mid-flight. A `/query` that lands on an
evicted id gets a fresh agent (the conversation is not blocked) but the
response stream's first event is a `{"type":"status","status":"warning",...}`
telling the caller that per-turn state — most visibly any loaded skill — did
not survive and should be reloaded. That turn's `final` or `error` also carries
`session_created: true` (§5.1).

A session's MCP servers stop sooner than the session does: once it has gone
**15 minutes** without a turn (`GAIA_MCP_IDLE_SECONDS`, in seconds), the
servers it started are stopped to free their memory. The session, its
conversation and its tools stay, and the next call to one of those tools starts
its server again. Anything a server held only in memory is gone by then.

A second `/query` reusing a `run_id` that is still in flight gets `409` —
`run_id` is caller-minted, so mint a fresh UUID per request; reusing one would
leave the earlier run with no way to be cancelled. A `/query` supplying a `model`
that differs from the one its `session_id` was built with **switches the retained
agent in place** (≥ 2.14), so the conversation and any loaded skills survive the
change; the same machinery the stdio transport's `/model` uses. A switch that
fails — a missing Claude credential, an unknown local model — is a `409` naming
the reason, and leaves the session on its previous model. The session records its
`provider` too: a turn naming a different `provider` switches it the same way,
onto that turn's `model` or, if it names none, the provider's default model. A
`model` from the other provider than the one named (a `claude-*` id with
`"lemonade"`, or a non-Claude id with `"claude"`) is a `400` on a new session and
an existing one alike, before anything is built or switched.

`provider` is optional, and an omitted one is **not** read as `"lemonade"` — it
means "whatever the `model` implies", so a `claude-*` id alone reaches Anthropic
and any other id runs locally. The `400` above therefore fires only when a
request names a `provider` that disagrees with its `model`; there is no pair to
disagree when only one is given. On a retained session, omitting both leaves the
session on the provider it is already using, so an ordinary follow-up turn never
moves a Claude conversation back to Lemonade.

### 5.3 Version gate

`checkVersion()` reads `/version` and compares the **major** of `apiVersion`
against this package's `API_VERSION`. A differing major is a breaking contract
change and raises `VersionMismatchError`. A higher minor with the same major is a
backward-compatible addition and is accepted.

### 5.4 Caller authentication

Loopback binding is not access control: this sidecar exposes shell and file
tools, so an unauthenticated port lets any page the user visits drive it. Three
controls guard it, all in `gaiapy.caller_auth`, which binds this sidecar's
env-var names and exempt paths onto the shared mechanism in
`gaia.sidecar.caller_auth`:

1. **Per-session bearer token.** Every `/v1/gaia/*` request must carry
   `Authorization: Bearer <token>`. The spawning parent supplies it one of two
   ways: `GAIA_GAIA_SIDECAR_TOKEN_FILE` — the path to a `0600`, owner-only file
   holding the token, which is the preferred channel because the secret never
   sits in the environment — or `GAIA_GAIA_SIDECAR_TOKEN`, the token itself, the
   legacy delivery. A request without it is **401**, with a `detail` naming both
   env vars.
2. **Host allowlist.** The `Host` header must be present *and* loopback
   (`127.0.0.1`, `localhost`, `::1`); anything else — including an absent or
   empty header — is **400**. This is what defeats DNS rebinding, where the
   rebound request arrives with `Host: evil.com`, so it fails closed rather
   than letting a caller opt out by omitting the header.
3. **Origin rejection.** A request carrying a non-loopback browser `Origin` is
   **403**. Non-browser clients send no `Origin` and are unaffected.

`/health`, `/version`, and `/v1/gaia/version` are **token-exempt** — they are
the probes a host polls during the attach handshake, before any token is in
play, and none of them exposes user data or accepts work. Host and Origin still
apply to them, so `waitForHealth` and `checkVersion` work against a
token-protected sidecar without knowing the token.

**No token, no start.** If neither env var is set the sidecar refuses to
start, with an error naming both variables and the fix. Every launcher mints a
per-session token: `spawnSidecar` / `startSidecar` (and so `gaia serve`) write
it to a fresh `0600` file passed as `GAIA_GAIA_SIDECAR_TOKEN_FILE`, return it as
`sidecar.authToken` (and the file path as `sidecar.tokenFile`), and remove the
file when the sidecar exits; pass `authToken` to choose the value. The daemon
does the same (`gaia.daemon.sidecars.spec` mirrors both names as plain strings
so core never imports this wheel). A developer running the sidecar by hand can
set `GAIA_SIDECAR_ALLOW_NO_TOKEN=1` (only `1` counts) to start it without a
token; the token check is then off, a loud warning is logged, and Host and
Origin are still enforced. No GAIA launcher sets it.

The OpenAPI document declares the gate: a `bearerAuth` HTTP scheme, and
`security: [{"bearerAuth": []}]` on every gated operation; the token-exempt
probes declare `security: []`.

**Child processes.** The programs the agent starts — shell commands, MCP
servers, CLI installs and sign-ins, native hub agents, media tools, the Lemonade
server — never inherit the sidecar token or GAIA's other internal credentials
(the model-broker token, custody secret and engineering pairing token): their
environment comes from `gaia.env.child_env`, which also drops any name listed
in `GAIA_CHILD_ENV_DENY` (comma or space separated). User credentials such as `GH_TOKEN` pass through unchanged.
From a `.env` in its working directory the sidecar reads only
`ANTHROPIC_API_KEY`, for its own Claude calls; it ignores every other name in
that file and logs one warning listing them. Export other settings in the
launch environment instead. A sidecar run from a source checkout still loads
the `.env` at or above GAIA's install (the repo's `.env`) in full, as before;
the packaged binary has no install `.env`.
`GAIA_NO_DOTENV=1` in the sidecar's launch environment stops it loading `.env`
files; a `.env` file cannot set that switch itself.

**`GAIA_ALLOWED_PATHS` confines a run to the folders you name.** Set it in the
environment the sidecar starts in — absolute folders joined with `;` on
Windows and `:` elsewhere. The scope becomes the overlap with the agent's own scope;
an entry outside it is ignored with a warning and never widens it. Out-of-scope
paths are refused without a prompt in every mode, including full access, for
the file tools. The
scratch directory stays writable. An empty, relative or missing entry stops
the sidecar at startup, before it binds a port. It confines the agent's tools
— every file tool, search, index, and the shell path check outside full access
— not code they run: under full access the shell and Python tools run in any
folder, and a `run_python` script or shell command can always read anything the OS user can
(outside full access, code whose text names a credential folder or file is refused before it runs,
a credential file only when the code reads it,
but code that works a path out while it runs is not caught),
so isolating a run from files it must not see needs a separate OS user,
container or VM.

### 5.5 Other transports

The HTTP server above is the surface this package drives, and everything in
this document describes it. It is not the agent's only transport:
`gaiapy.stdio` runs the same agent over newline-delimited JSON on
stdin/stdout — no port, no token, no discovery file. The terminal UI reaches it
that way when it spawns the agent as a subprocess; an agent **installed** from
the hub, which is what this package delivers, is supervised by the daemon over
the HTTP surface above instead (§6.1).

It emits the identical canonical event vocabulary, but its input channel accepts
a JSON line carrying a `gaia_control` key: a back-channel that answers a
confirmation prompt *while* a turn is in flight, toggles full access or
"accept edits" (file edits inside the starting folder run unasked, except `.py`
and pytest config files while a skill grants `python` or `pytest`; commands still
ask), and stops a turn (`cancel`) without ending the process — so loaded skills,
"always" grants, history and the permission mode survive a cancel. Clearing the
conversation (the `clear_conversation` query or the `clear_history` control) drops
its "always" grants with its history; full access and loaded skills stay. When stdin
closes mid-turn (the host has gone), the running turn is cancelled and saved in
the session history as interrupted: "This answer was interrupted when GAIA
closed." The question is saved when the turn starts, so it survives even if the
host kills the process before the turn ends. Another process sharing the
history file leaves a turn that is still running out of its model view.

Over stdio, a recorded turn is followed by the same `context_usage` event,
measured for the next message, and every model call is followed by one, so
the terminal UI's context meter moves while a turn runs; and a turn that runs a
plan sends it on a `status` as
`plan: {steps, current_step}`. Both are in §10.3 of
`docs/spec/agent-ui-query-sse-contract.md`.

Contract 2.14 gave the HTTP surface the same three capabilities per run and per
session — `/tool_decision`, `/sessions/{id}/bypass` (the route keeps its
original spelling), and `provider: "claude"`. What remains stdio-only is the
*launch* form of those switches: `--full-access` starts a process with gating
already off, `--accept-edits` starts it in accept-edits mode, and `--use-claude` / `--claude-model` pin the backend for the life
of the process (embeddings stay on Lemonade either way).

Sessions a host can list and reopen are stdio-only too: `--history-file` plus
`--session-kind` keeps the session's title, status (`running`, `waiting` on a
permission prompt, `done`, `failed`) and a readable transcript beside the
transcript file. The terminal UI's `/sessions` and `--resume` read it, and
reopen a session in a new process, so it starts with no "always" grants. The
layout is §10.4 of `docs/spec/agent-ui-query-sse-contract.md`.

The stdio TUI also supports Local, Fireworks AI, and AMD LLM Gateway through
Lemonade. `/model` lists downloaded local and discovered cloud chat models,
grouped by provider, with `(default)` beside the configured default model;
`/model <id>` switches the live client while preserving conversation and skills.
A session built on the `hybrid` model id picks a cheap or strong model before
each turn and runs the whole turn on it; once the classifier sent a turn to the
strong model the session stays there until `/clear`. A classifier failure runs
that one turn on the strong model without pinning the session.
After 3 failed classifications in a row the turn prints a warning notice with
the fix. `/model <id>` turns routing off. `process_query`'s result then carries a `route` record (see the
gateway guide's Hybrid model section).
The switch reply is one line naming the model, where it runs, and, for a cloud
model, that messages and anything read from files or memory are sent there.
Cloud IDs (`fireworks.*`, `amd.*`) route through Lemonade without local model
loading. Model-state status events identify the provider and remote inference.

`/skills` is answered by the stdio loop too, never by the model. Bare `/skills`
lists the installed skills. `/skills add <link>` reads a GitHub repository or
folder, an `owner/repo` shorthand, a skills.sh page, or an https `.zip`, and
replies with every `SKILL.md` it holds, each skill's declared permissions in
plain words, its audit result, and a security warning; it adds nothing and
remembers the version it read. `/skills add <link> confirm` adds that version —
a `confirm` with no earlier preview of the link previews instead, a link that
changed since its preview is refused, and each preview covers one add — to
`~/.gaia/skills` at the `experimental` tier and recomposes the prompt so
the session can use them. Skills that ship code are refused unless the line
carries `--allow-code`. Each command ends in exactly one `final` or `error` event.
Bare `/skills`, a successful add and the model-state status ping each carry
`skills: [{name, description}]`, the installed skills the TUI's `/` palette
offers as `/<skill-name>`; an agent without the skill library sends `[]`.
The TUI's `/provider` panel configures credentials directly with local Lemonade;
keys never travel through stdio queries. These controls are not exposed over
`/v1/gaia/query`. Lemonade may independently be configured to route a model
remotely, so a local server URL alone does not establish local inference.

`--full-access` turns off more than the prompt. It also lifts every guardrail
of the shell and Python tools for the session. The shell runs any program, by
name or by full path, `rm`, `rmdir` and `del` included: there is no command
list. The line goes to a shell (`sh`, or `cmd.exe` on Windows), so redirection
(`>`, `>>`, `<`), backgrounding (`&`), substitution (`` ` ``, `$()`), loops,
conditions and several lines all run. No working folder, `cd`, path argument,
link, credential file, package install or address is refused, the shell rate
limit is dropped, and `run_python` / `execute_python_file` run their code
unchecked. A refusal GAIA made by itself is not kept against later calls. What
still holds: a call the user declined stays declined (that exact call for the
rest of the chat, another route to it for that request), calendar
changes and outgoing mail wait for a person, and a program that is not
installed fails with the shell's own error. Without full access those commands
ask the user once, or are refused on a run nobody can answer; a delete is refused
even where a person could answer, so only full access runs it.

That is arbitrary code execution with the user's account.
`POST /v1/gaia/sessions/{id}/bypass` turns the same mode on for an HTTP
session, so guard that route: it is behind the caller-auth token like the rest
of the API, and a sidecar started without a token refuses to turn it on (`403`). A request with no `session_id` has no mode and never gets it, and
the query body cannot ask for it.

Every shell command run under bypass is recorded with its full arguments and its
per-segment breakdown in `~/.gaia/cache/file_audit.log` — skipping the prompt
does not skip the record. Treat that file as sensitive; arguments are verbatim.
The host can toggle full access mid-session over `gaia_control`, and the shell
follows on the very next command.

`--use-claude` is the one with a reach beyond the machine, and it cannot be
turned on for what this package delivers: the terminal UI **refuses** the launch
flag for a daemon-transport agent, with an error saying so, because it pins the
backend for the life of the process and the daemon relay has no such lever.

That is a limit on the *launch flag*, not on the agent. Since contract 2.14 a
caller can ask for Anthropic per request with `/query`'s `provider` field (§5.2),
so local inference is this package's **default**, not a property of the transport
that nobody can change. Anything reaching Anthropic is named by the request that
asked for it.

---

### 5.6 Adding to a turn already running

`POST /v1/gaia/query/{run_id}/followup` with `{ "text": "…" }` hands a live run
something the user typed after it started. Contract ≥ 2.15.

It is not a second turn and not an interrupt. The run keeps going on its
existing SSE stream; the agent folds the text into that turn's context at its
next agent-loop step boundary, labelled as arriving mid-task, and answers it
alongside the work already in progress. A five-minute turn can therefore be
corrected ("actually, only the unread ones") while it is still running, instead
of the correction waiting out the turn it was meant to change.

Two refusals, both loud, because the caller has already taken the message from
the user and owes them a truthful answer about where it went:

| Status | Meaning                                                      |
| ------ | ------------------------------------------------------------ |
| `404`  | No such run in flight — it finished or was cancelled. Send it as a new `/query`. |
| `409`  | The run's agent is not accepting mid-turn input.              |

A turn that has already formed its answer takes one more step to address a
follow-up, so a turn answering in a single step is covered too. The one
exception is a turn already at its step limit: the message stays queued rather
than being consumed into a context no model call will read.

Because `/query` is stateless (§2.4) the host still owns the transcript: record
a delivered follow-up in the `context` you push on the **next** turn, between
that turn's question and its answer, or the conversation loses words the agent
demonstrably saw.

Clients that predate 2.15 get a `404` on the path itself. Probe `/version`
before sending rather than reading a 404 as "the run ended".

### 5.7 Mail

Mail goes through the same `/query` route; there is no mail-specific endpoint
and no separate email sidecar. The agent's eight mail tools are read-only
(list, search, read, thread, folders, waiting-on-you, mailbox state) and need
the Google or Microsoft connector connected and granted to the agent. Drafting
and sending come from the bundled `send-email` skill, whose tools join the
list as `send-email/<tool>` once it loads; each send, and each change to a
saved draft, raises a `needs_confirmation` first. A model on the `compact`
feature tier (Gemma 4 E4B, Qwen3.5 4B and 2B) is offered neither. Setup:
[Email guide](https://amd-gaia.ai/docs/guides/email).

## 6. Process ownership

Two distinct paths, deliberately:

### 6.1 `gaia run` — the normal path

`run` fetches, verifies, installs, and **execs the TUI**. It does not spawn an
agent. The TUI runs `gaiacpp` itself, over stdio. The rest of this section is about
the Python agent.

That is not an omission. The TUI reaches agents through the GAIA daemon's relay
(`/v1/<agent>/*`) and holds only the daemon client token, never a sidecar bearer —
`tui/internal/daemon` states this as an invariant. The TUI start-or-attaches the
daemon under an advisory lock, and the daemon spawns and supervises the sidecar
from its own cache directory (§4). A sidecar spawned here would be a second process the
TUI never talks to, competing for port `8141`.

So `run`'s contribution to the sidecar is putting a **verified** binary where the
daemon looks, and recording the install in `.installed` (§4.1) so the daemon and
the TUI both see it. Daemon and sidecar lifecycle belong to the daemon.

### 6.2 `gaia serve` — the direct path

`serve` fetches the sidecar and spawns it itself, for integrators who want the
REST surface without a daemon or a UI. This path owns the process fully:
port pre-flight → spawn → `waitForHealth` → `checkVersion` → run until
interrupted → tree-kill.

The port is checked **before** the spawn, and a taken port raises
`PortInUseError` without starting anything. That ordering is the guarantee: the
frozen sidecar spends seconds unpacking before it attempts its bind, while an
incumbent answers `/health` in milliseconds — so a post-spawn check alone would
see a healthy port and a still-alive child, and hand back a handle for a server
it does not own. `assertOurs` and the re-probe after a failed health wait remain
as backstops for the narrower window where something binds after the pre-flight.

### 6.3 Tree-kill

The sidecar is a PyInstaller one-file build: it unpacks and spawns a child uvicorn
process that `child.kill()` on the parent does **not** reap, leaving port `8141`
bound. Every teardown kills the whole tree:

- **POSIX** — spawned `detached` so the child leads its own process group;
  `process.kill(-pid, SIGTERM)`, escalating to `SIGKILL` after the timeout.
- **Windows** — `taskkill /PID <pid> /T /F`.

`autoCleanup` (default `true`) also reaps on `exit`, `SIGINT`, `SIGTERM`,
`SIGHUP`, `uncaughtException`, and `unhandledRejection`. A `SIGKILL` of the parent
is the one case no in-process handler can catch.

`startSidecar()` shuts the sidecar down before rethrowing on any failure, so a
failed start never leaks a process.

---

## 7. Exit codes

| Code    | Meaning                                                                 |
| ------- | ----------------------------------------------------------------------- |
| `0`     | Success                                                                 |
| `1`     | A typed failure: `IntegrityError`, `PlatformError`, `HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `PortInUseError`, `SidecarExitedError`, `MalformedResponseError`, `ConfigError`, or an unexpected error; also `serve` on Ctrl+C when the sidecar survives the forced kill (the message names its pid and the kill command) |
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
| `BinaryNotFoundError`  | A binary is absent from disk when spawning                     |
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
`COMPONENTS`, `SCHEMA_MAJOR`, `TUI_ARTIFACT_NAMES`,
`SUPPORTED_SIDECAR_PLATFORMS`, `SUPPORTED_TUI_PLATFORMS`, `SUPPORTED_PLATFORMS`.

**Constants:** `AGENT_ID`, `API_VERSION`, `DEFAULT_HOST`, `DEFAULT_PORT`,
`RESERVED_PORT`, `TOKEN_FILE_ENV_VAR`, `TOKEN_ENV_VAR`.

`resolveSidecarPath` / `resolveTuiPath` re-verify the file's SHA-256 against
`binaries.lock.json` before returning a path that is about to be spawned — the
cache path is predictable, so anything able to write it would otherwise get code
run. That makes them **O(size of the binary)**, not a cheap path join: resolve
once at startup, not per request. Pass `{ verify: false }` for a binary you built
yourself, which no lock describes, and `{ lock }` to reuse an already-loaded lock.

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
