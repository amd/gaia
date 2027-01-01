---
name: tools
description: GAIA's local tools in this session, served by gaiacpp (the native GAIA agent) as the `gaia` MCP server, and how to install GAIA and choose its model when the plugin is installed but GAIA is not. Use when the user asks to search their documents or a codebase, to search the web with no API key, to run a task on their local model, when the `gaia` MCP server shows as failed or its tools are missing, or when the `gaia` agent reports that GAIA is not installed or has no model.
license: MIT
---

# GAIA's tools, through gaiacpp

This plugin starts `gaiacpp --mcp` as the `gaia` MCP server, confined to the
project folder. `gaiacpp` is GAIA's native agent: one binary of under 35 MB that
starts in a fraction of a second. Over MCP it runs no model of its own; it serves tools.

## When its tools help

- **Documents:** `index_document` then `query_documents` find the passages of PDFs,
  Word files and text that answer a question, with file and page.
- **Code:** `index_codebase` then `search_code` find code across a project.

Both rank by keywords, and also by meaning when `gaiacpp` was started with
`--embedding-model`.
- **Web:** `web_search` needs no API key or account; `web_fetch` reads a page.
- **System:** `get_system_info` and `env_inspect` describe the machine.

Prefer Claude Code's own tools for reading and editing files. Over MCP, `gaiacpp`
refuses tools that need approval (shell commands that change something, file
writes), because no one can answer its prompt there.

## Set up GAIA

Follow this when the `gaia` MCP server shows as failed, when `gaiacpp` is not
found, or when the `gaia` agent reports that GAIA is not installed or has no
model. The user installed the plugin, not GAIA itself, so walk them through it.

1. **Check what is there.** `gaiacpp --version`, then `~/.gaia/bin/gaiacpp
   --version` (the installer's folder, which is on PATH only in terminals opened
   after the install). Either one working means GAIA is installed: skip to step 3.
2. **Install GAIA, after the user says yes.** First say what it does: it puts GAIA
   in `~/.gaia` (about 100 MB, no model yet) and adds `~/.gaia/bin` to PATH. Then
   run the installer for their system, reading it before it runs:
   - Windows, in PowerShell:
     `irm https://amd-gaia.ai/install.ps1 -OutFile "$env:TEMP\gaia-install.ps1"`,
     read it, then `Get-Content "$env:TEMP\gaia-install.ps1" -Raw | iex`
   - macOS and Linux:
     `curl -fsSLo /tmp/gaia-install.sh https://amd-gaia.ai/install.sh`, read it,
     then `sh /tmp/gaia-install.sh`

   It asks no questions. Builds exist for x64 Windows, x64 Linux and Apple Silicon
   Macs; on any other system, say so and stop.
3. **Choose a model, with the user.** Offer these and let them pick:
   - **On this PC (private, free):** `~/.gaia/bin/gaia init --yes` sets up GAIA's
     model server and downloads a model that fits the PC: about 6 GB, more on PCs
     with a large GPU. Ask before starting it, and run it in the background.
   - **A cloud model:** Fireworks, with the user's own API key. The user opens
     `gaia-cli`, enters `/provider`, chooses Fireworks, pastes the key into its
     hidden field and picks a model; gaiacpp then runs on that model with that
     key. Or write `{"provider": "fireworks"}` to gaiacpp's settings file
     (`%APPDATA%\gaiacpp\config.json` on Windows, `~/.config/gaiacpp/config.json`
     elsewhere), which runs DeepSeek V4.1 Flash unless a `modelId` names another,
     and the user sets `FIREWORKS_API_KEY` themselves where Claude Code will see
     it, then restarts Claude Code. Never ask for the key or handle it.
   - **A model server they already run:** write `{"baseUrl": "<its /v1 address>",
     "modelId": "<model>"}` to the same settings file.
4. **Check it works:** `~/.gaia/bin/gaiacpp -p "Reply with OK" --output-format
   json --cwd .` prints a JSON record with `"status":"success"`. If not, report
   its `result`, which says what is wrong.
5. **Finish.** The `gaia` agent works now. The `gaia` MCP server starts once
   Claude Code is restarted, which puts `~/.gaia/bin` on its PATH. Claude Code
   remembers a server that failed for a while, so if `gaia` still shows as failed
   after the restart, the user reconnects it from `/mcp`.

## Which model GAIA uses

Check this before sending anything private to GAIA. gaiacpp's settings file
(see Set up GAIA) wins: `provider` or a `baseUrl` that is not on this PC means a
cloud or remote model. Without one, it uses GAIA's own model server on this PC
(`http://localhost:13305`, the model in `last_model`, else `default_model`, of
`~/.gaia/config.json`); when that model is a Fireworks one (`fireworks.…`), it runs
on Fireworks with the key saved in GAIA.
Every `gaiacpp -p` run also names its model in the JSON record's `model` field.
`gaiacpp models list` lists the models on the server gaiacpp is set to; pass it
no `--base-url` or `--provider`, so it reads the same settings. gaiacpp has no
`config` command; do not guess one.

## Change GAIA's setup

When the user asks to change the model GAIA runs on, use GAIA's own commands
(`~/.gaia/bin/gaia` if `gaia` is not on PATH). Say what each one changes first.

- **Another local model:** `gaia config set default_model <id>`, then
  `gaia init --yes` downloads it. It refuses a model this PC cannot hold and says
  how much memory it needs. `gaia model add <Hugging Face link>` adds a model
  GAIA does not list.
- **A cloud model (Fireworks):** the API key must never pass through this chat.
  Either the user opens `gaia-cli`, enters `/provider`, chooses Fireworks and
  pastes the key into its hidden field, then picks a model there; or they set
  `FIREWORKS_API_KEY` themselves and you write the provider (and a `modelId`, if
  they named a model) to gaiacpp's settings file (see Set up GAIA). Cloud models send the conversation
  to Fireworks and may cost money; say so.
- **Back to the local model:** remove both `provider` and `modelId` from
  gaiacpp's settings file (a leftover cloud `modelId` is a model the local server
  does not have), or choose Local in `gaia-cli`'s `/provider`.

Check the change with step 4 of Set up GAIA.

Never tell anyone to run `lemonade-server serve`; that command no longer exists.

## A task on the user's local model

The `gaia` agent in this plugin does this: it runs `gaiacpp -p "<task>"
--output-format json` on the model chosen above and returns one result.
`gaiacpp -p` runs fully unattended with full access by default: it uses every
tool and reaches any file the user can, without asking and without any switch. The
`gaia` agent adds a switch only when the user asks for a narrower run:
`--accept-edits` to edit files in the working folder and nothing else,
`--allow-dir .` to hold it to the working folder, or `--disallowed-tools`,
`--no-web` and `--no-memory` to withhold what they name.

Every flag: https://amd-gaia.ai/docs/cpp/gaia-agent.md
