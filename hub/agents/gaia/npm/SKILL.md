---
name: integrate-gaia
description: Use when integrating the @amd-gaia/gaia npm package — running GAIA's flagship agent, or embedding its local sidecar into a Node, TypeScript, or Electron app. Covers the one-command path, the SHA-256 integrity gate, platform coverage, starting the sidecar, the /v1/gaia/query SSE contract, and the gotchas that will bite you.
---

# Integrating `@amd-gaia/gaia`

`@amd-gaia/gaia` delivers GAIA's agent and terminal UI. For your own app it gives you
**two binaries** and owns their process lifecycle: the
frozen **agent sidecar** (`gaia-agent`) and the Go **terminal UI** (`gaia-cli`).
It ships no agent logic of its own, and it **builds neither binary at install
time** — both are published artifacts it downloads and verifies. The terminal UI
is the published `terminal-hub` component, the same binary a full GAIA install
runs as `gaia-cli`, so its behaviour cannot differ from that one. By default everything
runs on the local machine against a local model server, and nothing you type or index
leaves it. If you pick a cloud provider (Fireworks AI, the AMD LLM Gateway or Claude
in the terminal UI, or `provider: "claude"` on `/query`), the conversation is sent to
that provider. The web search and page-fetch tools reach the internet with any model:
they send their queries and URLs to the sites they look up.

Two ways in:

- **`npx @amd-gaia/gaia`** — fetch, verify, launch the terminal UI. What a human runs.
- **The programmatic exports** — fetch, spawn the sidecar, drive `POST /v1/gaia/query`
  yourself. What you use when embedding GAIA in an app.

> **This file is NOT one of the agent's own skills.** It is the integration
> playbook: how *you* wire this package into an app. The agent separately loads
> **Agent Skills** into its own prompt at runtime from
> `gaiapy/skills/<name>/SKILL.md`. Same filename, different artifact —
> don't ship this one as an agent skill. See
> [Skills](#10-skills--one-always-on-the-rest-opt-in).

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
3. Picks the agent GAIA starts here: a saved `flagship_agent` in
   `~/.gaia/config.json`, else `gaiacpp` (Windows x64, Linux x64, Apple-silicon
   macOS), else the Python sidecar (Intel Mac). Downloads that agent and the TUI,
   each from its own source, and **SHA-256 verifies each against the lock**.
4. Installs `gaiacpp` into `~/.gaia/bin/` (never over a newer one), or the sidecar
   into `~/.gaia/agents/gaia/`, and the TUI into
   `~/.gaia/npm-cache/gaia-<version>/`. With `GAIA_HOME` set (else
   `GAIA_CONFIG_DIR`), the agent goes into `$GAIA_HOME/bin/` or
   `$GAIA_HOME/agents/gaia/`, where the daemon looks; the TUI cache stays put.
5. Writes `gaiacpp.install.json` beside `gaiacpp`, or `.installed` beside the
   sidecar — the record the daemon and the TUI
   both read to decide the sidecar is installed. Written on a cache hit too, so
   an install staged by an earlier release repairs itself.
6. Execs the TUI, whose exit code becomes ours.

**`gaia serve`, `fetchAll()` and `startSidecar()` always use the Python sidecar**:
it is the one with the REST surface below. Everything from §3 on is about it.

`run` deliberately does **not** spawn an agent. The TUI runs `gaiacpp` itself; it
reaches the Python sidecar through the GAIA daemon's relay and never holds a sidecar token, and the daemon is what
spawns and supervises the sidecar — from exactly the directory step 4 wrote to.
A second sidecar started here would only fight the daemon's own for port 8141. Use
`gaia serve` when you want to own the process.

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

## 3. The integrity gate — it will stop you, by design

The SHA-256 check is this package's security boundary, and there is no flag,
env var, or option that relaxes it.

- Bytes are hashed **in memory and compared before anything is written** to the
  cache path. A mismatch raises `IntegrityError` naming expected vs actual and
  leaves nothing on disk.
- A **placeholder hash blocks the fetch before any network call** — a value
  that is all zeros or contains `PENDING` (case-insensitive) is treated as a
  placeholder. A published package always carries real hashes, so you only meet
  this with a hand-edited lock. You get a `PlatformError`, not a download.
- A cache hit **re-hashes the on-disk file**. A cached binary whose bytes drifted
  is re-downloaded, not reused.

If you need to run against a locally built binary, build it and point
`startSidecar` / `runTui` at it directly. The fetcher will not be talked into it.

## 4. Platform coverage — the agents have gaps

`terminal-hub` publishes the TUI for all six targets. The sidecar is a PyInstaller
freeze built on the platform it targets, and there is **no arm64 Linux and no arm64
Windows sidecar build**.

| Platform key   | `gaiacpp` | Sidecar | TUI |
| -------------- | :-------: | :-----: | :-: |
| `win32-x64`    |    yes    |   yes   | yes |
| `darwin-arm64` |    yes    |   yes   | yes |
| `darwin-x64`   |  **no**   |   yes   | yes |
| `linux-x64`    |    yes    |   yes   | yes |
| `linux-arm64`  |  **no**   | **no**  | yes |
| `win32-arm64`  |  **no**   | **no**  | yes |

The `linux-x64` sidecar needs **glibc 2.34 or newer** (Ubuntu 22.04, Debian 12,
RHEL 9 or later); an older distro fails at launch, so check `ldd --version`
before blaming the package. Speaker labelling also needs the system ALSA library
(`libasound2`, `libasound2t64` on Ubuntu 24.04+, or `alsa-lib`); if a transcript
says it is missing, install that package rather than reinstalling the agent.

Resolving the sidecar on those two keys raises `PlatformError` naming the
platform and the supported set. It is not silently skipped, and the TUI is never
launched with no agent behind it. `npx @amd-gaia/gaia version` prints the matrix
for the version you have.

## 5. Prerequisites — the `gaia` CLI and a local Lemonade server

The terminal UI starts the GAIA daemon from the **Python `gaia` CLI**, which this
package does not install. It must be on `PATH` and be **0.28.2 or newer**: without
it the daemon never comes up, and an older one starts but cannot run this agent
(see [Gotchas](#gotchas--read-before-debugging)). Install it with
`curl -fsSL https://amd-gaia.ai/install.sh | sh` (Windows:
`irm https://amd-gaia.ai/install.ps1 | iex`).

The agent thinks with a model hosted by **Lemonade Server**, which this package
does not install. Required before any query succeeds:

1. Lemonade **2026.44.1 or newer**, running. GAIA's daemon starts and
   supervises one, so `gaia daemon start` is normally all that is needed
   (`gaia init` also installs and starts it on first run). GAIA upgrades its
   own Lemonade when it starts it; a Lemonade you run yourself is refused below
   that version, and the `hint` says so.
2. The machine's default chat model downloaded — run `gaia init`. It picks
   `Qwen4-35B-A3B-GGUF` where a GPU holds it (~42 GB for models,
   weights plus context cache — a 64 GB+ Strix Halo or a 48 GB GPU; needs
   Lemonade 2026.50.3+; `Qwen4-35B-A3B-Loom`, the same model on AMD's Loom
   runtime, is never picked: it is experimental and may crash mid-chat, so it
   is only the user's own choice) and
   `Gemma-4-E4B-it-GGUF` on 24 GB+ PCs and 10–24 GB GPUs, `Qwen3.5-4B-GGUF` on an
   8 GB GPU, and `Qwen3.5-2B-GGUF` on PCs with 16 GB of RAM or less (CPU-only
   included), and records the pick as
   `default_model` in `~/.gaia/config.json`. On 128 GB-class PCs the user may
   switch to the multimodal `user.Qwen3.8-Flash-Next-GGUF` with `gaia config set
   default_model`. `model.id` below names whichever this machine uses.
   `gaia download` takes **no** model argument — naming one makes it exit 2. To
   pull a single model instead, repeat the command `GET /v1/gaia/init` gives
   you: it names the Lemonade client this machine actually has. Do not invent
   one.

Do not guess — ask the sidecar. `GET /v1/gaia/init` is a read-only preflight
(it never pulls or loads) that probes Lemonade, compares its version to the
floor, and checks the model is present:

```bash
curl -s -H "authorization: Bearer $TOKEN" http://127.0.0.1:8141/v1/gaia/init
```

It answers **200** when ready and **503** when not, with the **same body shape
either way** — so branch on `.ready` and render `.hint`, never on the status code
alone:

```jsonc
{
  "ready": false,
  "lemonade": { "reachable": false, "base_url": "…", "version": null,
                "min_version": "2026.44.1", "compatible": null },
  "model":    { "id": "Gemma-4-E4B-it-GGUF", "present": false,
                "loadable": null, "ctx_size": null },
  // The manual fallback ("Otherwise: …") is resolved for the host's Lemonade
  // install (tray app, macOS app, systemd service, or CLI) — render it verbatim.
  "hint": "Local Lemonade Server is not reachable at …. GAIA starts it automatically — run `gaia daemon start` if the background service is not running. Otherwise: Start the Lemonade app from Applications, then retry. Or set LEMONADE_BASE_URL to a running server. See https://amd-gaia.ai/docs/guides/gaia."
}
```

`lemonade.compatible: null` is **indeterminate**, not a pass — the version could
not be parsed. Render it as unknown.

`GET /health` is liveness only. A green `/health` means the REST surface is up;
it says nothing about whether a query will work.

## 6. Start the sidecar

```ts
import { fetchAll, startSidecar, shutdown } from "@amd-gaia/gaia";

// Fetch + SHA-256 verify the Python sidecar and the TUI. Build step, not per request.
const { sidecar, tui } = await fetchAll();

// Spawn -> poll /health -> check the contract apiVersion, in one call.
const proc = await startSidecar({ binaryPath: sidecar.binaryPath });  // port 8141

// ... drive proc.baseUrl ...

await shutdown(proc);   // tree-kill; auto-cleanup also reaps on exit
```

- `fetchAll(opts?)` returns `{ sidecar, tui, lock }`. Each result carries
  `binaryPath`, `platformKey`, `sha256`, `cached`, `url`. For one component use
  `fetchBinary({ component: "sidecar" | "tui", outDir })`.
- `startSidecar` throws if the binary can't start, never becomes healthy
  (`HealthTimeoutError`, 60 s default — a cold one-file build unpacks first), or
  reports an `apiVersion` whose **major** differs from this package's
  (`VersionMismatchError`). On any failure it shuts the sidecar down before
  rethrowing, so a failed start never leaks a process.
- **Tree-kill is not optional.** The frozen sidecar spawns a child uvicorn
  process that `child.kill()` on the parent does not reap, which leaves port 8141
  bound. `shutdown` kills the group (POSIX `SIGTERM` to `-pid`, escalating to
  `SIGKILL`; Windows `taskkill /T /F`). `autoCleanup` (default `true`) also reaps
  on `exit`, `SIGINT`/`SIGTERM`/`SIGHUP`, `uncaughtException`, and
  `unhandledRejection`. A `SIGKILL` of *your* process is the one case nothing
  in-process can catch.
- **Every request needs the caller token.** The sidecar requires
  `Authorization: Bearer <token>` on every `/v1/gaia/*` request and refuses to
  start without a token. Loopback binding is not the boundary: this agent has
  shell and file tools. `startSidecar` mints one per spawn, hands it to the
  sidecar in a `0600` file, and returns it on the handle (pass `authToken` to
  choose the value yourself):

  ```ts
  const proc = await startSidecar({ binaryPath: sidecar.binaryPath });
  const headers = { authorization: `Bearer ${proc.authToken}` };
  ```

  Send that header on every `/v1/gaia/*` call.
  `/health`, `/version`, and `/v1/gaia/version` are exempt, so `startSidecar`'s
  own health-and-version handshake needs no token. **If you did not spawn the
  sidecar** — you are talking to one the GAIA daemon started — the token is the
  daemon's, delivered to the sidecar as `GAIA_GAIA_SIDECAR_TOKEN_FILE` (a `0600`
  file path); read it from there, don't invent one. A 401 whose `detail` names
  both env vars means you sent the wrong token or none.

  The programs the agent starts (shell commands, MCP servers, CLI installs and
  sign-ins, native hub agents, media tools) never inherit this token
  or GAIA's other internal credentials. To withhold your own variables from
  them too, list the names in `GAIA_CHILD_ENV_DENY` (comma or space separated);
  `GAIA_NO_DOTENV=1` stops the sidecar loading `.env` files. From a `.env` in
  its working directory the sidecar reads only `ANTHROPIC_API_KEY`; pass any
  other setting through `env` instead. A sidecar run from a source checkout
  still loads the `.env` at or above GAIA's install (the repo's `.env`) in
  full, as before; the packaged binary has no install `.env`.

Or skip the code entirely and let the CLI own it:

```bash
npx @amd-gaia/gaia serve --port 8141
curl http://127.0.0.1:8141/health
```

## 7. Call `POST /v1/gaia/query`

This is the whole agent surface. There is **no typed query client** in this
package: call it with plain `fetch`. Contract version **2.36**; the stream is
`text/event-stream` terminated by **exactly one** `final` or `error`.

Request body (`extra: "forbid"` — an unknown field is a **422**, not ignored):

| Field | Required | Notes |
|---|---|---|
| `query` | yes | Non-empty. |
| `run_id` | yes | **You mint it**, and it must be a UUID (non-UUID → 422). It is the cancel handle, valid from the instant the request is sent. |
| `context` | yes | Transcript slice, pushed in the body — may be `[]`, never absent. Each item `{ role, content }`; `role` ∈ `user` / `assistant` / `system` / `tool`. If it doesn't fit beside the agent's prompt and tools in the model's window, the agent keeps the newest whole turns that do and says so in a `status` event; one turn bigger than that is kept with its longest messages cut. |
| `session_id` | no | Contract ≥ 2.12. **Pass it.** The agent persists its indexed-document set per session — without it, it forgets a document between the turn that indexed it and the next question. 1–128 characters from `A-Z a-z 0-9 . _ -` (a UUID works); anything else is a **400**. |
| `documents` | no | Contract ≥ 2.16. Absolute paths of the files the user attached to this conversation — send the whole set **every turn**, an empty list when none are left. The agent indexes any it has not read yet before the turn runs, up to 100 documents or 10,000 passages (the rest are granted, named as not loaded in `index_documents`, and load when asked about by name), and stops searching and reading any an earlier turn sent that this one leaves out (a folder the caller granted still covers its files), granting each exact file and not its folder. A relative path is a **422**. A missing file, a folder, or a refused secret is named as not indexed in the turn's `index_documents` step, and the turn still runs. |
| `allowed_paths` | no | Contract ≥ 2.18. Absolute folder or file paths the conversation may read — the scope your UI shows. A new session gets exactly this scope; a retained session adds any entry it lacks and never drops one until the session ends. `GAIA_ALLOWED_PATHS` still narrows it. A relative path is a **422**. Omit it for the agent's default scope. |
| `working_directory` | no | Contract ≥ 2.24. Absolute chat workspace used to resolve relative file paths for reads, writes, edits and approval prompts. It is separate from `allowed_paths`; a relative path is a **422**. Send the same folder the UI shows. |
| `memory` | no | Contract ≥ 2.18. `"on"`, `"private"` or `"off"`. Under `"private"` or `"off"` the turn saves nothing to memory, including errors and lessons the agent saves on its own. A retained session keeps the last value: send it every turn. |
| `internet_off` | no | Contract ≥ 2.23. `true` refuses web search and page fetches, the browser, connector and Agent Hub tools, mailbox and calendar access, and any call or shell command that contacts another host, with a message telling the model the internet is off for this chat; `false` allows them. A retained session keeps the last value: send it every turn. Omit it to leave the agent as it is. To change it mid-turn, `POST /v1/gaia/sessions/{session_id}/internet` with `{"internet_off": true}`; the next tool call follows it, and an unknown session is a **404**. Post it only once `/query` has answered, since the turn's own value replaces an earlier one; re-read the switch then and post it if it changed. |
| `workspace_folders` | no | Contract ≥ 2.35. Needs `session_id`. The chat's folders, absolute, turn workspace access on for them before the turn runs: file edits there, and shell commands that start there, run unasked, the commands inside an OS sandbox (bubblewrap, Linux) that can write only the folders. Everything else still asks, deletes stay refused, and without bubblewrap (or on Windows and macOS) the commands ask. `[]` turns it off; a retained session keeps the last value. Turning it on needs a caller token (**403** without one); a relative path, a home folder or a drive root is a **422**. To reach a turn already running, `POST /v1/gaia/sessions/{session_id}/workspace` (§8). |
| `changes_turn_id` | no | Contract ≥ 2.19. Needs `session_id`. The agent copies each file before changing it, under `<GAIA home>/snapshots/<session_id>/<changes_turn_id>/`, so the turn can be reviewed and undone; the copies are complete before the terminal event. Format: 14 digits of local time, `-`, 8 hex digits (`YYYYmmddHHMMSS-xxxxxxxx`); anything else is a **422**. Omit it to copy nothing. |
| `reply_style` | no | Contract ≥ 2.36. `"voice"` for a turn you will speak: the agent writes a short status line before each tool call and opens its answer with `<spoken>…</spoken>` (at most 40 words, plain words only), then the detail. Strip the tags before showing the answer. Applies to that turn only; omit it for `"text"`. |
| `surface` | no | Contract ≥ 2.20. `"agent_ui"`, `"tui"` or `"cli"` — the front-end the turn comes from. With `"agent_ui"` the agent points recurring requests at the Agent UI's **Scheduled tasks** page. It also picks where a model-provider error tells the user to fix it; omitted (a headless caller), that is the model server the GAIA host uses (`LEMONADE_BASE_URL`). Read when a session is built. |
| `turns` | no | Contract ≥ 2.25. Earlier turns as the model saw them, oldest first: each is that turn's `final.model_messages`, or a `{user, assistant}` text pair for a turn without one. Send it instead of `context` (then `[]`, or the request is a **422**) so the agent sees its own earlier tool calls and their results; send `[]` on the first turn. It keeps the newest whole turns that fit its window. Sent, even as `[]`, it makes `final` carry `model_messages`; `[]` also clears a retained session's history. |
| `turns_complete` | no | Contract ≥ 2.34. `true` says `turns` is the whole chat, first turn first. With chat summaries on (the default; `history_compaction` in `~/.gaia/config.json`, overridden by `GAIA_HISTORY_COMPACTION`) and a `session_id`, the agent folds older turns that no longer fit into a stored summary instead of dropping them. Needs `turns` and `session_id`, else **422**. |
| `reasoning` | no | Contract ≥ 2.22. `true` streams the model's reasoning as `reasoning` events (`{ delta }`), apart from `status` lines and the answer's `token`s. Join the deltas as they come: each keeps its own spacing. A model whose template opens the reasoning block streams it as `token`s first; drop them when the `reasoning` event carries `retracts_answer: true`. Omit it and reasoning folds into `status` lines as before. |
| `can_answer_questions` | no | Set `false` for one-shot / batch runs so the agent resolves ambiguity itself instead of parking on a question nobody can see. |
| `model` | no | Overrides the model id. On a retained `session_id` a different model is **switched in place** (contract ≥ 2.14), keeping the conversation and any loaded skills; a switch that fails is a **409** and leaves the session on its previous model. |
| `provider` | no | `"lemonade"` (the default backend) or `"claude"`, which sends the conversation to Anthropic's API instead of the local server. Anything else is a **400**. When you name it, `model` must agree: under `"claude"` it must be a `claude-*` id, under `"lemonade"` it must not be. A mismatch is a **400**, on a new session or an existing one. Omit it and the `model` decides instead — a `claude-*` id alone reaches Anthropic, any other id runs locally — so there is nothing to mismatch. On a retained `session_id`, naming a different provider switches the session to it in place, onto `model` or, without one, the provider's default model; omitting both leaves the session where it is. |
| `max_steps` | no | ≥ 1. Defaults to **1000** (`FLAGSHIP_MAX_STEPS`); a value here, or `GAIA_AGENT_MAX_STEPS`, still wins. |
| `time_limit`, `disallowed_tools`, `no_web`, `no_skills`, `skip_permissions`, `full_access` | no | Contract ≥ 2.32. The `gaia -p` flags, for a run with **no** `session_id` (with one, a **422**), so they never outlive the run. `time_limit` is seconds (≥ 1); `final.time_limit_reached` says it stopped the turn. `disallowed_tools` (globs), `no_web` and `no_skills` withhold tools; a glob that matches nothing is a **400**, and `final.withheld_tools` lists them. `skip_permissions` runs gated tools without asking; `full_access` also lifts the shell guardrails. Both need a caller token (**403** without one). A chat's full access is the bypass route (§8). The native harness (`gaiacpp`) reports an older contract but applies them, listing them on `/version` as `capabilities.one_shot_fields`; there an unmatched glob ends the stream with an `error` of `status` 400. Check `/version` first: a binary that neither speaks 2.32 nor lists the field would run without it. |

```ts
import { randomUUID } from "node:crypto";

const runId = randomUUID();
const res = await fetch(`${proc.baseUrl}/v1/gaia/query`, {
  method: "POST",
  headers: {
    "content-type": "application/json",
    accept: "text/event-stream",
    authorization: `Bearer ${proc.authToken}`,   // always required — §6
  },
  body: JSON.stringify({
    query: "Summarize the PDFs in ~/Documents/reports",
    run_id: runId,
    context: [],
    session_id: "s1",
    can_answer_questions: false,
  }),
});

const reader = res.body!.getReader();
const dec = new TextDecoder();
let buf = "";
outer: for (;;) {
  const { value, done } = await reader.read();
  if (done) break;
  buf += dec.decode(value, { stream: true });
  let i: number;
  while ((i = buf.indexOf("\n\n")) >= 0) {
    const frame = buf.slice(0, i);
    buf = buf.slice(i + 2);
    const line = frame.split("\n").find((l) => l.startsWith("data: "));
    if (!line) continue;                  // ":" frames are keepalive comments
    const ev = JSON.parse(line.slice(6));
    switch (ev.type) {
      case "status":      console.log(ev.message); break;
      case "token":       process.stdout.write(ev.delta); break;
      case "tool_call":   console.log(`→ ${ev.tool}`, ev.args); break;
      case "tool_result": console.log(`← ${ev.tool}`, ev.data); break;
      case "needs_confirmation": break;   // see §8 — a refusal follows
      case "needs_input": /* answer it — see below */ break;
      case "final":       console.log(ev.answer); break outer;   // terminal
      case "error":       console.error(ev.detail); break outer; // terminal
      default:            console.warn("unsupported event", ev); // future additive type
    }
  }
}
```

The canonical event shapes, as emitted:

| Event | Shape |
|---|---|
| `status` | `{ type, message, level?, phase?, words?, chars?, queue?, lines?, retracts_answer?, key?, params? }` — progress and reasoning narration. `level: "warning"` marks a warning for the user (for example, configured MCP servers that were dropped); show it, don't only put it on the live line. A warning may also carry `key` (a locale message key) and `params` (its string values) so you can show it in the user's language; fall back to `message` for a key you don't know. `phase` (`loading_model`, `downloading_model`, `reading`, `reasoning`, `tool_call`, `model_queue`, `reconnecting`, `model_restart`, `answer_restart`, `answer_check`) names what the model is doing; show it as the live line, not as narration. `model_queue` means the turn is waiting for the model behind another request: it repeats every ~2 s with a `queue` object (`event`, `position`, `queue_length`, `holder`, `holder_model`, `waited_s`), so its steady arrival means queued, not stuck. `reconnecting` is sent once while GAIA's own Lemonade Server restarts; the turn retries when it is back. `model_restart` is the live line while the daemon restarts a server that stopped mid-turn, including under a tool's own model calls. During `extract_document_items`, `reading` names the page ("Reading page 4 of 12…"). `answer_restart` carries `retracts_answer: true`: the reply was cut off and starts over, so drop the `token` text since the last `tool_call` and show `message` in its place. `answer_check` carries it too: the end-of-turn check is rewriting the answer, so drop that text the same way; the turn shows one answer. `command_output` carries `lines`, the running command's last few lines (masked), each one replacing the last until the call's `tool_result`: show them on that call's row, not as the live line |
| `token` | `{ type, delta }` — answer text to append |
| `reasoning` | `{ type, delta, retracts_answer? }` — the model's reasoning, only when the request set `reasoning: true` (contract ≥ 2.22); join the deltas as they come and keep them apart from the answer. `retracts_answer: true` means the `token` text since the last `tool_call` was this reasoning: drop it from the answer |
| `tool_call` | `{ type, tool, args, mcp_server?, mcp_server_label?, mcp_tool? }` — an MCP tool names its connector (`mcp_server_label`, e.g. `"Git"`) and the server's own tool name (`mcp_tool`, e.g. `"git_log"`); label the call with those, not the prefixed `tool` |
| `tool_result` | `{ type, tool, data, render? }` — an MCP tool that returned text carries it in `data.mcp_output` (`{ text, truncated }`); a `search_web` result lists its hits in `data.sources` (`[{ title, url }]`); `render` names the card to draw — `guide` for the bundled `guides` skill's tools, `calculator` for the `calculators` skill's, `app_help` for the `app_help` tool when `surface` is `agent_ui` (names of app controls and places, never values) — and a host without a renderer for a key draws its generic result card |
| `context_usage` | `{ type, window, used, turns_in_view, turns_hidden, measured?, ... }`: the context meter, not terminal. A request that sent `turns` gets it before the answer (contract ≥ 2.28) and after every model call, so the meter fills during a long turn; `final.context` follows with the loaded model's own count. With `measured`, `used` is Lemonade's own count of the latest request against the server's per-request `window`; `measured.source: "provider"` (`gaiacpp` on an online model) means the provider's own count, against the window GAIA runs that model at |
| `speed` | `{ type, tokens, ms }`: how fast a local model is writing, not terminal — `tokens` after the first over `ms` since it, at most twice a second (contract ≥ 2.33). Only llama.cpp's GGUF builds send it, never a cloud model; the measured speed is in `final.performance` |
| `needs_confirmation` | `{ type, run_id, action, summary, confirm_id?, always_scope?, always_label?, risk?, tool_label?, args?, args_truncated?, prompt_context? }` — answer it, or it ends the run; see §8. `summary` shortens long code; `args` is the call itself, exactly the arguments the model sent, each value capped at 64,000 characters (`args_truncated: true` when one was cut — don't auto-approve a call you can't fully see). What GAIA adds to the prompt is in `prompt_context`, never `args`: `working_directory` (where a shell call runs, when the model's arguments don't say), `risk_note` (why GAIA's checks don't cover the call) `file_path` (the absolute path a write lands at, when the model gave a relative one) and `script` (for `execute_python_file`, the file as read when the prompt was built: `{ text, hidden_lines }`, or `{ unreadable }` saying why there is none; show it, and expect an error instead of a run if the file changes before it starts) |
| `needs_input` | `{ type, run_id, request_id, question, options[], allow_free_text, sensitive, respond_url, timeout_seconds? }` |
| `final` | `{ type, answer, usage?, failed?, failure?, failure_detail?, context?, context_error?, performance?, model_messages?, route?, session_created? }` — terminal. `route` (contract ≥ 2.29, `hybrid` sessions only): the turn's routing decision; `route.model` is the model it ran on, so bill and label by it. `failed: true`: the turn did not complete (a model call broke, or a gated tool was refused on a run nobody can answer) and `answer` says what was and wasn't done; show it as an error, not a result. `failure: "model_server_down"`: the local model server took no connection (cloud models go through it too), so offer to start it rather than blaming the cloud provider; older binaries never send `failure`. `failure: "reply_cut"` (gaiacpp): the reply broke off part-way: `answer` is the text already written, a blank line, then a plain sentence saying what happened, so keep it all. A cloud provider that drops the connection, takes too long to answer or can't be reached (this PC offline, nothing accepting the connection, a secure connection that fails) is a `reply_cut` too, even before any text: `answer` is then only the sentence, which names the provider and what went wrong, quoting the connection error itself for a network fault it has no plain words for. It is sent even when the server then answers its health check with an error; only a server nothing answers at gives `model_server_down`, whose `answer` keeps the text the same way. `failure_detail`, sent with both, is the technical reason, including that health-check error: log it, don't show it. `model_messages` (contract ≥ 2.25, only when the request sent `turns`) is the turn as the model saw it; store it with the reply and send it back in `turns`. `context` / `context_error` and `performance` (the turn's step timings) are optional; see SPEC §5.1. `session_created: true` (contract ≥ 2.31): the sidecar built a fresh agent for this turn (eviction, restart, or first use) — drop only client-side state that pre-dates this turn's start, never this turn's own approvals. `skipped_tools` (a `surface: "cli"` run nobody can answer): the gated tools denied on a run that still reached an answer, which names the skipped step; older binaries never send it. A one-shot run's `time_limit_reached` / `withheld_tools` are in the request-field table above |
| `error` | `{ type, detail, status, session_created? }` — terminal, surface `detail` verbatim. `session_created` (contract ≥ 2.31): same meaning as on `final` |

Rules a client must respect:

- **An idle run emits `: keepalive` SSE comments every 10 s.** Skip lines that
  aren't `data:` and reset your read-idle timer on them — a long tool call is not
  a dead stream.
- **Never treat stream close without a terminal event as success.** The server
  guarantees one; a close without one means something broke on your side.
- **Answer `needs_input`, don't restart.** The run is parked on the *same*
  stream. `POST /v1/gaia/query/{run_id}/respond` with
  `{ request_id, value }` and keep reading the existing stream — a fresh
  `/query` POST abandons the paused run. Unknown run → **404**; a `request_id` that
  is no longer pending → **409** (both loud, never a silent drop). Render each
  option's `description`, and mask the input when `sensitive` is set.
- **Cancel with `POST /v1/gaia/query/{run_id}/cancel`.** It returns
  `{ run_id, cancelled }` — an unknown id reports `cancelled: false` with a
  **200**, not a 404, because a cancel racing a normal completion is expected.
  When the cancel stops the turn's attached documents from loading, the reply
  also has `documents_left`: how many were not loaded. Show it, since a stream
  you closed never delivers that step's result.
  Dropping the HTTP connection also cancels the run. A run stopped mid-answer
  ends with an empty `final`, and no `token` follows the cancel, so keep the
  text the `token` events already delivered. Text not yet sent when the
  cancel lands is dropped, not delivered late.
- **Add to a running turn with `POST /v1/gaia/query/{run_id}/followup`**
  (contract ≥ 2.15, body `{ text }`). The run is not interrupted and no second
  turn starts: the agent folds the text in at its next step boundary and
  answers it alongside what it was already doing. Unknown run → **404**, an
  agent that cannot take one → **409**; both are loud, so hold the message
  rather than telling the user it was sent. `/query` is stateless, so put a
  delivered follow-up into the next turn's `context` yourself, between that
  turn's question and its answer.

## 8. Over `/v1/gaia/query`, a gated tool asks — when you can answer

Read this before you design a workflow around it. This section is about the HTTP
surface — the agent's other transport can collect an approval; see SPEC §5.5.

Nineteen of the agent's 108 tools mutate the machine or reach private data, and
need explicit approval before they run. (Gemma 4 E4B, on the GPU or the NPU, gets fewer: it is not
offered the scratchpad, email, send-email, calendar, image-generation or skill-hub
tools, so `install_skill` and `remove_skill` never reach it.) Sixteen sit in the base `TOOLS_REQUIRING_CONFIRMATION` set —
**`write_file`**, **`edit_file`**, **`run_shell_command`**,
**`wait_for_condition`**, which re-runs a shell command until it succeeds,
**`execute_python_file`**, **`run_python`**, **`notify_desktop`**, which spawns
a PowerShell child on Windows to draw the notification, **`install_cli`** /
**`sign_in_cli`**, which install software and sign a CLI in to the user's
account, **`forget_everything`**, which erases all memory except learned skills,
**`take_screenshot`**, **`read_clipboard`** and **`list_windows`**, which read
what is on screen, on the clipboard or in open window titles,
**`write_clipboard`**, which replaces what the user pastes next, **`open_url`**,
which opens the page in the user's own signed-in browser, and
**`search_documentation`**, which runs the Context7 npm package and sends the
query to context7.com (the first five don't ask when the user's own
message plainly requests the action or names the exact address `open_url`
opens, and "always" covers any of the six for the rest of the chat) — and the flagship adds three of its own
(`CONFIRMATION_REQUIRED_TOOLS`): **`install_skill`**, **`capture_skill`**, and
**`remove_skill`**, because installing or capturing a skill writes third-party
content under `~/.gaia/skills` and removing one deletes it.
Some calls of ungated tools ask too: the first `browser_open` in a chat that
would use a saved sign-in for a site, and a `download_file` that would save a
file run later on its own (`conftest.py`, `.envrc`, a git hook, a shell
profile). While a loaded skill grants `python` or `pytest`, "accept edits"
does not cover `.py` or pytest config files. A user message naming the file
or address is the approval; full access never asks. `load_skill` lists the
programs a skill now runs unasked in `command_grants`.
The bundled `send-email` skill's eight tools join the list when the skill loads,
and its manifest marks six `requires_confirmation`: **`send-email/send_now`**,
**`send-email/send_draft`**, **`send-email/reply_to_message`** and
**`send-email/forward_message`**, because mail leaves the mailbox, and
**`send-email/discard_draft`** and **`send-email/update_draft`**, because a
deleted or overwritten draft can't be recovered and may be one the user wrote.
`send-email/create_draft` and `send-email/list_drafts` don't ask. The prompt
carries the sending account and the exact message. The four sending tools are
refused, with nothing sent, wherever no person can answer the prompt, including a
pre-approved run. A failed send returns `sent: false` when it definitely didn't
go, and `sent: "unknown"` when it may have (a dropped connection or a provider
server error): tell the user to check Sent and don't call again unless they ask.
`send-email/forward_message` carries text only, and reports the files it left out
in `attachments_left_out`.
The bundled `calendar` skill's tools join the list when the skill loads, and its
**`calendar/create_calendar_event`**, **`calendar/update_calendar_event`** and
**`calendar/cancel_calendar_event`** ask as well (its manifest marks them
`requires_confirmation`), because they change a real calendar and can email the
people on the event. `update_calendar_event` and `cancel_calendar_event` take
`expected_title`, `expected_start` and `notify_attendees`, and a call whose values
don't match the real event is refused before any approval is asked.
`create_calendar_event` takes `calendar_account`, refused the same way unless it names
the account the event lands on; a change or cancel prompt names that account too. A
time that carries today's UTC offset onto a date past a daylight-saving change is
refused with the offset in force on that date. A calendar change always asks a person, even under
full access or `GAIA_AUTO_APPROVE_TOOLS`, and is refused when nobody can answer. A capture that does
land is additionally **code-inert**: its instructions load, but any
`tools.py`/scripts stay unregistered until a human runs
`gaia skill promote <name>` in a terminal. Everything else — reading,
indexing, querying, web fetching, the other memory tools, and the read-only `check_cli_setup`
— runs without asking. One exception: a web call that would carry private text asks first. Once a request has read your mail, memory, past chats, clipboard, open windows, documents, a connected service or a file outside the chat's folders, a search, page fetch, text typed into a page, or MCP call holding text from that read asks, with a note naming where the text came from. GAIA matches the text itself, also when it is percent-, base64- or hex-encoded or split across several calls, so a search or page that carries none of it never asks. A call your own message asked for ("search the web for…", "open that link", an address you named) and text you typed yourself don't ask, Full access never asks, and an approval covers only that one call. The prompt's `prompt_context.risk_note` names the source; "always" is not offered for it. A write or edit inside the agent's own scratch
folder (`.gaia-scratch` in the chat's own folder when the chat may already use it, else `gaia-scratch-…` under the system temp folder) runs without asking too,
so running a script from it asks every time and carries no `always_scope`. So does a shell command run there or naming a path there, and a script handed a scratch path as an argument.

The eight live-browser tools are gated by a **hook**, not a set, so a name
alone does not tell you whether a call will ask. `browser_login` always asks.
`browser_click` / `browser_type` ask when the call acts inside a session the
run signed in to, or when the target element's label reads irreversible, and
run unasked on the open web. The hook **fails closed**: if the browser cannot
be asked what state it is in, the call is treated as authenticated and prompts.
In GAIA desktop's browser pane the same hook gates the bundled `browser-pane`
skill's tools: they ask before a site not yet approved, a control that may not
be undoable, or starting a dev server (`browser-pane/dev_server`, which runs
code), and **`browser-pane/browser_eval`** is marked `requires_confirmation`
and asks every time.
Design a workflow around the approval path, not around a fixed tool list.

**Contract ≥ 2.14 can answer one.** Send a `session_id` and leave
`can_answer_questions` unset (or `true`). The stream emits `needs_confirmation`
carrying a `confirm_id` and then **stays open** while the agent waits:

```
data: {"type":"needs_confirmation","run_id":"…","action":"run_shell_command","summary":"python -m pytest -q tests/\nCan run any code, with your permissions.","confirm_id":"…","always_scope":"pytest (runs the test code it finds)","risk":"execute"}
```

Answer it on the same run, then keep reading the stream:

```
POST /v1/gaia/query/{run_id}/tool_decision
{ "decision": "allow" | "deny" | "always" | "timeout", "confirm_id": "…" }
```

`summary` is the command or call itself, shown once — your UI supplies the
question. For a shell command it can carry two more lines: `in <folder>` when
the command runs outside the workspace, and one plain sentence on what a `write`
or `execute` command can do. Show it as-is. A CLI a skill would grant (`git
commit`, `python script.py`) with no such skill loaded arrives here as a prompt,
not a refusal. So does a command GAIA's own checks don't cover (`git push`,
`python -c`, a path outside the project): its `summary` is the exact line the
shell will run, unshortened, then `in <folder>`, then a risk sentence, and it
carries no `always_scope` — offer allow-once and deny only. `allow` runs that
line once; the next call asks again. `risk` says what the call does (`read`, `write`, `execute`,
`destructive`); label by it rather than by tool name, since `run_shell_command`
is `pytest` on one call and `rm -rf` on the next. `always` grants the family
named in `always_scope` for the rest of the session (`pytest` covers every
spelling of a test run) — say so in your UI, because it stops asking; no
`always_scope` means don't offer it. `always_label` (when present) says the same
grant in plain words, e.g. `editing notes.md`. Both arrive with any hidden or
reordering character in the name written as `[U+XXXX]`, and joiners, direction marks,
tabs, line breaks and variation selectors too, so show them as sent. If your prompt expires unanswered, send
`timeout`, not `deny`: it still refuses, but the agent tells the user the
request timed out instead of claiming they said no. Unknown run → **404**; a
prompt that is no longer pending → **409**; any other decision → **422**. All loud,
never a silent drop. Send `confirm_id`: without it a late answer resolves
whichever prompt replaced the one it was typed against.

To stop being asked for a whole session:

```
POST /v1/gaia/sessions/{session_id}/bypass
{ "enabled": true }
```

It applies to the very next gated tool, including one in a turn already running,
and an unknown session is a **404** rather than a new one. A malformed
`session_id` is a **400**, same as on `/query`.

**Contract ≥ 2.35 has a narrower mode, workspace access**: the chat's folders
without asking, and nothing beyond them.

```
POST /v1/gaia/sessions/{session_id}/workspace
{ "enabled": true, "folders": ["/home/me/project"] }
→ { session_id, enabled, folders, commands_ask }
```

File edits in the folders run unasked, and so do shell commands that start
there, inside an OS sandbox with no network that can write only the folders,
and in them nothing that runs code on its own (hidden files and folders, git's
hooks and config). A command that needs the internet asks. `commands_ask` is
`unsupported_os`, `not_installed` (no bubblewrap) or `blocked` when the
sandbox can't run on this PC, and then those commands ask as before. Send the
same folders as `/query`'s `workspace_folders` every turn, so a new session's
first tool is covered too; this route reaches a turn already running. An
unknown session is a **404**.

**Contract ≥ 2.26 lists and revokes `always` answers**, so your UI can show the
user what the agent may now do unasked and take it back:

```
GET    /v1/gaia/sessions/{session_id}/grants             → { session_id, grants: [{ key, label }] }
DELETE /v1/gaia/sessions/{session_id}/grants?key=<key>   → the same shape, after revoking
```

`label` is the prompt's `always_scope`; `key` is the handle to revoke it by.
Omit `key` to revoke them all. A revoke applies to the very next gated call,
including one in a turn already running. An unknown session, or a `key` the
session does not hold, is a **404**. Grants live in the session: they end when
it does (evicted, idle, or the sidecar restarts).

**Contract ≥ 2.27 lists a session's tools**, so your UI can show the user what
the agent can do:

```
GET /v1/gaia/sessions/{session_id}/tools   → { session_id, tools: [{ name, description, category }] }
```

It reads the session's own agent, so skills loaded in earlier turns are
included. `category` is a tool-mixin name (`rag`, `file_io`, `shell`, ...),
`mcp`, `skill`, or `agent` for a tool the agent defines itself. An unknown
session is a **404**: send a query on it first.

**Contract ≥ 2.30 ends a session** when your user deletes the conversation, so
its agent stops now instead of when the session idles out (hours later), and
the MCP servers it started stop with it. Left alone, a session's MCP servers
stop after 15 minutes without a turn and start again on the next call to one of
their tools, so don't count on what a server keeps only in memory:

```
DELETE /v1/gaia/sessions/{session_id}   → { session_id, deleted: true }
```

An unknown session is a **404**. One running a turn is a **409**: cancel the
run, then delete again.

**That bypass is full access: it stops the prompts and opens the shell.** It
is the same mode as the stdio transport's `--full-access`. Gated tools run
unasked, `run_shell_command` runs any command (a delete, `git add`, a program
by its full path, redirection, loops), and `run_python` runs its code
unchecked. That is arbitrary code execution with the user's account, so turn it
on only when the person asked for it. A sidecar started without a caller-auth
token refuses to turn it on (**403**). The query body rejects unknown fields, so
a client cannot ask for it there. See SPEC §5.5.

With bypass off, a shell command past the gates (a delete, `git add`) emits
`needs_confirmation` on a run someone can answer (`can_answer_questions` not
`false`, with a `session_id`) and waits for `/tool_decision`.

**A run nobody can answer is still refused.** With `can_answer_questions: false`,
or with no `session_id`, the server emits `needs_confirmation`, follows it
immediately with a terminal `final` saying it stopped before running the action,
and cancels the run. The `final` carries `failed: true`, since the request was
not done, and the `usage` the turn spent before it stopped:

```
data: {"type":"final","failed":true,"usage":{"steps":1,"input_tokens":5120,"tokens":48},"answer":"I stopped before running 'write_file' because it needs your explicit approval, and this streaming surface cannot collect that yet. …"}
```

That is deny-by-default, not an oversight: parking a batch run on a prompt
nobody will ever see reads as a hang. So a one-shot integration cannot run those
nine tools unless it says so up front — pass a `session_id` and answer, send
`skip_permissions: true` (contract ≥ 2.32, a caller token required) to run them
unasked for that one run, as `gaia -p --dangerously-skip-permissions` does, or
perform the mutation from your own code and let the agent do the reading and
reasoning.

With `surface: "cli"` (how `gaia -p` calls it) the run is not cut off at the
prompt: the gated call is denied, the agent goes on, and `final` is judged as an
in-process `gaia -p` judges it. If a tool call succeeds after the last denial,
the answer stands and ends with a note naming the skipped step; otherwise the
`final` carries `failed: true` and a refusal naming the `gaia -p` flag.

## 9. File-access scope

The agent's file, document, and data tools are confined to a set of allowed
paths, and **the default is the user's home directory**. That is the honest scope
for a personal document agent, and it is still a real boundary — system
directories, program files, and other users' homes are refused, with the check
run against the *resolved* path so a symlink out of scope doesn't slip through.
In normal permission mode, a path outside the conversation's supplied scope
requires an approval before it is granted. Full access (the session bypass
route) grants such a path without that separate prompt when the caller can
answer for the session, but it does not override `GAIA_ALLOWED_PATHS`, the
secret- and write-path denylists described below, the refusal of grants that
cover the home folder or a drive root, or GAIA's chat data (`$GAIA_HOME/chat`),
where the file tools open only the files you sent in `documents` or
`allowed_paths`, read-only — never another conversation's.

**Being in scope is not the same as being safe, and two denylists apply inside
it.** Reads refuse secrets — `.env`, `id_rsa`, `credentials.json`, `.netrc`,
`.pem`/`.key`, and everything under `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube` —
even in an allowed directory. Writes additionally refuse anything that executes
on its own: shell startup files, PowerShell profiles and modules, `~/.config/autostart/*`,
systemd user units, `LaunchAgents`, the Windows Startup folder, gaiacpp's settings
folder, and a repo's `.git/` (hooks and config). Both
come back as a structured error naming the file and the reason, so do not plan an
integration around reading a credential file or editing a shell rc — perform
those from your own code.

The agent also gets its own scratch directory for throwaway scripts and
intermediate files. A chat working in a folder it may already use gets
`.gaia-scratch` inside that folder, ignored by git, so running what it wrote
there asks nothing about a path outside the chat; an existing `.gaia-scratch`
GAIA didn't make is left alone. Any other agent gets one under the system temp
dir, the only part of the temp dir it may use. Either is deleted when the
agent closes or its process exits; one left behind by a killed process in a
chat's folder stays until removed by hand. Scratch
directories no run has written to for a day are removed when the next agent
starts.

**To narrow it for a run, set `GAIA_ALLOWED_PATHS`** in the environment the
sidecar starts in — absolute folders joined with `;` on Windows and `:` elsewhere.
The scope becomes the overlap with the default; an entry outside it is ignored
with a warning and never widens it. Out-of-scope paths are refused without a
prompt in every mode, including full access; full access can grant a path outside
the conversation's scope without that extra prompt, but still cannot widen this
environment-level restriction. The scratch directory stays writable. An empty,
relative or missing entry stops the sidecar at startup. It confines the agent's
tools, not code they run: a `run_python` script or shell command can still read
anything the OS user can (code whose text names a credential folder or file is refused before it runs,
a credential file only when the code reads it, but code that works a path out while it runs is not
caught), so isolating a run from files it must not see needs a
separate OS user, container or VM. Embedding `GaiaAgent` lets you pass an explicit
list instead (the variable still narrows it):

```python
from gaiapy.agent import GaiaAgent, GaiaAgentConfig

agent = GaiaAgent(config=GaiaAgentConfig(allowed_paths=["/home/me/Documents"]))
```

## 10. Skills — one always-on, the rest opt-in

The agent is built to host **Agent Skills** (short playbooks loaded into its own
prompt, mid-session through `load_skill`), and its bundled skill directory is
the highest-precedence discovery root. Skills can be grouped into named sets,
but none ship today — see below.

Some bundled skills ship tools as well as a playbook. `guides` and
`calculators` draw recipe, workout, how-to, checklist, itinerary, tip and loan
cards; their tools (`guides/show_recipe`, `calculators/show_loan_calculator`, …)
join the tool list only once the skill loads, so they are not in the 108. So
do the nine `browser-pane` tools, and that skill is offered only in a chat open
in GAIA desktop with the browser pane.

Loaded skills are **not** all resident every turn: each turn the agent embeds
the query against every loaded skill's description and renders only the
matching bodies in full — the rest collapse to a one-line menu entry, and the
model (or the user) re-activates one by calling `load_skill` on it again.
`GAIA_DYNAMIC_SKILLS=0` disables the per-turn selection (every loaded body
renders every turn); `GAIA_DYNAMIC_SKILLS_TAU=<float>` overrides the match
threshold. Manifest `skills:` entries are always-on and never collapse, and a
turn with only always-on skills loaded embeds nothing. If the
embedder is unavailable, selection disables itself for the session and every
body renders — capability is never silently lost to a failed match.

**One skill ships enabled: `gaia-voice`.** It is a manifest `skills:` entry, so
it is always on, always rendered in full, and paid on every LLM call of every
turn — budget for it. It is not a task recipe but the agent's honesty floor: do
not claim work you did not do, do not present empty output as a result, do not
substitute a near-miss and report success. Those failures corrupt an answer
whatever the task is, which is why it cannot live in an opt-in bundle. It
declares no tools, and its body measures 789 tokens (tiktoken `cl100k`).

**`/research` loads `research-report` for you.** A `query` that starts with
`/research` (for example `"/research the EU AI Act timeline"`) is a research
turn: the agent loads `research-report`, keeps its body rendered past the
per-turn selection, and asks for a report that cites a fetched page for every
claim. Its cited links are then checked against the pages it fetched, and any
it could not back are listed under the report. The Agent UI's Research switch
and the TUI's `/research` both send this
form, so a caller gets the same behavior by sending it too. `/research-report`
is the same turn. See
[`SPEC.md`](./SPEC.md#query-request-body) for the exact contract.

**`document-extract` ships bundled but not enabled.** `gaia-voice` routes a
request for every item in a document to it, and it drives
`extract_document_items` and `save_extracted_items` so a long transcript yields
a complete, source-quoted inventory rather than a summary. A skill turns that
inventorying on only by listing `extract_document_items` in `tools_required`;
wording such as "find every call site" in another skill does not. Loading it
registers the tools at once, so `load_skill` never reports them missing; coverage
is enforced only when the request itself names a source document or asks for
every item, and a file the user named as a deliverable is never a source.

**No skill *set* loads.** `gaia-agent.yaml` ships its `skill_sets:` and
`default_skill_set:` blocks **commented out**, because loading several skill bodies into every prompt costs tokens
and no eval has measured that trade for this agent yet. Re-enabling is
uncommenting two blocks; no code change.

So today there is nothing for `GAIA_SKILL_SET` to select — leave it unset; any
value stops the agent at startup (the sidecar exits non-zero before binding its
port). Once a release declares sets, `GAIA_SKILL_SET` is the selection channel
for the packaged sidecar (its CLI accepts only `--host` and `--port`), and an
undeclared name stops startup naming the valid sets rather than falling back to
a default. Beyond
`gaia-voice`, do not design around a skill being on by default.

## 11. The project map — two things it costs you

When the agent's working directory is a code repository, every task starts with
a **project map** in the session context at the start of the first user
message: the root, the directory shape, the
likely entry points, which commands are installed, and the three platform
differences that change command syntax. It exists so the agent stops burning
round trips on "no such file" and "command not found".

Two consequences an integrator needs to plan for:

- **Up to 600 prompt tokens, every turn.** That is the enforced ceiling
  (1.8% of the NPU profile's 32K window), not a typical value — budget it
  alongside `gaia-voice`'s 790.
- **An embedding pass on the first semantic code search.** If the repo has no
  [code index](https://amd-gaia.ai/docs/guides/code-index), the first
  `search_code_index` starts building it in the background. A small repo is
  searched within that call; on a large monorepo the build takes many minutes
  of local embedding, and each search until then reports its progress so the
  agent greps meanwhile. A task that never searches pays nothing.
  `GAIA_PROJECT_MAP_AUTO_INDEX=1` builds it in the background at task start
  instead.

The sidecar's CLI accepts only `--host` and `--port`, so pointing the map at a
specific project means `GAIA_PROJECT_ROOT=/path/to/repo` in its environment, or
`GaiaAgentConfig(project_root=...)` when embedding. A directory that is neither
a VCS checkout nor holds a recognised manifest gets **no map** — that is the
designed answer, not a failure.

The same root check also decides whether the shell rides along: when it
resolves to a repository, `run_shell_command` is offered on every turn instead
of only when semantic selection guesses the request sounds like a shell
request. No repository, no change.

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

- **`fetchAll` / `fetchBinary` are a build step**, not per request — network plus
  a full SHA-256 hash of a large artifact. Run once at install time.
- **`resolveSidecarPath` / `resolveTuiPath` are startup, not per request.** They
  re-hash the binary against `binaries.lock.json` before handing back a path that
  gets spawned, so they cost a full read of a large file. Resolve once and keep
  the path. `{ verify: false }` skips the check for a binary you built yourself.
- **Spawn once at boot** and hold the `Sidecar` handle for the process lifetime.
  Never per request.
- **Low concurrency.** One local Lemonade model slot, so parallel queries
  serialize. Cap inflight runs.
- **The package does not restart a crashed sidecar.** It reaps one; supervision
  is the daemon's job (or yours).
- **`DEBUG=gaia`** puts download, spawn, and sidecar output on **stderr**. stdout
  belongs to the TUI once exec'd, and to machine-readable JSON for `fetch` /
  `version` — never write diagnostics there.

Every failure throws a typed error extending `GaiaError`, so
`instanceof GaiaError` catches any of ours: `IntegrityError`, `PlatformError`,
`HealthTimeoutError`, `VersionMismatchError`, `BinaryNotFoundError`, `HttpError`,
`ConfigError` (GAIA's `config.json` can't be read).
There is no silent null.

## Gotchas — read before debugging

- **Mail needs a connector, and every send asks first.** The agent reads Gmail
  or Outlook through eight read-only tools plus the `inbox-triage` skill once
  the Google or Microsoft connector is connected and granted to it, and drafts
  and sends through the `send-email` skill, which prompts before anything
  leaves the mailbox. It never archives, labels or deletes received mail,
  Gemma 4 E4B is not offered the mail tools, and there is no separate email
  agent to call. See the README's Email section.
- **`/health` green ≠ ready.** It never touches the model server. Use
  `GET /v1/gaia/init` and branch on `.ready`; it returns 503 with a full body and
  a `hint`, not an empty error.
- **A terminal `error` whose `detail` starts "Local Lemonade Server is not
  reachable"** means Lemonade isn't running or isn't reachable — not a bug in
  this package. Start it, or set `LEMONADE_BASE_URL`.
- **`final.answer` can end with "I haven't confirmed this works — …".** The
  agent adds that one line when a check failed or was blocked, or a change was
  never checked. Show it to the user; do not read it as an error, and do not
  strip it from the `context` you replay. A turn that was confirmed, or needed no
  check, has no such line, and neither has an answer that itself reports failed
  tests and claims no success.
- **`needs_confirmation` is followed by a refusal and the run ends.** See §8.
  The nine gated tools are unreachable **over `/query`** — the agent itself can
  run them on a transport that can prompt (SPEC §5.5).
- **A placeholder hash in `binaries.lock.json` blocks the fetch before any
  network call.** Neither a published package nor the lock on `main` carries
  one, so it means the lock was edited by hand — it is not a broken download,
  and there is no override.
- **No `linux-arm64` / `win32-arm64` sidecar.** The TUI has both. A `PlatformError`
  on those hosts is the design, not a missing artifact.
- **A `401` from `/v1/gaia/*` is the caller-auth token, not a bug.** The sidecar
  requires `Authorization: Bearer <token>`; `/health`, `/version`, and
  `/v1/gaia/version` are exempt, which is why a green health check sits happily
  in front of a 401 on `/query`. `startSidecar` returns the token as
  `authToken`; `gaia serve` prints the file holding it (§6).
- **`run_id` must be a UUID**, and unknown fields in the request body are a
  **422** — the model forbids extras. Typos don't get ignored.
- **`gaia run` needs the *Python* `gaia` CLI on `PATH`** — the TUI shells out to
  it to start the daemon. So the TUI doesn't re-invoke our own npm shim, the
  child's `PATH` is rewritten: a directory holding nothing but our shim (an npx
  temp dir) is dropped, and a **shared** bin directory is moved to the end
  instead of removed, so the `python3` / `lemonade-server` / real `gaia` beside
  it stay reachable. If the Python CLI isn't installed anywhere, the daemon never
  comes up. It must also be **0.28.2+**: an older core's daemon starts fine but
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

Green path, in order:

```bash
npx @amd-gaia/gaia version          # per-component version + source URL + matrix
npx @amd-gaia/gaia fetch            # JSON: the agent GAIA starts here + the TUI, with sha256
npx @amd-gaia/gaia serve --port 8141
```

Against a lock that still carries `PENDING-…` hashes, `fetch` is *expected* to
fail with a `PlatformError` before any download — that is the gate working, not a
broken install. Only a published release has real hashes.

Then, in another terminal, with `TOKEN` read from the file `serve` printed:

```bash
TOKEN=$(cat /path/printed/by/serve/launch-secret)
curl -s http://127.0.0.1:8141/health          # {"status":"ok","service":"gaia-agent-gaia","active_runs":0}
curl -s http://127.0.0.1:8141/version         # {"apiVersion":"2.36","agentVersion":"0.3.10"}
curl -s -H "authorization: Bearer $TOKEN"   http://127.0.0.1:8141/v1/gaia/init          # 200 + "ready":true, or 503 + a "hint"
curl -N -X POST http://127.0.0.1:8141/v1/gaia/query \
  -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"query":"What can you do?","run_id":"00000000-0000-4000-8000-000000000001","context":[],"can_answer_questions":false}'
```

A healthy run streams `status` / `token` events and ends with one `final`. If
`/v1/gaia/init` is 503, fix what its `hint` names and retry — the rest of your
integration is fine.

A **401** here and a green `/health` means the token is missing or wrong, and
nothing else (§6).

**A 503 from `/query` itself is a different condition**: every retained
session slot is busy and none is idle enough to evict (SPEC §5.2). Do NOT
loop on `/v1/gaia/init` — it will report ready. Wait for a running turn to
finish (or close an idle session) and retry the same `/query`. A 503 whose
`detail` says the model server or GAIA's AI engine couldn't start is not
a busy slot: show the user that `detail`, which names the fix, instead of
retrying. Neither is a 503 whose `detail` says there is no model by that name:
it never succeeds on retry, so pick another model.

**Three more refusals are yours to avoid**, each naming its fix in `detail`
(SPEC §5.2 has the reasoning):

- **409 — the `run_id` is still in flight.** You mint it, so mint a fresh UUID
  per request; reusing one would leave the earlier run with no way to be
  cancelled.
- **409 — the model switch itself failed** (a missing Claude credential, an
  unknown local model). The session stays on its previous model, so this is a
  failed request rather than a broken session; `detail` names the reason.
- **400 — the `Host` header is absent or empty.** The loopback check fails
  closed, so omitting the header is refused rather than served. Send
  `Host: 127.0.0.1:<port>`; every real HTTP client already does.

**After cancelling a turn, send the next `/query` on that session straight
away.** It is held until the stopped turn's model call returns (up to 240 s),
then runs. A session whose running turn was NOT cancelled still answers `409`.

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
engineering tools are missing, say that developer mode is off or the model is not
one it runs on; don't route around it with shell or file tools. A fix started with
`start_gaia_fix` goes to the coder the developer chose on the Developer screen
(leave `coder` empty unless they name one) and runs in the background: say it is done only once `gaia_fix_status`
reports `finished`, and say that nothing was applied to the running GAIA. When describing a
handoff, claim only what happened:

- Context was shared only after the user approved that exact snapshot in the prompt.
  Approval can't be remembered, so each share or append asks again.
- Opening the coding app never creates or submits a task, and for Codex it doesn't
  prefill a prompt either. Never say the context was "posted" or "sent" to Codex;
  give the user the directory and the prompt to paste.
- Preview and test results come from the coding app. Report them as app-reported,
  not as checks GAIA ran.
- Revoking stops future reads; it cannot recall data already delivered.

See the [usage guide](https://amd-gaia.ai/docs/guides/harness-engineering).
