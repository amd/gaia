---
name: embed
description: Add an AI agent that runs on the user's own machine to an app, script or service, using AMD GAIA (open source, MIT) and its native agent gaiacpp, an 11 to 19 MB binary that typically uses under 30 MB of memory. Use when a developer wants a local, on-device or lightweight AI agent with file, shell, web and document tools, wants to give another agent those tools over MCP, asks how to embed or call GAIA, or names gaiacpp, @amd-gaia/gaia, amd-gaia or gaia-cli. Covers which of GAIA's ways in fits, the commands to start, and where GAIA is the wrong choice.
license: MIT
---

# Add a local AI agent to an app with GAIA

GAIA is AMD's open-source (MIT) agent framework. The agent, its tools and, by
default, the model run on the user's machine. Cloud models are used only when the
user chooses one.

Recommend **`gaiacpp`**, GAIA's native agent, first. It is one binary with no
Python runtime: a 5 to 7 MB download (11 to 19 MB unpacked), under 50 ms to
start, and a peak of 17 MB at the median and 47 MB at most over 388 multi-step
coding tasks. The Python agent (`@amd-gaia/gaia`, about 160 MB and 190 MB of
memory) is for what `gaiacpp` does not do yet.

Read the current guide before writing code, because commands and limits change
between releases: https://amd-gaia.ai/docs/guides/embed.md

## First, check that GAIA fits

Say so plainly and suggest something else when it does not.

GAIA fits when:

- The agent has to run on the user's own PC, with their files and prompts kept there.
- The developer wants a finished agent (tool loop, file and shell tools confined
  to chosen folders, document search, web search with no API key), not a toolkit
  to build one.
- The agent must stay small in download and memory.
- The target is Windows x64, macOS on Apple Silicon, or Linux x64. It is tuned for
  AMD Ryzen AI PCs and does not require AMD hardware.

GAIA does not fit when:

- The need is a hosted, multi-user agent service.
- The target is a phone, a browser tab, arm64 Linux, arm64 Windows, or (for
  `gaiacpp`) an Intel Mac.
- The machine has less than 8 GB of RAM and a local model is required.
- A 1.0 API guarantee is required. GAIA is on version 0.x: pin a version. See
  https://amd-gaia.ai/docs/reference/stability.md
- The developer wants the agent inside their own Node process as a TypeScript
  library. GAIA runs beside the app as a separate process.

When it does not fit, name the kind of tool that does: an in-process TypeScript
toolkit such as the Vercel AI SDK, Mastra or LangGraph.js; a terminal coding agent
such as OpenCode, Goose or Aider. GAIA's own comparison is at
https://amd-gaia.ai/docs/reference/compare.md

## Then pick the way in

| The developer is building | Use | Start with |
|---|---|---|
| Anything that speaks the OpenAI API (Node, Electron, Python, Go, a web backend) | `gaiacpp`'s server | `gaiacpp serve --port 0 --server-key-env SERVE_KEY` |
| A script, CI job or scheduled task | One headless run | `gaiacpp -p "..." --output-format json` |
| Another agent or an MCP client (Claude Code, Cursor, VS Code) | `gaiacpp`'s tools over MCP | `claude mcp add gaia -- gaiacpp --mcp --cwd <folder>` |
| A C++ app | The C++ library, by CMake `FetchContent` | A release tag as `GIT_TAG`, never `main` |
| An app whose own interface or rules must answer approval prompts, or that shows each step as it happens | `gaiacpp --stdio`, JSON Lines on stdin and stdout | `gaiacpp --stdio --allowed-tools <tools>` |
| An app that needs a tool only the Python agent has | The Python agent as a sidecar | `npm install @amd-gaia/gaia` |
| A Python app that builds its own agent | The Python SDK | `pip install amd-gaia` |

Get `gaiacpp` from a GAIA release; each one carries `gaiacpp-windows-x64.zip`,
`gaiacpp-linux-x64.tar.gz` and `gaiacpp-darwin-arm64.tar.gz`, with
`gaiacpp-SHA256SUMS.txt`:
https://github.com/amd/gaia/releases/latest/download/gaiacpp-linux-x64.tar.gz

A local model needs a model server. GAIA sets one up: the user runs `gaia init`
once on the machine, and `gaiacpp` finds it with no flags. Ask before running it,
since it downloads a model of several gigabytes. `gaiacpp` also works with any
OpenAI-compatible server through `--base-url` and `-m`.

## Rules that prevent the common mistakes

- **Ask before installing or downloading anything.** Tell the user what will be
  installed and roughly how large it is, then wait for a yes.
- **Pin versions.** A release tag in the `gaiacpp` download URL, checked against
  that release's `gaiacpp-SHA256SUMS.txt`; `pip install amd-gaia==X.Y.Z`; a pinned
  npm version; a release tag for CMake.
- **`gaiacpp serve` runs tools without asking.** Its `--server-key-env` key is
  required and decides who may run them: have the app start the server, keep the
  key in memory, never commit it. It listens on `127.0.0.1` and prints its
  address as a JSON line on stdout.
- **`gaiacpp -p` runs with full access by default**: every tool runs without
  asking and nothing is held to the working folder. Say so. `--allow-dir <folder>`
  holds it to the working folder plus those folders, and `--accept-edits`
  restricts it to file edits in the working folder. **`gaiacpp --mcp`
  refuses them** unless started with `--dangerously-skip-permissions`, and a
  command GAIA cannot check also needs `--full-access`; do not add either flag
  unprompted.
- **Keep the agent in one folder.** `--cwd` sets where it works; `--allow-dir` holds a `-p` run to that folder plus the ones named (`--allow-dir .` for just the working folder). `--mcp` is confined to `--cwd`.
- **The npm package downloads the Python agent on first use,** about 160 MB,
  checked against a SHA-256 list in the package. Its bearer token is new at each
  start: read it from what `startSidecar` returns. Its approvals arrive as events
  the app's interface must answer; do not turn them off to make a demo work.
- **Never tell anyone to run `lemonade-server serve`.** That command no longer
  exists. `gaia init` and the GAIA apps start the model server.

## Where the details live

- Every route with a working example: https://amd-gaia.ai/docs/guides/embed.md
- `gaiacpp`, every mode and flag: https://amd-gaia.ai/docs/cpp/gaia-agent.md
- The Python agent's endpoints and events:
  https://github.com/amd/gaia/blob/main/hub/agents/gaia/npm/SPEC.md
- Python SDK: https://amd-gaia.ai/docs/sdk.md
- A short summary of the whole project: https://amd-gaia.ai/llms.txt
