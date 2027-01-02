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
Local inference is the default. If you choose a remote model in the TUI,
the provider receives conversation history. For an HTTP client, omit
`provider` or use `lemonade` or `local`. See the
[sidecar contract](./SPEC.md#51-endpoints).

The terminal UI you get here is the published **`terminal-hub`** component — the
exact same binary a full GAIA install runs as `gaia-cli`, not a separate build. So
however you arrive at the terminal UI, it behaves identically.

## What it actually does

1. **Resolves your platform** — `win32-x64`, `darwin-arm64`, `darwin-x64`,
   `linux-x64` (plus `linux-arm64` / `win32-arm64` for the terminal UI).
   Terminal sessions use the native `gaiacpp` engine. A saved `gaiapy` preference
   is an alias for the same engine.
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
- **On Linux x64**, the optional packaged Python wrapper used by
  `gaia serve --sidecar-dir <dir>` requires glibc 2.34 or newer.
  Check with `ldd --version` before requesting the wrapper.
- The `gaia` Python CLI **0.28.3 or newer** on `PATH` for the daemon the terminal
  UI starts. An earlier core cannot run this agent, so the UI comes up with
  nothing behind it. Install it with
  `curl -fsSL https://amd-gaia.ai/install.sh | sh` (Windows:
  `irm https://amd-gaia.ai/install.ps1 | iex`).

## Supported platforms

On an Intel Mac, chat needs `gaiacpp-darwin-x64`, first built for GAIA 0.28.3.
An npm release pinned to 0.28.2 has no Intel engine. Installing a newer
Python CLI does not change that pin. `npx @amd-gaia/gaia version` lists
the engines this package pins. If yours is missing,
upgrade to a release that includes it or point `GAIA_GAIACPP_PATH` at
a trusted local build. The Python wrapper also requires this engine.

The matrix below applies to releases that pin the 0.28.3 engine or later.

| Platform key   | `gaiacpp` (engine) | Python wrapper | Terminal UI |
| -------------- | :-----------------: | :----------: | :---------: |
| `win32-x64`    |          ✅         |      ✅      |     ✅      |
| `darwin-arm64` |          ✅         |      ✅      |     ✅      |
| `darwin-x64`   |          ✅         |      ✅      |     ✅      |
| `linux-x64`    |          ✅         |      ✅      |     ✅      |
| `linux-arm64`  |          —          |      —       |     ✅      |
| `win32-arm64`  |          —          |      —       |     ✅      |

`npx @amd-gaia/gaia version` prints this matrix, plus the version and source URL of
each binary, for the release you have installed.

## Email

Connect Gmail or Outlook and grant the agent access before asking it to
work with mail. Available tools depend on the connector, model and chat
permissions. Inspect `GET /v1/gaia/sessions/{id}/tools` for the current
session and follow the [email guide](https://amd-gaia.ai/docs/guides/email)
for setup.

## Commands

```
gaia [run] [options] [-- <tui args>]   Fetch + verify the agent and the TUI, then launch the TUI
gaia fetch [options]                   Download + verify only; print JSON and exit
gaia serve [options]                   Serve gaiacpp directly (REST API, no TUI)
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
| `--sidecar-dir <dir>` | Install the Python wrapper here (default `$GAIA_HOME/agents/gaia` or `~/.gaia/agents/gaia`) | `fetch --component sidecar`, `serve` |
| `--cache-dir <dir>`   | Where to cache the terminal UI binary                          | `run`, `fetch` |
| `--force`             | Re-download even when a verified binary is already cached      | `run`, `fetch`, `serve` |
| `--platform <key>`    | Fetch for another platform                                     | `fetch` |
| `--component <name>`  | Fetch only `gaiacpp`, `sidecar` (the Python wrapper) or `tui`    | `fetch` |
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
| Python wrapper    | `~/.gaia/agents/gaia/gaia-agent[.exe]`   |
| Its record      | `~/.gaia/agents/gaia/.installed`         |
| Terminal UI     | `~/.gaia/npm-cache/gaia-<version>/gaia-cli[.exe]` |

With `GAIA_HOME` set (or `GAIA_CONFIG_DIR`, when `GAIA_HOME` isn't), the agent
and its install record go under that folder instead of `~/.gaia`, where the GAIA
CLI and daemon look for them. A leading `~` and variables in the value are
expanded. The terminal UI's cache stays under `~/.gaia`; move it with
`--cache-dir`.

`gaiacpp` goes where `gaia init` and Settings put it, from the same GitHub release,
with the same record, so they all see one install. The fetcher keeps newer
versions and respects `GAIA_GAIACPP_PATH`, stopping with an error if that names
no executable file. It also preserves unrecognized local
builds unless their install record is invalid or disagrees with their hash.
If `flagship_agent` names an agent this package doesn't ship, only the
terminal UI is fetched, and the command says so.

`gaia serve` launches the native sidecar directly. Supplying `--sidecar-dir`
requests the compatibility wrapper and passes it the same verified engine.
Before a new wrapper release, the checkout uses placeholder hashes. Fetching
the wrapper fails until the release job records the actual artifact hashes. The wrapper has its
own cache and `.installed` record for compatibility. `fetchAll()` downloads
the engine, wrapper and terminal UI. Use `fetchForRun()` for the engine
and terminal UI. A cross-platform fetch stages the target binaries separately
from this host's native installation.
this host's native installation.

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
process tree down on Ctrl+C. If the agent stops on its own, `serve` says why and
exits `1`, so a supervisor can restart it. See [`SPEC.md`](./SPEC.md) for the
endpoints.

The native sidecar reports `apiVersion: "2.27"`. Only `GET /health`,
`GET /version` and `GET /v1/gaia/version` are public. Other routes require
a per-launch bearer token. `serve` prints the path to the private token
file and `startSidecar` returns the token as `authToken`. See
[`SPEC.md` section 5.4](./SPEC.md#54-caller-authentication).

## Programmatic use

```ts
import { randomUUID } from "node:crypto";
import { fetchGaiacpp, startSidecar, shutdown } from "@amd-gaia/gaia";

const { binaryPath } = await fetchGaiacpp();
const proc = await startSidecar({ binaryPath });
try {
  const res = await fetch(`${proc.baseUrl}/v1/gaia/query`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      authorization: `Bearer ${proc.authToken}`,
    },
    body: JSON.stringify({
      query: "What makes a rainbow?",
      run_id: randomUUID(),
      can_answer_questions: false,
      context: [],
    }),
  });
  if (!res.ok) throw new Error(`Query failed (${res.status}): ${await res.text()}`);
  console.log(await res.text()); // Read the entire SSE stream before shutdown.
} finally {
  await shutdown(proc);
}
```

For a real client, handle both terminal events. An `error` event or a `final`
with `failed: true` reports a failed turn even when HTTP returned 200. See
[the streaming example](./SKILL.md#7-streaming-a-query).

- **Conversation history** — Use a fresh `run_id` per turn and a stable
  `session_id` per chat. Send an array in `context` on every turn. For full
  history, send `context: []` and the prior `turns` in order, including the
  saved `model_messages`. Use `turns_complete: true` only when the sidecar
  advertises it and you send the complete history.
- **Tools and access** — Send the chat's documents, read scope, working
  directory, memory and internet settings with the turn. `internet_off: true`
  filters recognised online tools and commands. Scripts can still use the
  network. For interactive sessions, set `can_answer_questions: true`
  and handle both `needs_input` and `needs_confirmation`. Return the matching
  `request_id` or `confirm_id`. An unattended turn stops at a tool requiring
  approval.
- **Spoken replies** — Send `reply_style: "voice"` when
  `capabilities.reply_style` is true. The answer opens with a `<spoken>`
  summary to read aloud, and a short status line comes before each tool call.
- **Optional features** — Check `GET /version` before using workspace
  permissions, one-shot options or session cleanup. The
  [request reference](./SPEC.md#query-request-body) lists the meanings
  and constraints of these fields.

For a provider refusal inside a stream, a failed `gaiacpp` turn can include
`final.provider_error` with the model ID and provider status. Keep showing
`final.answer` for the explanation.

Every failure throws a typed error (`IntegrityError`, `PlatformError`,
`HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `ConfigError`) with a message
that names what failed and what to do about it.

## Where the binaries come from

The binaries ship from different places, and `binaries.lock.json` records a
version and a source URL for each:

| Binary        | Published as                              | Built by                         |
| ------------- | ----------------------------------------- | -------------------------------- |
| `gaiacpp`     | the core GAIA release on GitHub, at its version | the core GAIA release        |
| Python wrapper  | the `gaia` agent, at this package's version | this package's release           |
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

Published locks require real hashes. The pre-release checkout can contain
`PENDING-replace-with-real-sha256` for an unpublished wrapper. Fetching
that component fails before the download starts. This leaves native-only
commands usable with their own verified pins. To run a trusted local build,
point `GAIA_GAIACPP_PATH` at it or pass its path to `startSidecar`.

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
