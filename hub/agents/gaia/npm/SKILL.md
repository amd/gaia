---
name: integrate-gaia
description: Use when integrating the @amd-gaia/gaia npm package — running GAIA's flagship agent, or embedding its local sidecar into a Node, TypeScript, or Electron app. Covers the one-command path, the SHA-256 integrity gate, platform coverage, starting the sidecar, the /v1/gaia/query SSE contract, and the gotchas that will bite you.
---

# Integrating `@amd-gaia/gaia`

The npm launcher installs `gaiacpp` and the terminal UI. The same native
engine serves Node clients, Python callers and GAIA chat. A saved
`flagship_agent: "gaiapy"` resolves to `gaiacpp`.

- For a terminal session, run `npx @amd-gaia/gaia`.
- For an embedded HTTP client, use `fetchGaiacpp()` and `startSidecar()`.
- For a shell-managed HTTP server, run `npx @amd-gaia/gaia serve`.

Local inference is the default. A remote provider receives the conversation.
Web tools send requests to external sites. Honor the user's network and
memory settings on every turn.

This guide is for integrators. To discover skills available inside GAIA,
use the [skills endpoint](#10-skills).

## 1. Install

```bash
npx @amd-gaia/gaia          # no npm install step; needs the gaia Python CLI (see §5)
npm install @amd-gaia/gaia  # when you want the programmatic exports
```

The package is **ESM-only** (`"type": "module"`) and needs **Node 18+** for the
built-in `fetch`. Use `import`, not `require`; from CommonJS use
`await import("@amd-gaia/gaia")`.

## 2. What `npx @amd-gaia/gaia` actually does

1. Resolves the host platform key (`` `${process.platform}-${process.arch}` ``).
2. Reads `binaries.lock.json`, the checksum manifest published with this exact
   package version. Each component records its own hub lane, version, artifact
   name and hash — they do not share a base URL.
3. Resolves the native engine. A saved `gaiapy` is an alias. An unrecognized
   choice produces a notice and a terminal-only fetch.
4. Downloads the engine and terminal UI and checks their SHA-256 hashes
   against the corresponding lock entries. A newer engine stays in place.
5. Installs `gaiacpp` and `gaiacpp.install.json` under `~/.gaia/bin` or the
   configured GAIA home (`GAIA_HOME`, then `GAIA_CONFIG_DIR`). The TUI is
   cached under `~/.gaia/npm-cache/gaia-<version>/`.
6. Launches the TUI, which starts the engine over stdio. The launcher
   propagates the TUI exit code.

`gaia serve` starts the native HTTP server. An explicit `--sidecar-dir`
selects the optional Python wrapper and passes it the same engine path.
`fetchForRun()` installs what a terminal session needs. `fetchAll()` also
fetches the wrapper.

Other commands: `gaia fetch` (download + verify, print JSON, exit),
`gaia serve` (sidecar alone), `gaia version` (per-component version, source URL,
and platform matrix). Unknown or misplaced launcher options are rejected;
anything intended for the TUI goes after a bare `--` and is passed through verbatim.

### Where each binary comes from

| Component | Source                                    | Artifact names            |
| --------- | ----------------------------------------- | ------------------------- |
| `gaiacpp` | GitHub release `v<componentVersion>`      | `gaiacpp-<os>-<arch>[.exe]` |
| `sidecar` | `agents/gaia/<agentVersion>/`             | `gaia-agent-<platformKey>[.exe]` |
| `tui`     | `agents/terminal-hub/<componentVersion>/` | `gaia-<goPlatform>[.exe]` |

Two things follow from that, and both bite if you assume otherwise:

- **The components version independently.** `lock.agentVersion` is this
  package's version; `components.tui.componentVersion` is the terminal-hub release
  it consumes, and `components.gaiacpp.componentVersion` a core GAIA release. They
  will not match `agentVersion`.
- **The TUI's artifact names use `win-x64` / `win-arm64`, not `win32-*`.** Platform
  *keys* stay in Node's namespace (`process.platform` says `win32`); only the
  `filename` crosses over. Never build a TUI URL by interpolating a platform key —
  read `filename` from the lock entry.

## 3. Download integrity

Every downloaded component needs a real hash. The installer verifies the
temporary file before moving it into place. A mismatch raises `IntegrityError`.
A placeholder hash (all zeros or containing `PENDING`) raises `PlatformError`
before downloading that component. A pre-release checkout can have a
placeholder for an unpublished wrapper. Use `fetchGaiacpp()` when the host
only needs the native HTTP API.

A trusted local engine can be selected with `GAIA_GAIACPP_PATH`. Keep that
decision explicit. Never work around a failed checksum by launching the
unverified download.

## 4. Platform coverage

The release targets below are separate from the pins in a particular
checkout. Inspect `npx @amd-gaia/gaia version` for the installed lock.

| Platform key   | `gaiacpp` | Wrapper | TUI |
| -------------- | :-------: | :-----: | :-: |
| `win32-x64`    |    yes    |   yes   | yes |
| `darwin-arm64` |    yes    |   yes   | yes |
| `darwin-x64`   |    yes    |   yes   | yes |
| `linux-x64`    |    yes    |   yes   | yes |
| `linux-arm64`  |  **no**   | **no**  | yes |
| `win32-arm64`  |  **no**   | **no**  | yes |

Intel macOS needs `gaiacpp-darwin-x64`, first built for GAIA 0.28.3. Check
`gaia version` for the engines this package pins. If it is missing, use a release
with that artifact or supply a trusted local build. The wrapper requires a native
engine on every host. Its Linux x64 build requires glibc 2.34 or newer.

## 5. Prerequisites — the `gaia` CLI and a local Lemonade server

The terminal UI starts the GAIA daemon from the **Python `gaia` CLI**, which this
package does not install. It must be on `PATH` and be **0.28.3 or newer**: without
it the daemon never comes up, and an older one starts but cannot run this agent
(see [Gotchas](#gotchas--read-before-debugging)). Install it with
`curl -fsSL https://amd-gaia.ai/install.sh | sh` (Windows:
`irm https://amd-gaia.ai/install.ps1 | iex`).

Run `gaia init` to set up Lemonade and the local model. When embedding a
sidecar, check `GET /v1/gaia/init` with the bearer token. HTTP 200 means
ready. For a 503, display the server's `hint`. A green `GET /health`
only confirms that the HTTP server is listening.

## 6. Start the sidecar

This Node example uses the native API and shuts down the process tree
even if a request fails. Define `ask` from section 7 in the same module.

```ts
import { randomUUID } from "node:crypto";
import { fetchGaiacpp, shutdown, startSidecar, version } from "@amd-gaia/gaia";
import type { Sidecar } from "@amd-gaia/gaia";

const { binaryPath } = await fetchGaiacpp();
const proc = await startSidecar({ binaryPath });
try {
  const info = await version(proc.baseUrl);
  console.log(info.apiVersion, info.capabilities);
  const init = await fetch(`${proc.baseUrl}/v1/gaia/init`, {
    headers: { authorization: `Bearer ${proc.authToken}` },
  });
  if (!init.ok) {
    const details = await init.json() as { hint?: string };
    throw new Error(details.hint ?? `Initialization failed (${init.status})`);
  }
  console.log(await ask(proc, "What makes a rainbow?"));
} finally {
  await shutdown(proc);
}
```

The current native contract reports `apiVersion: "2.27"`. The launcher
checks the major version at startup. Inspect `capabilities` before using
optional features. The sidecar accepts `GET /health`, `GET /version` and
`GET /v1/gaia/version` without a token. For other requests, send
`Authorization: Bearer <token>`. Keep the token out of logs and URLs.

## 7. Streaming a query

This unattended example reads one JSON object per SSE `data:` line.
It ignores keepalive comments and progress, handles UTF-8 and frames
split across network reads, and checks for a terminal failure even
when HTTP succeeded.

```ts
async function ask(proc: Sidecar, query: string): Promise<string> {
  const res = await fetch(`${proc.baseUrl}/v1/gaia/query`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "text/event-stream",
      authorization: `Bearer ${proc.authToken}`,
    },
    body: JSON.stringify({
      query,
      run_id: randomUUID(),
      context: [],
      can_answer_questions: false,
    }),
  });
  if (!res.ok || !res.body) {
    throw new Error(`Query failed (${res.status}): ${await res.text()}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) throw new Error("Stream ended without a terminal event");
      buffer += decoder.decode(value, { stream: true });
      let end: number;
      while ((end = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, end);
        buffer = buffer.slice(end + 1);
        if (!line.startsWith("data:")) continue;
        const event = JSON.parse(line.slice(5));
        if (event.type === "error") throw new Error(event.detail);
        if (event.type === "final") {
          if (event.failed) throw new Error(event.answer || event.failure);
          return event.answer;
        }
      }
    }
  } finally {
    await reader.cancel();
  }
}
```

For interactive clients, render `status`, `token` and tool events as they
arrive and use `final.answer` for the completed reply. Keep reasoning
deltas separate from the answer. See the [event and field reference](./SPEC.md#51-endpoints).

## 8. Interactive questions and approvals

To offer questions and approvals, supply a stable `session_id` and
`can_answer_questions: true`. Keep the SSE stream open while responding.

- For `needs_input`, show the question and options. Send `request_id`
  and `value` to `POST /v1/gaia/query/{run_id}/respond`. Use at most
  8192 UTF-8 bytes of non-sensitive text.
- For `needs_confirmation`, show the complete action, arguments, risk
  and scope. Send the event's `confirm_id` and the user's `decision` to
  `POST /v1/gaia/query/{run_id}/tool_decision`. Offer standing approval
  only for scopes the event explicitly describes. A question cannot
  authorize a tool.
- Reject stale prompts. A 404 indicates an unknown run and 409 a
  conflicting or expired request. Show validation errors on 422.

An unattended turn has no session or sets `can_answer_questions: false`.
It stops at a gated call with a failed `final`. Do not enable full access
as an automatic retry. For a one-shot request, use the supported options
listed in `capabilities.one_shot_fields` and omit `session_id`.

## 9. Files and permissions

Send `documents` with the current absolute attachment paths, `allowed_paths`
with the chat's read scope and `working_directory` with an existing absolute
directory. Keep `internet_off` and `memory` synchronized with the user's
preferences. Treat `internet_off` as a tool filter. Scripts can still use the
network and the selected model still receives messages. Apply mid-turn
changes through the [session endpoints](./SPEC.md#51-endpoints).

When `capabilities.workspace_folders` is true, send `workspace_folders`
with a session to grant eligible edits in the listed project directories.
Send `[]` to revoke. Read `workspace_commands_ask` to explain why commands
still require confirmation on a host without sandbox support. Full access
is a separate permission.

## 10. Skills

Discover installed skills with authenticated `GET /v1/gaia/skills`.
Inspect `GET /v1/gaia/sessions/{id}/tools` to see the chat's actual tools.
Availability can change with the model, connector grants and permissions.
For example, [mail](./README.md#email) requires a connected account.

## 11. History and cleanup

Use a fresh `run_id` for every turn and reuse the same `session_id`
throughout a conversation. UUIDs work for both. Send `context` on every
request. To retain tool calls, use `context: []` with `turns: []` on the
first turn. Append each `final.model_messages` array to `turns` and resend
the ordered transcript on the next turn.

If `capabilities.turns_complete` is true and the client supplies the entire
history, send `turns_complete: true` to allow compaction. Clear stale
grants when `session_created: true` signals a new session. On close, if
`capabilities.end_session` is true, call `DELETE /v1/gaia/sessions/{id}`
once the active turn is finished or cancelled.

## 12. Ports

| Service | Port |
|---|---|
| Agent sidecar | `8141` on `127.0.0.1` |
| GAIA daemon | assigned at start, recorded in `~/.gaia/host/instance.json` |

Port **4001 is reserved repo-wide**: `spawnSidecar` throws a `RangeError` and
`gaia serve --port 4001` exits 2. Both services bind loopback only — this agent
speaks for the user's documents and memory and has no business on a LAN
interface.

## 13. Running in a server or long-lived app

- Call `fetchGaiacpp()` once at startup. Downloads and full-file hashes
  can be expensive. `resolveSidecarPath()` checks the optional wrapper,
  while `resolveTuiPath()` checks the terminal.
- **Spawn once at boot** and hold the `Sidecar` handle for the process lifetime.
  Never per request.
- **Low concurrency.** One local Lemonade model slot, so parallel queries
  serialize. Cap inflight runs.
- **The package does not restart a crashed sidecar.** It reaps one; supervision
  is the daemon's job (or yours). `gaia serve` exits `1` when its sidecar stops
  on its own, so a restart-on-failure policy works.
- **`DEBUG=gaia`** puts download, spawn, and sidecar output on **stderr**. stdout
  belongs to the TUI once exec'd, and to machine-readable JSON for `fetch` /
  `version` — never write diagnostics there.

Every failure throws a typed error extending `GaiaError`, so
`instanceof GaiaError` catches any of ours: `IntegrityError`, `PlatformError`,
`HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `HttpError`,
`ConfigError` (GAIA's `config.json` can't be read).
There is no silent null.

A provider refusal arrives in the stream itself. When a failed `gaiacpp`
turn includes `final.provider_error`, mark its `model`
unavailable only for `status_code` 404. A 403 may be a content filter. A 429
means wait before retrying. Keep the text in `answer`.

## Gotchas — read before debugging

- **Liveness and readiness differ.** Probe the authenticated `/v1/gaia/init`
  endpoint for model availability. Surface its `hint` on a 503.
- **A protected route returns 401.** Check the per-launch token returned
  by `startSidecar`. For `gaia serve`, use the printed token file path.
- **The query returns 422.** Include `context: []` even with `turns`.
  A one-shot option such as `time_limit` requires omitting `session_id`.
- **The query returns 400.** Use a loopback host and omit `provider`
  or choose `local` or `lemonade`. HTTP does not accept the TUI's provider
  selection commands.
- **An installation reports a missing asset or placeholder.** Inspect
  the installed lock and use a release with verified pins for this host.
- **`gaia run` needs the *Python* `gaia` CLI on `PATH`** — the TUI shells out to
  it to start the daemon. So the TUI doesn't re-invoke our own npm shim, the
  child's `PATH` is rewritten: a directory holding nothing but our shim (an npx
  temp dir) is dropped, and a **shared** bin directory is moved to the end
  instead of removed, so the `python3` / `lemonade-server` / real `gaia` beside
  it stay reachable. If the Python CLI isn't installed anywhere, the daemon never
  comes up. It must also be **0.28.3+**: an older core's daemon starts fine but
  cannot run this agent, which reads as a UI with a dead agent rather than as
  a version problem.
- **The TUI is installed as `gaia-cli`, never `gaia`** — the terminal-hub artifact
  *is* called `gaia-<platform>`, and a file named `gaia` in a cache directory would
  shadow the npm bin shim. The lock's `filename` and `executable` differ for that
  reason. Don't rename it back.
- **The TUI comes from a lane this package doesn't publish.** If a fetch 404s on
  the TUI but not the sidecar, the pinned `terminal-hub` version is the thing to
  check — `gaia version` prints it and its base URL.
- **ESM-only.** `require("@amd-gaia/gaia")` fails; use `import` or dynamic
  `import()`.

## Verify the integration

With `npx @amd-gaia/gaia serve` running, check the two public probes.

```bash
curl -fsS http://127.0.0.1:8141/health
curl -fsS http://127.0.0.1:8141/version
```

Check `status: "ok"`, the native `agentVersion` and the required
`capabilities`. An unauthorized `GET /v1/gaia/init` should return 401.
Then run the examples in sections 6 and 7 after stopping `serve` to free
the port. Confirm a complete answer and that shutdown frees the listener.

For the full wire contract, lock schema, exit codes, and timeout table, see
[`SPEC.md`](./SPEC.md). For the user-facing overview, see [`README.md`](./README.md)
and <https://amd-gaia.ai/docs/guides/gaia>.

## TUI inference providers

The stdio TUI supports `/provider` for Local, Fireworks AI, and AMD LLM Gateway.
Keys are entered in a masked field and sent directly to local Lemonade's runtime
auth API, never as agent queries. `/model` lists supported discovered cloud and
downloaded local models, marking the configured default with `(default)`;
`/model fireworks.gemma-4-31b-it` selects Gemma 4 31B IT
when available. A session started on `hybrid` runs each turn on a cheap or
strong model picked for that turn, until `/model` names one. Cloud chat sends conversation history to the selected provider;
embeddings remain on Lemonade. The status event names the actual provider and
marks remote inference. This is a TUI/stdio capability, not an HTTP query command.

`/skills add <link>` previews the skills behind a GitHub, skills.sh or `.zip` link
with what each skill is allowed to do and a security warning, and
`/skills add <link> confirm` adds exactly what was shown (`--allow-code`
to include skills that ship scripts). Like `/model`, it is a stdio command, not an
HTTP query.

## Developer engineering mode

Available only when developer mode is on (the Developer mode switch, `--developer-mode`
or `GAIA_DEVELOPER_MODE=1`) and the chat model is DeepSeek on Fireworks. If the
engineering tools are missing, ask the user to check Developer mode, the model and
the local prerequisites. Never use shell or personal file tools to bypass that gate.

For a GAIA defect, use `start_gaia_fix` with just the feature and symptom.
Leave `coder` empty unless the user names one. Never repeat personal details,
messages or trace text in tool arguments. Return the fix ID promptly. On
follow-up, use `gaia_fix_status`. An `edited` proposal still needs checks.
Report verification only for `verified`. A `failed_checks` or `failed` result
needs review. Nothing has been applied to the running GAIA. Point the user to
**Settings → Advanced → Developer mode → Self-repair** for review and preview.
Run requested self-tests with `start_gaia_self_test` and check them with
`engineering_status`. Never publish from chat.

For an explicit handoff to a coding app, describe only what happened.

- Context was shared only after the user approved that exact snapshot in the prompt.
  Approval can't be remembered, so each share or append asks again.
- Opening the coding app never creates or submits a task, and for Codex it doesn't
  prefill a prompt either. Never say the context was "posted" or "sent" to Codex.
  Give the user the directory and the prompt to paste.
- Attribute any external app's test or preview claims to that app.
- Revoking stops future reads. It cannot recall data already delivered.

See the [usage guide](https://amd-gaia.ai/docs/guides/harness-engineering).
