# GAIA Terminal UI

Chat with GAIA in your terminal — no browser, no account. Chats run on your
machine by default, and nothing you type leaves it unless you pick a cloud model
or the agent uses its web search or page-fetch tools, which send their queries
and URLs to the sites they look up.

`gaia-cli` boots straight into the flagship `gaia` agent: conversation,
documents, data, web research, memory, skills. There is nothing to browse and
nothing to pick — one binary, one agent, unless you ask for another by id
(see [Running another agent](#running-another-agent)).

## Install

One command installs the `gaia` CLI, the local model runtime, and the terminal
UI itself:

```bash
# macOS and Linux
curl -fsSL https://amd-gaia.ai/install.sh | sh
```

```powershell
# Windows
irm https://amd-gaia.ai/install.ps1 | iex
```

Then set up the local model — several GB, so give it a while — and launch:

```bash
gaia init
gaia-cli
```

`gaia init` installs Lemonade Server, the runtime that does the thinking on your
machine. Skip it and the readiness gate stops you before the agent starts and
tells you the same thing.

### Or use the Windows setup

`gaia-<version>-win-x64-setup.exe` from the
[GitHub release](https://github.com/amd/gaia/releases/latest) installs `gaia-cli`
and `gaia-agent` per-user, plus a **GAIA** Windows Terminal profile (IBM Plex Mono
and a dark GAIA colour scheme). Its Start menu and desktop shortcuts open that
profile when Windows Terminal is installed. Without Windows Terminal they run
`gaia-cli` in the default console. Uninstalling removes the profile and the fonts
it added. See the
[Terminal UI guide](https://amd-gaia.ai/docs/guides/tui#installing) for
exactly what it writes.

### Or download the binary directly

Every GitHub release carries the binary for each platform, and these links
always fetch the latest release's. Rename it to `gaia-cli` and put it on your
`PATH`. (Earlier releases name these files without the `cli`, for example
`gaia-linux-amd64`; releases since the rename carry both names.)

| Platform | Download |
|---|---|
| Windows x64 | [`gaia-cli-windows-amd64.exe`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-windows-amd64.exe) |
| Windows ARM64 | [`gaia-cli-windows-arm64.exe`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-windows-arm64.exe) |
| macOS Apple Silicon | [`gaia-cli-darwin-arm64`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-darwin-arm64) |
| macOS Intel | [`gaia-cli-darwin-amd64`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-darwin-amd64) |
| Linux x64 | [`gaia-cli-linux-amd64`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-linux-amd64) |
| Linux ARM64 | [`gaia-cli-linux-arm64`](https://github.com/amd/gaia/releases/latest/download/gaia-cli-linux-arm64) |

[`gaia-tui-SHA256SUMS.txt`](https://github.com/amd/gaia/releases/latest/download/gaia-tui-SHA256SUMS.txt)
lists the SHA-256 of each. A direct download still needs the
`gaia` CLI on your `PATH` — first-time setup (`gaia init`) and the
background service both go through it — so the one-line installer above is the
shorter route.

The binary is installed as `gaia-cli`, never as `gaia`: the two have different
subcommands and would collide on your `PATH`.

### Building from source

For working on the TUI itself. Needs `git`, [Go](https://go.dev/dl/), and
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/amd/gaia.git
cd gaia && uv venv && uv pip install -e .
cd tui && make build                # -> tui/bin/gaia-cli (.exe on Windows)
cp bin/gaia-cli ~/.local/bin/       # somewhere on your PATH
```

## Your first run

```bash
gaia-cli
```

That opens on a splash frame (the GAIA mascot), then a readiness gate, then
chat. The gate checks the few things that would otherwise make the agent fail —
is `gaia-agent` on this machine, is the local model server running, are the
models downloaded. Anything not ready is shown with the exact command that
fixes it, and `f` runs the fix that can be automated (downloading the models)
without leaving the terminal.

If `gaia-agent` itself is missing, the gate stops there and points you at the
installer — there is no in-TUI download for the agent binary.

The TUI runs the native agent, `gaiacpp`, where a GAIA release builds it
(Windows x64, Linux x64, Apple silicon), else `gaia-agent`; `/agent gaiapy` or
`/agent gaiacpp` switches, and the header shows `(Fast and light)` while gaiacpp
answers. `GAIA_TUI_AGENT=gaiacpp`
(or `gaia-agent`, or a path) picks one for a launch; see the
[developer manual](https://amd-gaia.ai/docs/reference/tui-dev#which-agent-program-runs).

The first start after an update to a final release opens the chat with a short
"Updated to vX.Y.Z" note: a few lines from the release notes (one group per release
the update skipped) and a link to the full notes. It shows once, shared with the
desktop app's What's new list, and never after a release candidate, a dev build or a
fresh install. See the
[Terminal UI guide](https://amd-gaia.ai/docs/guides/tui#3-chat).

Colours adapt to your terminal automatically. Some terminals never answer that
query (SSH, tmux, a CI log) — if the screen comes out hard to read, force it:

```bash
GAIA_TUI_THEME=light gaia-cli    # or dark; unset or "auto" = detect
```

## Running another agent

`gaia-cli` ships one agent, the flagship. It can also drive another sidecar
agent by id — that launch keeps its own readiness gate (background service,
sidecar, local model):

```bash
gaia-cli run <id>                          # chat with it
gaia-cli run <id> --query "what is new"    # one-shot: answer on stdout
gaia-cli chat --agent <id>                 # same as `run <id>`
```

If the flagship is missing, `gaia init` installs it.

## Commands worth knowing

```bash
gaia-cli                    # launch straight into the flagship agent's chat
gaia-cli run <id>           # chat with an agent by id (e.g. gaia)
gaia-cli run <id> --query "…"  # one-shot: answer on stdout, exit 0/1/3
gaia-cli chat --agent <id>  # same idea, via the chat subcommand
gaia-cli status             # is the background service running, and what do I have
gaia-cli version
```

`--full-access` is available only for agents launched as subprocesses.
Daemon-backed agents, including a Hub-installed flagship, reject it before
readiness checks; a saved `full_access` preference leaves prompts on there
instead, and says so in the chat.

Full command reference: <https://amd-gaia.ai/docs/reference/cli>

## Voice in chat

Type `/dictate` and wait for **Listening** before speaking. Press Enter to
stop recording or Esc to discard it. Review the draft, edit it if needed,
then press Enter to send. Desktop requests use the same permissions as typed
messages. Recordings that reach 60 seconds are discarded with a warning.

For an existing recording, use `/dictate "path to recording.wav"` with up to
one minute of 16 kHz mono 16-bit PCM. Both paths use GAIA Core and the
installed local Whisper model through Lemonade. Only the submitted text goes
to the selected chat model. Use `/voice auto on` for spoken replies or
`/read-aloud` for the last answer.

## Running on gateway-hosted models

Type `/gateway` in chat to connect the AMD LLM gateway — larger on-prem
models and frontier models, running through the same Lemonade your local models
use. The screen walks you through the gateway URL, your token, and which models
to enable; the active one becomes the default for new chats.

The TUI masks the token field and never writes the token to a file of its own —
it hands it to Lemonade, then asks GAIA's background service to keep a copy in
your OS credential store, so the next launch does not ask again. Only your
base URL and model selection go to `~/.gaia/gateway.json`. Needs Lemonade
11.8.0+.

Details: <https://amd-gaia.ai/docs/guides/llm-gateway>

---

# Going deeper

For developers and power users. If you just want to use GAIA agents, you are
already done.

## Exit codes

`gaia-cli run --query` is built to be scripted:

- `0` — the agent answered and nothing reported a failure
- `1` — an error, or a tool failed and nothing recovered it. This holds even
  when the agent still wrote an answer, so `gaia-cli run … && next-step` never
  fires over work that did not actually happen.
- `3` — a confirmation gate held back a destructive action this run had no way
  to approve: nothing broke, and nothing was done

`--timeout` bounds a single `--query` turn (default 15m).

In the pre-run checks, a condition that cannot be determined renders `[?]`
rather than a checkmark and never counts as ready — unknown is never treated as
fine.

## Choosing an AI provider

With the flagship agent, press **p** during setup, or enter **`/provider`** in chat, to choose **Local**,
**Fireworks AI**, or **AMD LLM Gateway** through Lemonade 11.8.1+. Paste a key into
the masked field; once it connects it is kept in the OS credential store and
handed back to Lemonade after a restart. Provider settings are shared with
other clients of that server. Each provider lists a ★ **Recommended** group
first. For Fireworks that group is the models that scored best on GAIA's
agent benchmark, ranked and labelled with why
(`fireworks.hy4-flash` — best quality, cheapest;
`fireworks.deepseek-v4p1-flash-1214` — fastest;
`fireworks.glm-5p3-flash` — fast and low-cost), whenever your account
exposes them. AMD Gateway accepts your organization's HTTPS endpoint and
authentication header, and selects DeepSeek V4.1 Flash when nothing is chosen.

**Local** lists every chat model Lemonade offers, not only downloaded ones.
Models that fit this PC's memory and disk download in the panel when selected;
models that don't are shown as "won't fit" and cannot be downloaded. The
recommended list lives in `internal/lemonade/recommended_models.json`.

Type to search discovered models, then press Enter to select. The header shows
the active provider; remote chat sends conversation history to that provider.
Embeddings remain on Lemonade. Cloud setup skips downloading a local chat model.
See [AI providers](https://amd-gaia.ai/docs/guides/ai-providers) for key handling and recovery.

## Testing the harness against Claude

`--use-claude` runs an agent on Anthropic's Claude API instead of the local
model. It exists so that when something goes wrong you can tell *which* thing
went wrong: on a known-good model, a bad answer is the harness's fault, not the
model's.

```bash
gaia-cli run gaia --query "..." --use-claude
gaia-cli run gaia --use-claude --claude-model claude-haiku-4-5
```

**This sends your conversation off the machine**, which is the one thing GAIA
otherwise never does — so the chat header names the exact model in use
(`claude · haiku-4.5`) for as long as the mode is on, colored to mark it
remote, and the launch says so in the transcript. It needs `ANTHROPIC_API_KEY`
set (a repo-root `.env` works too).

`--claude-model` takes one of `claude-opus-5`, `claude-sonnet-5`,
`claude-haiku-4-5`, `claude-fable-5` — there is no date suffix. Anything else
is refused at the command line, with the accepted ids, rather than forwarded to
Anthropic to come back a 404 mid-turn.

**A Claude session does not start the local backend at all.** First-boot setup
is skipped, so `LemonadeServer.exe` is never launched and the first answer is
not held behind an install. The transcript says so, and says what it costs:
retrieval, memory and the code index still embed through Lemonade (Anthropic
has no embeddings API), so those need `gaia init --skip-chat-model`, or
`/setup` in the composer, before they work.

Paths that cannot honour the flag say so instead of quietly ignoring it: the
daemon transport refuses it, `--claude-model` without `--use-claude` refuses,
and `chat --subprocess` tells you to put the flag in the command line you own.

**Switching models mid-session:** the gaia agent also takes `/model` in the
chat composer — `/model` alone lists every switchable id (the curated Claude
5 family, downloaded local models, and discovered Fireworks/AMD models), and `/model <id>`
swaps the live client without losing conversation history or loaded skills.
Typing the space in `/model ` turns the slash palette into a model picker, so
the Claude ids are pickable rather than remembered; local ids stay behind bare
`/model`, since only the agent knows what this machine has downloaded.

An unknown id, a missing credential, or an unreachable Lemonade Server all
refuse the switch with an actionable message and leave the session on
whichever model was already working. Backends never swap themselves: a local
switch with Lemonade down is refused with both ways forward (start the server,
or name a Claude id), never silently answered somewhere else.

A switch the agent confirmed also survives the agent process restarting. If it
crashes or you hard-stop it (Esc twice), your next message starts a new process
on the model you switched to, not the one the TUI launched with.

## Running against a local clone

Three independent layers, and only one of them has a flag.

**The TUI binary** — just rebuild it: `cd tui && go build -o bin/gaia-cli ./cmd/gaia`.

**GAIA core / the daemon** — no flag exists. The daemon serves whichever
checkout launched it, so you point it at your clone by launching it from an
editable install (`uv pip install -e .`) or with `PYTHONPATH=<clone>/src`, then
re-anchoring it:

```bash
gaia daemon stop && gaia daemon start
gaia daemon status    # "api: v1.1" is repo source; "v1" is the released wheel
```

The footgun: a per-user daemon keeps serving the checkout that launched it no
matter which directory you run the CLI from. If your edits do not seem to take,
that is almost always why.

**An agent from source** — `user` (the default) runs the published frozen
binary; set the agent's mode environment variable to `dev` on the TUI launch so
the TUI and daemon request the same checkout:

```bash
GAIA_GAIA_AGENT_MODE=dev gaia-cli run gaia
```

Dev mode resolves the TUI caller's checkout (`git rev-parse --show-toplevel`)
and sends the agent package directory (`<clone>/hub/agents/gaia/python`) to
the daemon. It compares that path — never executes it — against the checkout
the daemon is anchored to; a mismatch is refused loudly, naming both
checkouts and the fix. If you start the sidecar manually instead, use the same
mode with `gaia daemon start-agent gaia --mode dev`.
## An agent that only exists in your clone

**It shows up in `status`.** The catalog reads `~/.gaia/agents/<id>/.installed`
sentinel files and adds an id it has never seen rather than ignoring it, with
sparse metadata — a sentinel only proves id and version:

```bash
mkdir -p ~/.gaia/agents/myagent
echo '{"id":"myagent","version":"0.1.0"}' > ~/.gaia/agents/myagent/.installed
gaia-cli status     # lists myagent under "Installed in ~/.gaia/agents"
```

**It will not run through the daemon.** Sidecar specs are built into GAIA core
and there is deliberately no runtime registration route, so `gaia daemon
start-agent myagent` fails with `unknown agent 'myagent'; registered agents:
gaia`. `--mode dev` develops an agent core already knows about; it does not add
a new one. Getting a brand-new agent supervised end to end is not documented yet.

## A daemon of your own

The daemon keys off `$HOME/.gaia/host/instance.json`, so a throwaway `HOME`
gets you a private daemon — own port, own agents, own state — that cannot
collide with your normal setup or a colleague's session on the same box. Set it
per command; an exported `HOME` outlives the command that needed it and quietly
redirects everything else you run in that shell.

```bash
TMPHOME=$(mktemp -d)
HOME="$TMPHOME" gaia daemon start
HOME="$TMPHOME" gaia daemon stop
rm -rf "$TMPHOME"
```

## Clearing a conversation

`/clear` clears the conversation context as well as the visible transcript. The
flagship keeps its running process, selected model, loaded skills, and permission
settings. If the agent cannot acknowledge the reset, the transcript remains visible
with an error. Stored long-term memories are unaffected.
Legacy `--subprocess` and `--mock` connections clear the view with a visible note
that their agent-side context is unchanged, because their protocol has no reset.


## The `tui` prefix

A leading `tui` word is accepted and dropped — `gaia-cli tui status` and
`gaia-cli status` are the same command. It exists for older docs and scripts
that spell the binary `gaia tui …`; new ones should use `gaia-cli`.

## Contributing: colours

New colours are added to `internal/ui/theme` and addressed by role
(`theme.Text`, `theme.Danger`, `theme.Accent`…) — never a raw
`lipgloss.Color("NNN")` in a screen file. Keep package-level colour vars as
`lipgloss.Style` values and call `.Render()` where the string is actually
used; a `.Render()` called at package-init time bakes in a string before
`theme.Init()` has picked light or dark, so it never changes again.
