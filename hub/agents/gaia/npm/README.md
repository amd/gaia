# @amd-gaia/gaia

One command gets you a working GAIA:

```bash
npx @amd-gaia/gaia
```

That fetches the two programs GAIA needs — the agent and the terminal UI —
verifies both against a checksum manifest that ships inside this package, and drops
you into the terminal UI. No repo to clone and no build step. The terminal UI does
start the GAIA daemon from the `gaia` Python CLI, so install that first (see
[Requirements](#requirements)).
Local inference is the default. The TUI can explicitly select Fireworks AI or AMD
LLM Gateway through Lemonade; remote chat sends conversation history to that provider. The
terminal UI's *launch* flag `--use-claude`, which would pin the Anthropic API for
the life of the process, is refused for the agent this package installs. That is a
limit on the launch flag, not on the agent: a caller can still ask for Anthropic
per request with `/query`'s `provider` field (contract ≥ 2.14) — see
[`SPEC.md` §5.5](./SPEC.md#55-other-transports).

The terminal UI you get here is the published **`terminal-hub`** component — the
exact same binary a full GAIA install runs as `gaia-cli`, not a separate build. So
however you arrive at the terminal UI, it behaves identically.

## What it actually does

1. **Resolves your platform** — `win32-x64`, `darwin-arm64`, `darwin-x64`,
   `linux-x64` (plus `linux-arm64` / `win32-arm64` for the terminal UI).
   Then it picks the agent GAIA starts there: `gaiacpp`, the native agent, on
   Windows x64, Linux x64 and Apple-silicon macOS; the Python agent on an Intel
   Mac. A `flagship_agent` you saved in `~/.gaia/config.json` wins.
2. **Reads `binaries.lock.json`**, the checksum manifest published with this exact
   package version. It records, per binary, where it comes from and what it must
   hash to.
3. **Downloads and SHA-256 verifies that agent and the terminal UI.** An agent
   that would not run is not downloaded, and a newer `gaiacpp` you already have
   is kept. A hash that does not match is
   a hard failure — the download is deleted and the run stops. There is no
   "continue anyway" path and no unverified fallback.
4. **Launches the terminal UI**, which starts the agent and hands you the chat. Its exit code becomes ours.

## Requirements

- **Node.js 18+** (for the built-in `fetch`).
- **[Lemonade Server](https://amd-gaia.ai/docs/reference/dev)** running locally —
  it hosts the model the agent thinks with. GAIA tells you if it isn't up.
- **On Linux x64, glibc 2.34 or newer** for the Python agent (`gaia serve`, or
  `flagship_agent` set to `gaiapy`) (Ubuntu 22.04,
  Debian 12 and RHEL 9 or later). An older distro cannot start the agent. Check
  with `ldd --version`. Speaker labelling in transcripts also needs the system
  ALSA library (`libasound2`, `libasound2t64` on Ubuntu 24.04+, or `alsa-lib`);
  without it the agent still runs and the error names the package.
- The `gaia` Python CLI **0.28.2 or newer** on `PATH` for the daemon the terminal
  UI starts. An earlier core cannot run this agent, so the UI comes up with
  nothing behind it. Install it with
  `curl -fsSL https://amd-gaia.ai/install.sh | sh` (Windows:
  `irm https://amd-gaia.ai/install.ps1 | iex`).

## Supported platforms

The terminal UI is Go and cross-compiles everywhere. **Neither agent has an arm64
Linux or arm64 Windows build.** On those two platforms `npx @amd-gaia/gaia` stops with an error
naming your platform and the ones that do work — it will not start a UI with no
agent behind it.

| Platform key   | `gaiacpp` (default) | Python agent | Terminal UI |
| -------------- | :-----------------: | :----------: | :---------: |
| `win32-x64`    |          ✅         |      ✅      |     ✅      |
| `darwin-arm64` |          ✅         |      ✅      |     ✅      |
| `darwin-x64`   |          —          | ✅ (default) |     ✅      |
| `linux-x64`    |          ✅         |      ✅      |     ✅      |
| `linux-arm64`  |          —          |      —       |     ✅      |
| `win32-arm64`  |          —          |      —       |     ✅      |

`npx @amd-gaia/gaia version` prints this matrix, plus the version and source URL of
each binary, for the release you have installed.

## Email

The agent reads Gmail or Outlook once you connect the Google or Microsoft
connector and grant it to the agent. Eight **read-only** tools list, search and
open mail, follow a thread, list folders and find the threads waiting on your
reply; the bundled `inbox-triage` skill does the triage judgment on top of them.
The bundled `send-email` skill drafts, replies, forwards and sends, and asks
before anything leaves the mailbox. The agent never archives, labels or deletes
received mail, and every email body is read by the local model. Gemma 4 E4B
(GPU or NPU) and the small Qwen3.5 models are not offered the mail tools; a larger model is. Setup and the
full tool list:
[Email guide](https://amd-gaia.ai/docs/guides/email).

There is no separate email agent: the standalone `@amd-gaia/agent-email` package
was removed, and mail is this agent's job.

## Commands

```
gaia [run] [options] [-- <tui args>]   Fetch + verify the agent and the TUI, then launch the TUI
gaia fetch [options]                   Download + verify only; print JSON and exit
gaia serve [options]                   Run the Python agent sidecar alone (REST API, no TUI)
gaia version                           Print the lock manifest and this host's platform
gaia help                              Show help
```

Anything after a bare `--` goes to the terminal UI untouched:

```bash
npx @amd-gaia/gaia -- --debug
```

Common options:

| Flag                  | Meaning                                                       | Accepted by |
| --------------------- | ------------------------------------------------------------- | ----------- |
| `--base-url <url>`    | Override the download base URL from `binaries.lock.json`. Must be `https:` | `run`, `fetch`, `serve` |
| `--allow-insecure-base-url` | Permit a non-`https` `--base-url` (a trusted local mirror) | `run`, `fetch`, `serve` |
| `--sidecar-dir <dir>` | Where to install the Python agent (default `~/.gaia/agents/gaia`, or `$GAIA_HOME/agents/gaia`). Refused by `run` and `fetch` when the agent is `gaiacpp` | `run`, `fetch`, `serve` |
| `--cache-dir <dir>`   | Where to cache the terminal UI binary                          | `run`, `fetch` |
| `--force`             | Re-download even when a verified binary is already cached      | `run`, `fetch`, `serve` |
| `--platform <key>`    | Fetch for another platform                                     | `fetch` |
| `--component <name>`  | Fetch only `gaiacpp`, `sidecar` (the Python agent) or `tui`    | `fetch` |
| `--port <n>`          | Sidecar bind port (default `8141`)                             | `serve` |

A flag a command does not read, or an option the launcher does not know, is
**refused**, not ignored — `gaia run --port 9000` and `gaia --forse` exit 2
rather than silently doing something else. Arguments intended for the terminal
UI must come after a bare `--`, for example `gaia -- --debug`.

Set `DEBUG=gaia` for download, spawn, and sidecar output on stderr. Diagnostics
never touch stdout, which the terminal UI owns.

## Where things land

| What            | Path                                     |
| --------------- | ---------------------------------------- |
| `gaiacpp`       | `~/.gaia/bin/gaiacpp[.exe]`              |
| Its record      | `~/.gaia/bin/gaiacpp.install.json`       |
| Python agent    | `~/.gaia/agents/gaia/gaia-agent[.exe]`   |
| Its record      | `~/.gaia/agents/gaia/.installed`         |
| Terminal UI     | `~/.gaia/npm-cache/gaia-<version>/gaia-cli[.exe]` |

With `GAIA_HOME` set (or `GAIA_CONFIG_DIR`, when `GAIA_HOME` isn't), the agent
and its install record go under that folder instead of `~/.gaia`, where the GAIA
CLI and daemon look for them. A leading `~` and variables in the value are
expanded. The terminal UI's cache stays under `~/.gaia`; move it with
`--cache-dir`.

`gaiacpp` goes where `gaia init` and Settings put it, from the same GitHub release,
with the same record, so they all see one install. It is replaced only by a newer
version. A copy named by `GAIA_GAIACPP_PATH`, or one that can't say its version, is
left alone. If `flagship_agent` names an agent this package doesn't ship, only the
terminal UI is fetched, and the command says so.

The Python agent goes into the GAIA daemon's own cache directory on purpose: the daemon
is what spawns and supervises it, and it does its own SHA-256 check on the way. By
putting an already-verified binary there we save a second download rather than
racing one.

The `.installed` record next to it is what the daemon and the terminal UI read to
know the agent is installed — without it the UI would run the sidecar as its own
stdio child instead of letting the daemon supervise it. It is rewritten even when
the binary was already cached, so an install left by an earlier version repairs
itself the next time you run. A `--platform` fetch stages a binary for a
*different* machine, so it deliberately leaves no record.

The terminal UI is installed as `gaia-cli`, **never** as `gaia` — a file named
`gaia` in a cache directory would shadow the `gaia` shim npm puts on your `PATH`.

## Ports

| Service       | Port                              |
| ------------- | --------------------------------- |
| Agent sidecar | `8141` on `127.0.0.1`             |
| GAIA daemon   | assigned at start, recorded in `~/.gaia/host/instance.json` |

Port **4001 is reserved repo-wide** and is refused with an error if you pass it.
Both services bind loopback only — this agent speaks for your documents and memory
and has no business on a LAN interface.

## Running the sidecar on its own

`gaia serve` skips the terminal UI and gives you the REST surface directly, for
integrating GAIA into your own app:

```bash
npx @amd-gaia/gaia serve --port 8141
curl http://127.0.0.1:8141/health
```

It waits for `GET /health`, checks the contract version, and tears the whole
process tree down on Ctrl+C. See [`SPEC.md`](./SPEC.md) for the endpoints.

Every `/v1/gaia/*` request needs the per-session bearer token, and the sidecar
refuses to start without one. `serve` and `startSidecar` mint a fresh token for
each start and hand it to the sidecar in a `0600` file; `serve` prints that
file's path, and `startSidecar` returns the token as `authToken`. See
[`SPEC.md` §5.4](./SPEC.md#54-caller-authentication).

## Programmatic use

```ts
import { randomUUID } from "node:crypto";
import { fetchAll, startSidecar, shutdown } from "@amd-gaia/gaia";

const { sidecar } = await fetchAll();               // Python agent + TUI, SHA-256 verified
const proc = await startSidecar({ binaryPath: sidecar.binaryPath });

const sessionId = randomUUID(); // reuse across the whole conversation, see below

const res = await fetch(`${proc.baseUrl}/v1/gaia/query`, {
  method: "POST",
  headers: {
    "content-type": "application/json",
    authorization: `Bearer ${proc.authToken}`,
  },
  body: JSON.stringify({
    query: "summarize my notes",
    run_id: randomUUID(),
    session_id: sessionId,
    context: [],
  }),
});

await shutdown(proc);
```

`/v1/gaia/query` streams Server-Sent Events terminated by exactly one `final` or
`error`. `fetchAll()` also returns the TUI's path if you would rather launch that.

**Want a researched, cited report?** Start the query with `/research`, as in
`"query": "/research the history of RISC-V"`. The agent loads its
`research-report` skill for the turn and answers with a report that links every
claim to a page it fetched. Before the answer is final, every cited link is
checked against the pages the agent opened; any it could not back is listed
under the report. See [`SPEC.md` §5.1](./SPEC.md#query-request-body).

**Reuse the same `session_id` for every turn in a conversation.** It is what
lets a document you had it index, or a skill you had it load, survive to the
next question — drop it (or mint a new one per call) and the agent still
answers, but it forgets everything from the previous turn. An id must be 1–128
characters from `A-Z a-z 0-9 . _ -` (a UUID works); anything else is a 400. See
[`SPEC.md` §5.2](./SPEC.md#52-session_id-and-agent-retention) for the retry
and eviction behavior.

**Attaching files to a conversation? Send them in `documents`** (contract ≥
2.16): the absolute paths, the whole set on every turn, an empty list when none
are left. The agent indexes any it has not read yet before answering (up to 100
documents or 10,000 passages; it loads any other by name when asked about it),
stops searching and can no longer read any you left out, and can read those exact files and nothing
else beside them. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Private chat, or memory off? Send `memory` every turn** (contract ≥ 2.18):
`"private"` or `"off"` stops the turn saving anything to memory, including the
errors and lessons the agent records on its own; omit it and memory stays as the
agent has it. Send `allowed_paths` with the folders your UI shows the chat can
read, so the agent works in the same scope. Send `working_directory` (contract
≥ 2.24) with the absolute chat workspace so bare file names resolve in the same
folder the UI shows; it is separate from the access allowlist. Binaries older
than 2.18 reject `allowed_paths` and older than 2.24 reject `working_directory`,
so probe `/version` first. See
[`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Internet switched off for the chat? Send `internet_off`** (contract ≥
2.23) every turn: `true` refuses web search, page fetches, the browser,
connector and Agent Hub tools, mailbox reads, drafts and sends, calendar access, and commands that contact another host;
`false` allows them.
Omit it and the agent keeps its own setting. Binaries older than 2.23 reject
the field with `422`, so probe `/version` first, do not answer an
internet-off turn on an older one, and cancel its running turn when the switch
goes off. If the user flips the switch while a turn is
running, `POST /v1/gaia/sessions/{session_id}/internet` with
`{"internet_off": true}` so the next tool call follows it rather than the next
turn. Post it only once `/query` has answered: before then the turn's own
`internet_off` replaces it, so re-read the switch at that point and post it if
it changed. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**The chat's folders without asking? Send `workspace_folders`** (contract ≥
2.35) every turn, with a `session_id`: file edits in those folders, and shell
commands that start there, run unasked, the commands inside an OS sandbox
(bubblewrap, Linux) with no network that can write only the folders, and in
them nothing that runs code on its own; everything else still asks. `[]` turns it off. `POST /v1/gaia/sessions/{session_id}/workspace`
reaches a turn already running, and says in `commands_ask` when the sandbox
can't run on this PC. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**A scripted one-shot run? It takes the `gaia -p` flags** (contract ≥ 2.32):
`time_limit`, `disallowed_tools`, `no_web`, `no_skills`, `skip_permissions`
and `full_access`, on a request with no `session_id`. They apply to that run
only and are a `422` beside a `session_id`, so no chat inherits them; the two
permission fields need a caller token. `final` says when the time limit stopped
the turn (`time_limit_reached`) and which tools were withheld
(`withheld_tools`). A `surface: "cli"` run that had a gated step denied but
still reached an answer lists the denied tools in `final.skipped_tools`. The native `gaiacpp` takes them too, though it reports an
older contract: it lists them on `/version` as
`capabilities.one_shot_fields`. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Speaking the reply? Send `reply_style: "voice"`** (contract ≥ 2.36) on that
turn. The agent then writes a short status line before each tool call and opens
its answer with a `<spoken>…</spoken>` summary of at most 40 words, then the
usual detail. Speak the summary, strip the tags before showing the answer, and
treat a missing block as "nothing to say aloud". Send it every turn: a retained
session goes back to `"text"` when the field is omitted. Binaries older than
2.36 reject it with `422`. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Showing what a turn changed, with undo? Send `changes_turn_id`** (contract ≥
2.19) along with `session_id`: the agent copies each file before it writes it,
into the snapshot store under its GAIA home, keyed by the session and that turn
id. The copies are complete before the stream's terminal event, so you can read
and restore them as soon as the stream ends. Omit it and nothing is copied. See
[`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Approving tool calls by policy? Match on `args`.** A `needs_confirmation`
event's `args` are exactly the arguments the model sent for the gated call,
each value capped at 64,000 characters; `args_truncated: true` means one was
cut, so don't auto-approve that call. What the agent adds to its own prompt —
the folder a shell call runs in, a risk note, the full path of a relative
write, the content of a Python file it asks to run — comes in
`prompt_context`, never in `args`. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Serving the turn from the Agent UI? Send `surface: "agent_ui"`** (contract ≥
2.20), and the agent points recurring requests at the **Scheduled tasks** page
instead of saying it cannot schedule. Older binaries reject it with `422`.

**Calling it headless?** From contract 2.20 a failed model request names the
host it went through, and its advice points at the model server the GAIA host
uses (`LEMONADE_BASE_URL`) rather than at the TUI's settings. A front-end with
its own settings screen sends `surface` (`"tui"`, `"agent_ui"` or `"cli"`) to
get its own wording; a headless caller omits it. See
[`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Showing the model's reasoning?** Send `reasoning: true` (contract ≥ 2.22)
and it arrives as `reasoning` events with a `delta`, apart from `status` lines
and the answer. Join the deltas as they come. One with `retracts_answer: true`
means the `token` text since the last tool call was reasoning: drop it from the
answer. Older binaries reject the field with `422`. See [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**A reply can start over.** When GAIA's model server stops part-way through a
reply, the step is retried once the server is back, and a `status` with
`retracts_answer: true` (phase `answer_restart`) comes first: drop the `token`
text since the last tool call and show its `message` instead, so the new reply
never silently replaces the old one. While the server restarts, `status` lines
carry phase `model_restart`, also when it stopped under a tool's own model
calls (a long document extraction, say), which report each page with phase
`reading` ("Reading page 4 of 12…").

**A checked answer replaces the first one.** When GAIA checks its answer at the
end of a turn and writes it again, a `status` with `retracts_answer: true`
(phase `answer_check`) comes before the new text or the check's next tool
call: drop the `token` text since the last tool call, so the turn shows one
answer. A check that keeps the answer sends no retraction.

**A running command shows what it prints.** While a shell command runs, a
`status` with phase `command_output` carries `lines`, its last few lines
(masked like its result), at most four times a second; `message` is the last
one. Each replaces the one before, and the call's `tool_result` ends them. Show
them on the running call's row, not as the live line.

**Showing warnings in the user's language?** A warning `status`
(`level: "warning"`) may carry `key`, a locale message key, and `params`, its
string values. Render the key in your own language and show `message`, the
English sentence, for a key you don't know.

**Showing how full the model's window is?** From contract 2.21 the `final`
event carries `context`: the window size, the tokens the next call will take,
and what takes them (prompt, tools, documents, history). Older binaries leave
it out. It also carries `performance`, the turn's model and tool timings and
each model call's token counts, when the binary sends it. See
[`SPEC.md` §5.1](./SPEC.md#51-endpoints).

**Keeping a multi-turn conversation? Send `turns`, not `context`** (contract ≥
2.25). Send `turns: []` on the first turn so its `final` carries
`model_messages`, store that with the reply, and send them back, oldest first,
so the agent sees the tool calls it made and what they returned.
Text-only `context` loses them, and the agent can't explain its own last turn.
An empty `turns` list clears a retained session's history. Older binaries
reject `turns` with `422`. To have older turns summarized instead of dropped
once the chat outgrows the model's window, send every turn with
`turns_complete: true` and a `session_id` (contract ≥ 2.34). Summaries are
on by default, in every harness mode, and follow `history_compaction` in
`~/.gaia/config.json`; `GAIA_HISTORY_COMPACTION=on|off` overrides it.

An answer ends with one line such as `I haven't confirmed this works — the
tests didn't pass.` when a check failed or was blocked, or a change went
unchecked. It appears only then; a confirmed or purely conversational turn has
no such line, and neither has an answer that itself reports failed tests and
claims no success. It is part of `final.answer`, so show it to the user rather than
trimming it. Details in [`SPEC.md` §5.1](./SPEC.md#51-endpoints).

Every failure throws a typed error (`IntegrityError`, `PlatformError`,
`HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `ConfigError`) with a message
that names what failed and what to do about it.

## Where the binaries come from

The binaries ship from different places, and `binaries.lock.json` records a
version and a source URL for each:

| Binary        | Published as                              | Built by                         |
| ------------- | ----------------------------------------- | -------------------------------- |
| `gaiacpp`     | the core GAIA release on GitHub, at its version | the core GAIA release        |
| Python agent  | the `gaia` agent, at this package's version | this package's release           |
| Terminal UI   | the `terminal-hub` component, at its own version | the core GAIA release       |

The terminal UI is **consumed, not rebuilt**. It is byte-for-byte the `gaia-cli`
binary a core install ships, so there is no second copy that could lag behind or
behave differently — which is the entire reason it is sourced this way. `gaiacpp` is
consumed the same way. Each release of this package pins the newest published
version of both.

## Integrity

`binaries.lock.json` is the single source of truth for what gets downloaded and
what it must hash to. The release pipeline regenerates it from the artifacts
actually being served — the sidecars it just published, and the terminal-hub
and `gaiacpp` artifacts it downloaded and cross-checked against the hashes published
beside them.

A committed release's lock, like this one, always carries real hashes — the
regenerate step in the release pipeline never publishes placeholders, and the
release commits the same lock to `main`. A placeholder such as
`PENDING-replace-with-real-sha256` therefore only appears in a lock edited by
hand, and **a placeholder blocks the fetch outright** — before any network call —
so an unverifiable binary can never be downloaded, let alone executed. If you
need to run against a locally built binary, build it yourself and point the
lifecycle helpers at it directly; the fetcher will not be talked into it.

## Links

- Guide: <https://amd-gaia.ai/docs/guides/gaia>
- Technical reference: [`SPEC.md`](./SPEC.md)
- Eval scorecard: [`SCORECARD.md`](./SCORECARD.md) — the current committed card
  is a harness-validation result for agent 0.1.1 on 11 `gaia_core` scenarios,
  not a product baseline for the full 13-category corpus; the card records its
  exact runner, model, and reproduction recipe
- Changes: [`CHANGELOG.md`](./CHANGELOG.md)
- Issues: <https://github.com/amd/gaia/issues>

MIT licensed. © 2024-2026 Advanced Micro Devices, Inc.

## Developer engineering mode

For GAIA contributors: with developer mode on (the Developer mode switch in either
app, or `--developer-mode`), you can report a problem you hit while using GAIA and
either ask GAIA to fix it in a separate git worktree, or hand a snapshot of it,
which you approve, to your own Claude Code or Codex app. It runs only when the
chat model is DeepSeek on Fireworks. The fix is done by GAIA, or by Claude Code
if you chose it on the Developer screen. The mode is off unless you turn it on, and
ordinary sessions never expose it. See the [usage guide](https://amd-gaia.ai/docs/guides/harness-engineering).
