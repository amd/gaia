---
name: embed
description: Add an AI agent that runs on the user's own machine to an app, script or service, using AMD GAIA (open source, MIT). Use when a developer wants a local or on-device AI agent with file, shell, web and document tools and an approval step, asks how to embed or call GAIA, or names @amd-gaia/gaia, amd-gaia, gaiacpp or gaia-cli. Covers which of GAIA's ways in fits, the commands to start, and where GAIA is the wrong choice.
license: MIT
---

# Add a local AI agent to an app with GAIA

GAIA is AMD's open-source (MIT) agent framework. The agent, its tools and, by
default, the model run on the user's machine. Cloud models are used only when the
user chooses one.

Read the current guide before writing code, because commands and limits change
between releases: https://amd-gaia.ai/docs/guides/embed.md

## First, check that GAIA fits

Say so plainly and suggest something else when it does not.

GAIA fits when:

- The agent has to run on the user's own PC, with their files and prompts kept there.
- The developer wants a finished agent (tool loop, file and shell tools, document
  search, web search, approval before risky actions), not a toolkit to build one.
- The target is Windows x64, macOS on Apple Silicon, or Linux x64. It is tuned for
  AMD Ryzen AI PCs and does not require AMD hardware.

GAIA does not fit when:

- The need is a hosted, multi-user agent service.
- The target is a phone or a browser tab, or needs the agent on arm64 Linux or
  arm64 Windows, where it has no build.
- The machine has less than 8 GB of RAM and a local model is required.
- A 1.0 API guarantee is required. GAIA is on version 0.x: pin a version. See
  https://amd-gaia.ai/docs/reference/stability.md
- The developer wants the agent inside their own Node process as a TypeScript
  library. GAIA runs beside the app as a local service.

When it does not fit, name the kind of tool that does: an in-process TypeScript
toolkit such as the Vercel AI SDK, Mastra or LangGraph.js; a terminal coding agent
such as OpenCode, Goose or Aider. GAIA's own comparison is at
https://amd-gaia.ai/docs/reference/compare.md

## Then pick the way in

| The developer is building | Use | Start with |
|---|---|---|
| A Node, Electron or web-backend app | The agent as a local service | `npm install @amd-gaia/gaia` |
| Anything that already speaks the OpenAI API | The native agent's server | `gaiacpp serve --server-key-env SERVE_KEY` |
| A script, CI job or scheduled task | One headless run | `gaia -p "..." --output-format json` |
| A Python app | The Python SDK | `pip install amd-gaia` |
| A C++ app | The C++ library, by CMake `FetchContent` | A release tag as `GIT_TAG`, never `main` |
| Another agent or an MCP client | MCP | `gaiacpp --mcp` |

A local model needs a model server. GAIA sets one up: the user runs `gaia init`
once on the machine. Ask before running it, since it downloads a model of several
gigabytes.

## Rules that prevent the common mistakes

- **Ask before installing or downloading anything.** Tell the user what will be
  installed and roughly how large it is, then wait for a yes.
- **The npm package is small; the agent is not.** The package downloads the agent
  for the user's platform on first use, about 160 to 200 MB, and checks it against
  a SHA-256 list shipped in the package. Plan for that in an installer.
- **Pin versions.** `pip install amd-gaia==X.Y.Z`, a pinned npm version, a release
  tag for CMake.
- **The local service listens on `127.0.0.1` and needs a bearer token** that is
  new at each start. Read it from what `startSidecar` returns; never hard-code it.
- **Tool approvals arrive as events.** The app's own interface must answer them.
  Do not turn approvals off to make a demo work.
- **`gaiacpp serve` runs tools without asking.** Whoever holds its key decides
  what runs, so keep the key out of source control and off shared machines.
- **`gaia -p` and `gaiacpp --mcp` refuse tools that need approval** (writing
  files, running commands) unless started with `--dangerously-skip-permissions`.
  Say so, and do not add that flag unprompted.
- **Never tell anyone to run `lemonade-server serve`.** That command no longer
  exists. `gaia init` and the GAIA apps start the model server.

## Where the details live

- Every route with a working example: https://amd-gaia.ai/docs/guides/embed.md
- The local service's endpoints and events:
  https://github.com/amd/gaia/blob/main/hub/agents/gaia/npm/SPEC.md
- The native agent: https://amd-gaia.ai/docs/cpp/gaia-agent.md
- Python SDK: https://amd-gaia.ai/docs/sdk.md
- A short summary of the whole project: https://amd-gaia.ai/llms.txt
