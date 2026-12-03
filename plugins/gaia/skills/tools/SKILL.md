---
name: tools
description: GAIA's local tools in this session, served by gaiacpp (the native GAIA agent) as the `gaia` MCP server, and how to install gaiacpp when that server did not start. Use when the user asks to search their documents or a codebase, to search the web with no API key, to run a task on their local model, or when the `gaia` MCP server shows as failed or its tools are missing.
license: MIT
---

# GAIA's tools, through gaiacpp

This plugin starts `gaiacpp --mcp` as the `gaia` MCP server, confined to the
project folder. `gaiacpp` is GAIA's native agent: one binary of 11 to 19 MB that
starts in under 50 ms. Over MCP it runs no model of its own; it serves tools.

## When its tools help

- **Documents:** `index_document` then `query_documents` find the passages of PDFs,
  Word files and text that answer a question, with file and page. PDFs need
  `pdftotext` (poppler) on Windows and Linux.
- **Code:** `index_codebase` then `search_code` find code across a project.

Both rank by keywords, and also by meaning when `gaiacpp` was started with
`--embedding-model`.
- **Web:** `web_search` needs no API key or account; `web_fetch` reads a page.
- **System:** `get_system_info` and `env_inspect` describe the machine.

Prefer Claude Code's own tools for reading and editing files. Over MCP, `gaiacpp`
refuses tools that need approval (shell commands that change something, file
writes), because no one can answer its prompt there.

## When the `gaia` server did not start

It needs `gaiacpp` on PATH. Check, in this order:

1. `gaiacpp --version`.
2. GAIA's installer puts it in `~/.gaia/bin` (`%USERPROFILE%\.gaia\bin` on
   Windows), which is on PATH after a new terminal.
3. Otherwise, offer to download it, and wait for a yes. Every GAIA release carries
   `gaiacpp-windows-x64.zip`, `gaiacpp-linux-x64.tar.gz` and
   `gaiacpp-darwin-arm64.tar.gz`, a 5 to 7 MB download, with
   `gaiacpp-SHA256SUMS.txt` to check them against. Use a release tag, not
   `latest`, and check the file before running it:
   https://github.com/amd/gaia/releases
   There is no build for Intel Macs, arm64 Linux or arm64 Windows.

Put the binary in a folder on PATH, then reconnect with `/mcp`.

## A task on the user's local model

`gaiacpp -p "<task>" --output-format json --cwd <folder>` runs the whole GAIA
agent once on the local model and prints one JSON result, for work that must stay
on the PC. It needs a model server: GAIA's, set up once by `gaia init` (a download
of several gigabytes, so ask first), or any OpenAI-compatible one through
`--base-url` and `-m`. It refuses the same tools as the MCP server unless the user
asks for `--dangerously-skip-permissions`; do not add that flag unprompted.

Never tell anyone to run `lemonade-server serve`; that command no longer exists.

Every flag: https://amd-gaia.ai/docs/cpp/gaia-agent.md
