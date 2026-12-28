# GAIA C++ Agent Framework

<!-- Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

The [GAIA](https://github.com/amd/gaia) C++ agent framework — a native C++17 port of the Python base agent. Part of AMD's open-source AI agent platform for Ryzen AI hardware. See the [Agent UI guide](../docs/guides/agent-ui.mdx) for the consumer desktop experience.

[**`gaiacpp`**](agents/gaiacpp/) is the native engine for the GAIA agent. The apps and the `gaiapy` Python client run the same engine. See the [gaiacpp guide](../docs/cpp/gaia-agent.mdx), its [flags, settings and tools](../docs/cpp/gaiacpp-reference.mdx), [how it works](../docs/cpp/gaiacpp-architecture.mdx), its [wire protocols](../docs/spec/gaiacpp-wire-protocol.mdx), [common tasks](../docs/cpp/gaiacpp-recipes.mdx) and [The GAIA engine and its Python client](../docs/reference/harnesses.mdx).

Included demos:

- **`health_agent`** — Windows System Health Agent that connects to the [Windows MCP server](https://pypi.org/project/windows-mcp/), gathers memory/disk/CPU metrics via PowerShell, and pastes a formatted report into Notepad — demonstrating the full computer-use (CUA) flow over the MCP client-server interface.
- **`wifi_agent`** — Wi-Fi Troubleshooter that diagnoses and fixes network connectivity issues using registered PowerShell tools. Demonstrates adaptive reasoning: the agent decides which tools to run based on the query, interprets results, skips irrelevant steps, applies fixes, and verifies fixes worked — all driven by real LLM reasoning with no hard-coded sequences.

---

## Prerequisites

### 1. Build Tools

| Tool | Minimum Version | Notes |
|------|----------------|-------|
| CMake | 3.14 | `cmake --version` |
| C++ Compiler | C++17 support | MSVC 2019+ or GCC 9+ |
| Git | any | Required by CMake FetchContent |

> **Windows**: Install [Visual Studio 2022](https://visualstudio.microsoft.com/) (Desktop C++ workload) or the standalone [Build Tools](https://visualstudio.microsoft.com/downloads/#build-tools-for-visual-studio-2022). CMake is bundled with Visual Studio, or install it separately from [CMake releases](https://github.com/Kitware/CMake/releases).

### 2. LLM Server (Lemonade)

The agent connects to an OpenAI-compatible LLM server at `http://localhost:13305/api/v1` by default. The reference backend is [Lemonade Server](https://github.com/lemonade-sdk/lemonade), which runs models locally on AMD hardware.

Install Lemonade Server v2026.51.5:

**Windows:**
```powershell
# Download and run the MSI installer
curl -L -o lemonade-server-minimal.msi https://github.com/lemonade-sdk/lemonade/releases/download/v2026.51.5/lemonade-server-minimal.msi
msiexec /i lemonade-server-minimal.msi
```

**Linux (Ubuntu 24.04+):**
```bash
# Install via Launchpad PPA
sudo add-apt-repository ppa:lemonade-team/stable
sudo apt install lemonade-server
```

Or browse all platform options on the [Lemonade v2026.51.5 release page](https://github.com/lemonade-sdk/lemonade/releases/tag/v2026.51.5).

How the server starts depends on the install, and there is no cross-platform
`serve` command — Lemonade removed the `lemonade-server` CLI in 10.7. Windows
starts `LemonadeServer.exe` from the tray icon or the Start menu; Linux runs the
`lemond` systemd unit; macOS installs a LaunchDaemon. On Windows you can also
start one from the repo (this restarts the server and frees its port first):

```powershell
.\installer\scripts\ensure-lemonade-running.ps1 -JobScoped -Port 13305 -NoModel
```

Default model: `Gemma-4-E4B-it-GGUF` (`gaia::kDefaultChatModel`, the model `gaia init` installs on most PCs; configurable via `AgentConfig::modelId`)

> **Any OpenAI-compatible server works.** The agent talks to a standard `/v1/chat/completions` endpoint. You can use [llama.cpp server](https://github.com/ggerganov/llama.cpp), [Ollama](https://ollama.com/), [vLLM](https://github.com/vllm-project/vllm), or any other OpenAI-compatible backend — just set `AgentConfig::baseUrl` and `AgentConfig::modelId` to match your endpoint. Endpoints that already use `/v1` are preserved as-is; Lemonade-style endpoints continue to use `/api/v1`. See the [Integration Guide](../docs/cpp/integration.mdx) for details.

### 3. Windows MCP Server (for the demo)

The `health_agent` demo launches the Windows MCP server via `uvx`. Install `uv` first:

```bash
pip install uv
```

The first run will automatically download and cache `windows-mcp` via `uvx windows-mcp`.

---

## Building

All dependencies (nlohmann/json, cpp-httplib, yaml-cpp, Google Test) are fetched automatically by CMake at configure time — no manual installs required.

### Windows (Visual Studio / MSVC)

```bat
cd cpp
cmake -B build -G "Visual Studio 17 2022" -A x64
cmake --build build --config Release
```

Binaries are placed in `build\Release\`:
- `health_agent.exe` — System Health Agent (MCP demo)
- `wifi_agent.exe` — Wi-Fi Troubleshooter (registered-tool demo)
- `tests_mock.exe` — unit test suite

### Windows (Ninja / faster builds)

```bat
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

### Linux

```bash
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

Binaries are placed in `build/`:
- `tests_mock` — unit test suite

> **Note:** The example agents (`health_agent`, `wifi_agent`) are Windows-only and will not be built on Linux.

---

## Running the Demo

Make sure the Lemonade server is running, then launch the agent:

```bat
build\Release\health_agent.exe
```

The agent will attempt to connect to the Windows MCP server on startup. Once connected, try one of these prompts:

```
You: Run a full system health analysis.
You: How much RAM and disk space do I have?
You: What LLM models can my system run?
```

The agent will:
1. Query memory, disk, and CPU via PowerShell (through `mcp_windows_PowerShell`)
2. Format a health report and copy it to the clipboard
3. Open Notepad (`Start-Process notepad`)
4. Paste the report with `ctrl+v` (through `mcp_windows_Shortcut`)

Type `quit`, `exit`, or `q` to stop.

> The Windows MCP tools (`mcp_windows_PowerShell`, `mcp_windows_Shortcut`, …) run PowerShell and drive the desktop, so the agent asks for confirmation before each call. **Always allow** covers one connector tool for this chat only: the same tool can do something different on its next call, so the answer is never kept for every chat.

> If the Windows MCP server fails to connect, verify that `uvx` is on your PATH and that `uvx windows-mcp` runs without errors in a separate terminal.

### Wi-Fi Troubleshooter (Registered-Tool Demo)

The `wifi_agent` demo showcases **adaptive reasoning** — the agent decides which tools to run based on the query, interprets each result, and adapts its approach in real-time. No MCP server required; all tools are registered directly in C++.

```bat
build\Release\wifi_agent.exe
```

Select a model backend (GPU or NPU), then choose from the diagnostic menu or type your own question:

```
> Run a full network diagnostic.
> Check my Wi-Fi adapter.
> Fix my internet.
```

The agent will:
1. Create a diagnostic plan based on your query
2. Run tools one at a time, reasoning about each result (visible as **Finding** / **Decision** labels)
3. Adapt — skip irrelevant steps, apply fixes, re-verify after fixes
4. Provide a final summary with status (RESOLVED / NEEDS MANUAL ACTION)

**Available tools:**

| Tool | Type | Description |
|------|------|-------------|
| `check_adapter` | Diagnostic | Wi-Fi adapter status, SSID, signal |
| `check_wifi_drivers` | Diagnostic | Driver info, supported radio types |
| `check_ip_config` | Diagnostic | IP, gateway, DNS, DHCP status |
| `test_dns_resolution` | Diagnostic | DNS name resolution test |
| `test_internet` | Diagnostic | End-to-end connectivity test |
| `ping_host` | Diagnostic | Ping a specific host |
| `test_bandwidth` | Diagnostic | Download + upload speed test (10MB down, 2MB up via Cloudflare CDN) |
| `toggle_wifi_radio` | Fix | Turn Wi-Fi radio ON/OFF (Windows Radio API) |
| `enable_wifi_adapter` | Fix | Enable a disabled adapter interface |
| `restart_wifi_adapter` | Fix | Full disable+enable cycle |
| `flush_dns_cache` | Fix | Clear DNS resolver cache |
| `set_dns_servers` | Fix | Set custom DNS servers |
| `renew_dhcp_lease` | Fix | Release and renew DHCP lease |

> **Note:** Fix tools require running the agent from an elevated (Run as Administrator) terminal. The agent warns on startup if not running as admin.

---

## Environment Variables

Every variable the shipped code names. **Read by** says where: `library` is
`gaia_core`, so any agent you build reads it; `gaiacpp` is the agent binary,
whose sidecar mode runs under the GAIA daemon.

<!-- BEGIN cpp-env-vars: generated by python util/gen_cpp_doc_tables.py; do not edit by hand -->
| Variable | Read by | Default | What it does |
|---|---|---|---|
| `FIREWORKS_API_KEY` | library, gaiacpp | - | Key for `--provider fireworks` or `AgentConfig::provider = "fireworks"` when no key is configured |
| `GAIACPP_CONFIG` | library, gaiacpp | `%APPDATA%\gaiacpp\config.json`, else `~/.config/gaiacpp/config.json` | gaiacpp's settings file. The file tools refuse to write it |
| `GAIA_AGENT_CHILD` | library | - | Not read. gaiacpp sets it to `1` for every process a tool starts, except with full access, and `gaia skill`, `gaia trust` and `gaia project` refuse to run under it |
| `GAIA_AGENT_MAX_STEPS` | gaiacpp | - | Step limit, as `--max-steps`. `GAIA_MAX_STEPS` wins when both are set |
| `GAIA_AGENT_SURFACE` | gaiacpp | `tui` | The front-end `--stdio` serves, so answers about the GAIA app fit it: `agent_ui`, `cli`, `messaging` or `tui`. The Slack and Discord bridges set `messaging` |
| `GAIA_ALLOWED_PATHS` | library | - | Narrows every folder the tools may use to these absolute paths (`;`-separated on Windows, `:` elsewhere). A path outside is refused without an approval card. When it leaves a chat no folder, every shell command is refused and the reply says why. Set but empty, a relative or missing entry, or full access beside it (`--full-access`, `--yolo`, `"yolo": true`) stops gaiacpp at start; a sidecar run asking for `full_access` gets a 422. `--stdio`'s full access, which keeps the folders, is allowed |
| `GAIA_API_KEY` | library, gaiacpp | - | Endpoint key when neither `AgentConfig::apiKey` nor `apiKeyEnv` names one |
| `GAIA_AUTO_APPROVE_TOOLS` | gaiacpp | off | `1`, `true`, `yes` or `on` runs gated tools and shell commands without asking, except installs, learned-skill changes and folders outside the allowed ones. A person in the Agent UI or terminal UI is no longer asked about shell commands, including ones GAIA can't check; `--mcp` still refuses those without `--full-access` |
| `GAIA_BASE_URL` | library, gaiacpp | - | Endpoint, as `--base-url` and `AgentConfig::baseUrl` |
| `GAIA_BRAVE_SEARCH_URL` | library | `https://api.search.brave.com/res/v1/web/search` | Endpoint `web_search` asks with `BRAVE_API_KEY` once DuckDuckGo turns a search away |
| `GAIA_BROWSER_PANE_DISCOVERY` | library | `<gaiaHome>/run/browser-pane.json` | Path to the Electron browser-pane bridge discovery file (`url` and bearer `token`) |
| `GAIA_BROWSER_PYTHON` | gaiacpp | - | Absolute interpreter with GAIA and Playwright for interactive chats without the desktop browser pane |
| `GAIA_BROWSER_TRACE_LOG` | gaiacpp | - | Path for browser activity logs. Defaults to `<gaiaHome>/logs/browser-actions.jsonl`. Set to `off` or `0` to disable logging. |
| `GAIA_CONFIG_DIR` | library, gaiacpp | - | GAIA's settings folder (`config.json`, `project_trust.json`). Setting it alone leaves agent memory, the daemon and GAIA's own Lemonade Server in their usual locations. Set `GAIA_HOME` to move them too |
| `GAIA_CONFIG_FILE` | library | `$GAIA_CONFIG_DIR/config.json`, else `$GAIA_HOME/config.json` | GAIA's `config.json`, read for the model picked in GAIA |
| `GAIA_CONFIRM_TIMEOUT_MS` | gaiacpp | `600000` (10 minutes) | Daemon sidecar: how long an approval card waits before its call is refused. `--stdio` waits 15 minutes |
| `GAIA_CONTEXT_EVICTION` | library | `auto` | Evict old tool results from a request past half the loaded window: `off`, `on`, or `auto` (on for a local model; an online model with very cheap cached input waits until the window is full). Read at each turn's start |
| `GAIA_CONTEXT_SIZE` | library, gaiacpp | gaiacpp `32768`, library `16384` | Context window in tokens, as `--ctx-size` |
| `GAIA_COPY_TEXT` | gaiacpp | - | Internal to the clipboard writer on Linux and macOS. The agent sets it only for the approved copy command. Setting it in your shell has no effect |
| `GAIA_CPP_BASE_URL` | library, gaiacpp | - | **Deprecated:** the old name of `GAIA_BASE_URL`, read when that is unset. Prints a warning |
| `GAIA_CPP_CTX_SIZE` | library, gaiacpp | - | **Deprecated:** the old name of `GAIA_CONTEXT_SIZE`, read when that is unset. Prints a warning |
| `GAIA_CTX_SIZE` | gaiacpp | - | Context window for local models when no `--ctx-size`, `GAIA_CONTEXT_SIZE`, `GAIA_CPP_CTX_SIZE` or settings file sets one. Takes precedence over the size saved in the GAIA app |
| `GAIA_DAEMON_HOME` | gaiacpp | `$GAIA_HOME/host` | The GAIA daemon's folder, read to ask a running daemon to start a stopped model server |
| `GAIA_DAEMON_PID` | gaiacpp | - | Set by the GAIA daemon: its process id. The sidecar shuts down when that process ends |
| `GAIA_DATA_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA tabular analysis service |
| `GAIA_DEVELOPER_MODE` | gaiacpp | `0` | Set to `1` to enable interactive engineering tools on DeepSeek V4.1 Flash 1214 through Fireworks |
| `GAIA_DYNAMIC_SKILLS` | gaiacpp | configured local embedder | `0` keeps all skill-set bodies in the prompt. Always-on and user-pinned skills stay visible |
| `GAIA_DYNAMIC_SKILLS_TAU` | gaiacpp | `0.20` | Minimum similarity to include a skill-set body on this turn |
| `GAIA_DYNAMIC_TOOLS` | gaiacpp | on | Overrides the saved Dynamic tools switch for new chats. Set to 0 to list every eligible tool from the start. Disabled tools stay unavailable. |
| `GAIA_ENGINEERING_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA engineering service for developer mode |
| `GAIA_ENGINEERING_TOKEN` | gaiacpp | - | Set by the GAIA daemon for its agents. gaiacpp doesn't use it, and removes it from the environment the shells it starts inherit |
| `GAIA_EVAL_MAILBOX` | gaiacpp | - | Evaluation only. Path to an offline mailbox fixture for read access checks and email tools |
| `GAIA_EVICT_KEEP` | library | `3` | Steps back whose tool results stay whole while they fit a quarter of the window |
| `GAIA_EVICT_MIN_BATCH` | library | 15% of the window | Tokens the evictable results must add up to before they go, in one batch |
| `GAIA_EVICT_THRESHOLD` | library | Half the window | Prompt tokens past which old tool results are evicted |
| `GAIA_FAST` | gaiacpp | off | `1` starts a short conversational session with shell, CLI setup and optional search tools |
| `GAIA_FEATURE_TIER` | gaiacpp | `auto` | Tool tier (`auto`, `full`, `compact`), as `--feature-tier` |
| `GAIA_FINAL_CHECK` | gaiacpp | `1` | `0` takes a `-p` run's first answer as given, as `--no-final-check` |
| `GAIA_GAIA_SIDECAR_TOKEN` | gaiacpp | - | Set by the GAIA daemon: the token that starts the sidecar |
| `GAIA_GAIA_SIDECAR_TOKEN_FILE` | gaiacpp | - | Set by the GAIA daemon: a file holding the sidecar token |
| `GAIA_GATEWAY_FILE` | gaiacpp | `$GAIA_HOME/gateway.json` | Where GAIA records which hosted models reason |
| `GAIA_HISTORY_COMPACTION` | library | on | `on` or `off`: summarize a long chat's oldest turns, or drop them. Beats `history_compaction` in GAIA's `config.json`; any other value stops the run |
| `GAIA_HISTORY_FILE` | gaiacpp | unset | The SQLite file a `--stdio` session keeps its conversation in, when `--history-file` is not passed |
| `GAIA_HOME` | library, gaiacpp | `~/.gaia` | GAIA's data folder: memory, sessions, skills, automations |
| `GAIA_HOST_CUSTODY_SECRET` | gaiacpp | - | Set by the GAIA daemon for its agents. gaiacpp doesn't use it, and removes it from the environment the shells it starts inherit |
| `GAIA_HOST_KEYCHAIN_SECRET_FILE` | gaiacpp | - | Set by the GAIA daemon for its agents. gaiacpp doesn't use it: it deletes the file at start and removes the variable from its shells' environment |
| `GAIA_HUB_URL` | library | `https://hub.amd-gaia.ai` | Skill hub for `skills install` |
| `GAIA_LEARNING` | gaiacpp | off | `1`, `true`, `yes` or `on` turns on skill learning, as `--learning` |
| `GAIA_LEARNING_IDLE_SECONDS` | gaiacpp | `60` | Daemon sidecar: quiet seconds before a skill-learning review starts |
| `GAIA_LEMONADE_EMBEDDED` | library, gaiacpp | - | `1` marks `LEMONADE_BASE_URL` and `LEMONADE_API_KEY` as GAIA's own export, so gaiacpp follows GAIA's saved server instead |
| `GAIA_LLM_STREAM_IDLE_TIMEOUT` | library | `120` | Seconds a hosted model's streamed reply may send nothing, keep-alives included, before gaiacpp gives up on it. A local model is not held to it. The Python agent reads it too |
| `GAIA_MAIL_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA read-only mailbox service |
| `GAIA_MAX_HELPERS` | gaiacpp | Sized to the model | Helpers `delegate_task` may run, as `--max-helpers` |
| `GAIA_MAX_STEPS` | library, gaiacpp | gaiacpp `1000`, library `50` | Steps per request, as `--max-steps`; 0 = no limit |
| `GAIA_MAX_TOKENS` | library, gaiacpp | gaiacpp sized from the window, library `4096` | Reply limit in tokens, as `--max-tokens` |
| `GAIA_MCP_IDLE_SECONDS` | gaiacpp | `900` | Seconds an idle sidecar chat keeps its local MCP servers running. The next call restarts the server |
| `GAIA_MEDIA_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA audio decoder for long recordings and videos |
| `GAIA_MEMORY_DB` | library | `$GAIA_HOME/memory.db` | Memory database path |
| `GAIA_MEMORY_DISABLED` | gaiacpp | - | `1` turns memory off, as `--no-memory` |
| `GAIA_MODEL_BROKER_TOKEN` | gaiacpp | - | Set by the GAIA daemon for its agents. gaiacpp doesn't use it, and removes it from the environment the shells it starts inherit |
| `GAIA_MODEL_BROKER_TOKEN_FILE` | gaiacpp | - | Set by the GAIA daemon for its agents. gaiacpp doesn't use it, and removes it from the environment the shells it starts inherit |
| `GAIA_MODEL_ID` | library, gaiacpp, examples | gaiacpp the model GAIA set up, library `Gemma-4-E4B-it-GGUF` | Model, as `-m` |
| `GAIA_NOTIFY_MESSAGE` | gaiacpp | - | Body passed only to the approved desktop notification command |
| `GAIA_NOTIFY_MS` | gaiacpp | - | Duration requested from notify-send on Linux |
| `GAIA_NOTIFY_TITLE` | gaiacpp | - | Title passed only to the approved desktop notification command |
| `GAIA_NO_DOTENV` | gaiacpp | - | Set internally to `1` for isolated Python helpers so they do not load a local .env file |
| `GAIA_NO_LEARNED_SKILLS` | gaiacpp | - | `1`, `true`, `yes` or `on` keeps learned skills out of the prompt |
| `GAIA_POLICY_FILE` | library | `$GAIA_HOME/policy.json` | The network policy file that holds Local only |
| `GAIA_PROJECT_CONTEXT` | gaiacpp | auto | Include trusted repository guidance for hosted Claude (`auto`), for any model (`full`), or for none (`off`). Folder trust and read access still apply. |
| `GAIA_PROJECT_MAP_AUTO_INDEX` | gaiacpp | 0 | Set `1` to start a local code index on the first turn in a trusted repository. The default waits for `search_code`. |
| `GAIA_PROJECT_ROOT` | library | - | Project folder for guidance and imported skills. Defaults to the nearest repository or the chat's working folder. |
| `GAIA_REASONING_BUDGET` | library, gaiacpp | gaiacpp `-p` `32768`, otherwise `0` (none) | Stop a reply that reasons past about this many tokens before acting, as `--reasoning-budget` |
| `GAIA_REASONING_EFFORT` | library, gaiacpp | - | Sent as `reasoning_effort` with every request, as `--effort` |
| `GAIA_RESEND_REASONING` | gaiacpp | `1` under `-p` | `1` sends a reply's reasoning back within the turn in the daemon sidecar too; `0` turns it off |
| `GAIA_SESSION_KIND` | gaiacpp | unset | Keeps a listing beside the history file so a host can show and reopen the `--stdio` session, when `--session-kind` is not passed |
| `GAIA_SHELL_STATE` | library | - | Not a setting: a `ShellSession` never carries it from one command to the next |
| `GAIA_SKILL_AUTOLOAD` | gaiacpp | off | `1` loads strong, trusted skill matches before the turn |
| `GAIA_SKILL_AUTOLOAD_MARGIN` | gaiacpp | `0.03` | Minimum lead over unrelated skills for automatic loading |
| `GAIA_SKILL_AUTOLOAD_TAU` | gaiacpp | `0.40` | Minimum similarity for automatic loading |
| `GAIA_SKILL_DISCOVERY` | gaiacpp | on | `0` hides the skill catalogue and stops filtering, suggestions and automatic loading |
| `GAIA_SKILL_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA skill package service |
| `GAIA_SKILL_SUGGEST` | gaiacpp | configured local embedder | `1` requests suggestions, `0` disables suggestions and automatic loading. Requires memory and a local model |
| `GAIA_SKILL_SUGGEST_TAU` | gaiacpp | `0.37` | Minimum similarity for a skill suggestion |
| `GAIA_STEP_LOG` | gaiacpp | - | Records model and tool calls as JSON Lines. With `stream-json`, also records status messages |
| `GAIA_STREAMING` | library | off | `1` streams replies; the default for `AgentConfig::streaming` |
| `GAIA_TAVILY_SEARCH_URL` | library | `https://api.tavily.com/search` | Endpoint `web_search` asks with `TAVILY_API_KEY` once DuckDuckGo turns a search away |
| `GAIA_TIME_LIMIT` | gaiacpp | `0` (none) | The whole task's time limit in seconds, as `--time-limit` |
| `GAIA_TOOL_RESULT_SUMMARIES` | library | `on` | `off` keeps every large tool result clipped instead of summarizing it (over a quarter of the loaded window, hosted models only) or saving it to a file (over half, or over a quarter on a local model). Read at each turn's start |
| `GAIA_TURN_LOG` | gaiacpp | - | File that `-p` appends one JSON line per run to |
| `GAIA_VAULT_FILE` | library | `~/.gaia/connectors/vault.enc` | GAIA's encrypted credential store, where a saved key is read from |
| `GAIA_WEB_ALLOWED_HOSTS` | library | - | Comma-separated host names the web tools may reach on this machine |
| `GAIA_WEB_FETCH_ALLOW_PRIVATE` | library | - | `1` lets the web tools, and fetchers such as `curl` in shell commands, reach this PC and private network ranges; link-local addresses stay refused by the web tools, and a shell fetch of one still asks |
| `GAIA_WEB_SEARCH_URL` | library | DuckDuckGo | Comma-separated search endpoints `web_search` uses instead |
| `GAIA_WORKSPACE_PYTHON` | gaiacpp | - | Absolute Python interpreter with the installed GAIA workspace guard. Linux only. Commands ask without the guard or bubblewrap |
| `LEMONADE_API_KEY` | library, gaiacpp | - | Endpoint key after `GAIA_API_KEY`; sent only to a loopback address or the server `LEMONADE_BASE_URL` names |
| `LEMONADE_BASE_URL` | library, gaiacpp | `http://localhost:13305/api/v1` | Endpoint when nothing else names one, unless `GAIA_LEMONADE_EMBEDDED` is `1` |
| `LEMONADE_MODEL` | library | - | `LemonadeClient`'s model when its config names none |
| `NO_COLOR` | library, gaiacpp | - | When set and not empty, the console's progress, errors and approval prompts carry no colour codes ([no-color.org](https://no-color.org)). Unset, they are coloured only on a terminal, never into a pipe or a file, and never in a `-p` run whose stdout is not a terminal or that has `--output-format json`. The full-screen terminal UI keeps its own colours |
<!-- END cpp-env-vars -->

**Example — enable streaming for a single run:**
```bash
GAIA_STREAMING=1 ./build/my_agent
```

**Example — point to a remote server:**
```bash
GAIA_BASE_URL=http://192.168.1.50:13305/api/v1 ./build/my_agent
```

**Example — point to Ollama's OpenAI-compatible endpoint:**
```bash
GAIA_BASE_URL=http://localhost:11434/v1 GAIA_MODEL_ID=gemma4:e2b ./build/my_agent
```

The `Agent` constructor applies `GAIA_BASE_URL`, `GAIA_MODEL_ID`, `GAIA_MAX_STEPS`, `GAIA_CONTEXT_SIZE`, `GAIA_MAX_TOKENS` and `GAIA_REASONING_EFFORT` over the config you pass it, so they win over values set in code. The constructor applies `AgentConfig::provider` after these overrides and rejects conflicting hosted endpoints. Call `setConfig()` after construction when your own value must win.


---

## Running Tests

Run the unit test binary directly (no LLM server required):

```bat
build\Release\tests_mock.exe --gtest_color=yes
```

Or via CTest:

```bat
ctest --test-dir build -C Release --output-on-failure
```

> **Note:** Integration tests are not built by default. If you enable them with `-DGAIA_BUILD_INTEGRATION_TESTS=ON`, run the `tests_integration` binary separately with an LLM server running — otherwise CTest will hang on those tests.

---

## Project Structure

```
cpp/
├── CMakeLists.txt     # Build configuration (fetches every dependency)
├── include/gaia/      # Public headers (table below)
├── src/               # The gaia_core library
├── agents/
│   ├── gaiacpp/       # gaiacpp: the general-purpose GAIA agent (CLI, headless, server, sidecar)
│   └── <id>/gaia-agent.yaml  # Packaging manifest per agent (see agents/README.md)
├── examples/          # Demo agents (health, wifi, process, vlm, plan/review, security) and a FetchContent consumer
├── tests/             # GoogleTest unit tests; integration/ needs a model server
│   └── support/include/gaia/testing/mock_llm_server.h  # Mock LLM server, installed as gaia::gaia_testing
├── benchmarks/        # Performance benchmarks
├── packaging/         # Packages agent binaries and the Lemonade release archive
├── cmake/             # Package config, version (read from src/gaia/version.py), skill embedding
├── prebuilt/          # Checksum pins for the prebuilt static OpenSSL
├── third_party/sqlite/  # Vendored SQLite amalgamation (see its README)
└── triplets/          # vcpkg triplets
```

The public headers, and which ones are stable:

<!-- BEGIN cpp-headers: generated by python util/gen_cpp_doc_tables.py; do not edit by hand -->
| Header | Stability | What it holds |
|---|---|---|
| `gaia/agent.h` | Stable | Core Agent class with state machine and execution loop |
| `gaia/agent_events.h` | Experimental | Events the host hands an agent: a finished background job, a changed file, fresh state |
| `gaia/api_server.h` | Experimental | OpenAI-compatible HTTP server that serves any gaia::Agent |
| `gaia/approval_text.h` | Experimental | The words a person reads about a tool call: the approval card, the "always" label, and the one-line narration and preview of a call and its result |
| `gaia/automation_store.h` | Experimental | AutomationStore: scheduled reminders, summaries, alerts and triggers stored in $GAIA_HOME/automations/automations.json |
| `gaia/bash_tools.h` | Experimental | Shell tool callbacks for gaiacpp |
| `gaia/bookmark_tool.h` | Experimental | Saved file and folder bookmarks shared with the Python file index |
| `gaia/browser_pane.h` | Experimental | Native client for GAIA desktop's browser-pane bridge (bridge-server.cjs) |
| `gaia/chunking.h` | Experimental | Text extraction and semantic chunking for GAIA retrieval |
| `gaia/claude_compat.h` | Experimental | Claude model selection and request adaptation for Anthropic's OpenAI compatibility API |
| `gaia/clean_console.h` | Experimental | Clean console output handler for agent examples |
| `gaia/console.h` | Stable | Console output system for agent display |
| `gaia/context_eviction.h` | Experimental | Evict stale tool results from the request sent to the model, before the window fills |
| `gaia/context_load.h` | Experimental | How full a model call left the context, as Lemonade or the online provider counted it |
| `gaia/database.h` | Experimental | SQLite-backed structured persistence for GAIA agents |
| `gaia/document_index.h` | Experimental | DocumentIndex: index documents into page-tagged chunks and retrieve the ones that answer a question |
| `gaia/egress.h` | Experimental | Ask before text a turn read from a private source leaves through a web tool |
| `gaia/file_changes.h` | Experimental | The record of the files one turn changes, so a host can undo the turn |
| `gaia/file_tools.h` | Experimental | Pre-built file I/O tool callbacks for GAIA agents |
| `gaia/gh_policy.h` | Experimental | What a loaded skill's `shell:execute:gh` grant lets a shell command do: the gh entry of BINARY_POLICIES in src/gaia/skills/binaries.py, for gaiacpp |
| `gaia/git_tools.h` | Experimental | Pre-built read-only git tool callbacks for GAIA agents |
| `gaia/history_summary.h` | Experimental | Folding a long chat's older turns into one summary instead of dropping them |
| `gaia/hosted_models.h` | Experimental | Which service answers a model: a local server, or a cloud provider reached directly or through Lemonade |
| `gaia/http_client.h` | Experimental | General-purpose HTTP client for GAIA C++ tools and agents |
| `gaia/ignore.h` | Experimental | Glob matching and .gitignore evaluation for the GAIA C++ agent framework |
| `gaia/json_event_handler.h` | Experimental | JSON-line event output handler for TUI / WebUI integration |
| `gaia/json_utils.h` | Experimental | JSON parsing utilities for agent responses |
| `gaia/keyring.h` | Experimental | Secrets GAIA's Python runtime saved with `keyring` or in its encrypted vault |
| `gaia/lemonade_client.h` | Experimental | HTTP client for the Lemonade inference server |
| `gaia/local_only.h` | Experimental | Local only: the user's network policy, which keeps chats off cloud models |
| `gaia/mcp_client.h` | Experimental | MCP (Model Context Protocol) client for interacting with MCP servers |
| `gaia/mcp_registry.h` | Experimental | MCP server registry |
| `gaia/mcp_stdio_server.h` | Experimental | MCP stdio server that exposes an Agent's tools via JSON-RPC 2.0 |
| `gaia/media_tools.h` | Experimental | `transcribe_audio` and `generate_image` over OpenAI-compatible endpoints |
| `gaia/memory_store.h` | Experimental | MemoryStore: facts, preferences, reminders and past conversations the agent keeps across sessions |
| `gaia/model_registry.h` | Experimental | Model capability registry |
| `gaia/planted_instructions.h` | Experimental | Flags text written to instruct an AI inside content a tool brought in (a file, page, command output, MCP result), the moment the result arrives |
| `gaia/process.h` | Experimental | Cross-platform process execution utility for the GAIA C++ agent framework |
| `gaia/repl.h` | Experimental | Reusable interactive REPL runner for any GAIA agent |
| `gaia/run_budget.h` | Experimental | One turn's run budget: a token limit and a deadline (AgentConfig::maxTurnTokens / maxTurnSeconds) |
| `gaia/scratchpad_tools.h` | Experimental | Temporary chat tables and explicitly approved saved SQLite tables |
| `gaia/secrets.h` | Experimental | Detects credential-shaped text, as the Python agent's memory does |
| `gaia/secure_random.h` | Experimental | Random bytes from the operating system, for ids that must not be guessable |
| `gaia/security.h` | Stable | Security utilities for the GAIA C++ agent framework |
| `gaia/session.h` | Experimental | Persistent session store for agent conversation history |
| `gaia/shell_audit.h` | Experimental | The record of shell commands run with nobody asked first (Full access), kept in the file and line format the Python agent uses (audit_shell_command in src/gaia/security.py) |
| `gaia/shell_guard.h` | Experimental | What a shell command will touch, worked out before it runs |
| `gaia/skill.h` | Experimental | SKILL.md parser, writer, and validator |
| `gaia/skill_library.h` | Experimental | SkillLibrary: finds `SKILL.md` skills, lists them in the prompt and loads them on demand |
| `gaia/skill_overlay.h` | Experimental | The learned overlay on an authored skill: corrections kept in agent memory (the skill_deltas table) and composed over SKILL.md when the skill loads |
| `gaia/skill_sets.h` | Experimental | Declarative skill sets |
| `gaia/skill_signing.h` | Experimental | Verifies a skill bundle's `SIGNATURE.json` as the Python runtime does |
| `gaia/sse_parser.h` | Experimental | SSE (Server-Sent Events) parser for OpenAI-compatible streaming endpoints |
| `gaia/tool_access.h` | Experimental | The one place that says whether a native tool's call reads or changes something |
| `gaia/tool_draft.h` | Experimental | Live drafts of a tool call still being written by the model |
| `gaia/tool_registry.h` | Stable | Tool registry for agent tools |
| `gaia/tool_result_summary.h` | Experimental | Fit a large tool result into the context as a summary, or as a searchable file |
| `gaia/tool_search.h` | Experimental | search_tools: the native counterpart of the Python flagship's tool of the same name |
| `gaia/tui_app.h` | Experimental | Interactive fullscreen TUI for a GAIA agent, built on FTXUI |
| `gaia/tui_markdown.h` | Experimental | Markdown to FTXUI element renderer |
| `gaia/tui_transcript.h` | Experimental | Transcript model for the interactive TUI |
| `gaia/types.h` | Stable | Common types for the GAIA C++ agent framework |
| `gaia/utf8.h` | Experimental | The UTF-8 byte arithmetic the library and gaiacpp share: where a character starts, how to cut text without splitting one, and whether a sequence is valid |
| `gaia/vector_index.h` | Experimental | Flat (brute-force) vector index with persistence |
| `gaia/visible_text.h` | Experimental | `visible()`: shows characters that hide or reorder text, as approval cards do |
| `gaia/wait_condition.h` | Experimental | wait_for_condition: poll a shell command until it exits 0 |
| `gaia/web_tools.h` | Experimental | Web tools: search the web, fetch a page as readable text, and open a link in the browser |
| `gaia/workspace.h` | Experimental | Workspace: the folders an agent may touch |
<!-- END cpp-headers -->

`gaia_core` carries GAIA's release version, and `find_package(gaia_core 0.27)` accepts
any 0.27.x. Which headers are stable, and how to test an agent against
`gaia::gaia_testing` without a model, are in
[C++ integration](../docs/cpp/integration.mdx#versions-and-header-stability).

---

## Architecture

### The Reactive Agent Loop

The core of every GAIA agent is a **reactive loop** in `agent.cpp`. Unlike a script that runs a fixed sequence of commands, the agent calls the LLM after *every* tool result, letting the model reason about what happened and decide what to do next.

```
User query
    │
    ▼
┌──────────────────────┐
│  Call LLM             │◄──────────────────┐
│  (system prompt +     │                   │
│   conversation so far)│                   │
└──────────┬───────────┘                    │
           │                                │
           ▼                                │
   ┌──── Parse JSON ────┐                  │
   │                     │                  │
   │  Has "answer"?      │── yes ──► Done   │
   │                     │                  │
   │  Has "tool"?        │── yes ──► Execute tool ──► Feed result back
   │                     │                  │
   │  Neither?           │── conversational response ──► Done
   └─────────────────────┘
```

Each iteration: **LLM thinks → agent executes → result goes back → LLM thinks again**. The LLM can change its plan at any point based on what it observes.

### How Tools Work

Tools are C++ lambda functions registered with the `ToolRegistry`. Each tool has a name, description (sent to the LLM), a callback, and a parameter schema:

```cpp
toolRegistry().registerTool(
    "check_adapter",                          // name (LLM uses this)
    "Check Wi-Fi adapter status and signal",  // description (LLM reads this)
    [](const gaia::json& args) -> gaia::json { ... },  // callback
    { /* parameter definitions */ }
);
```

When the LLM asks for a tool, the agent looks up the callback and invokes it, then feeds the JSON return value back to the LLM as the next message. How the model asks depends on the model:

- **Native OpenAI tool calling** — the registry is sent as a `tools` array and the model replies with `tool_calls`; results go back as `role: tool` messages carrying `tool_call_id`. Parallel calls in one response all execute. Used automatically for models known to support it (`AgentConfig::nativeToolCalls`).
- **Prompt-JSON fallback** — the model returns `{"tool": "check_adapter", "tool_args": {...}}` in its reply text and results go back as `[Result from check_adapter]:` user turns. Used for every other model.

See the [API Reference](../docs/cpp/api-reference.mdx) for what each protocol sends on the wire.

### Shell Execution (`runShell`)

Most Wi-Fi agent tools delegate to PowerShell via a `runShell()` helper that wraps `_popen()`:

```cpp
std::string runShell(const std::string& cmd) {
    std::string full = "powershell -NoProfile -Command \"& { " + cmd + " } 2>&1\"";
    FILE* pipe = _popen(full.c_str(), "r");
    // ... read stdout into string, return it
}
```

The agent is pure C++ — PowerShell is just the subprocess that runs system commands (`netsh`, `ipconfig`, `Test-NetConnection`, etc.). For complex scripts (like the WinRT Radio API), the tool writes a temp `.ps1` file and executes it via `powershell -File`.

### Custom TUI (`CleanConsole`)

Both example agents use `gaia::CleanConsole` (from `<gaia/clean_console.h>`) for polished terminal output: ANSI colors, word-wrapping, bordered tool output previews, and a bordered final answer section.

The base `CleanConsole` parses structured reasoning prefixes from the LLM output:

- **`FINDING:`** prefix → green label — what the data shows
- **`DECISION:`** prefix → yellow label — what the agent will do next and why

This makes the agent's adaptive behavior visible. A script would just dump command output; the agent shows *why* it's skipping a step, applying a fix, or re-running a check.

---

## Writing Your Own Agent

Subclass `gaia::Agent`, override `getSystemPrompt()` and optionally `registerTools()`, then call `init()` at the end of your constructor:

```cpp
#include <gaia/agent.h>

class MyAgent : public gaia::Agent {
public:
    MyAgent() : Agent(makeConfig()) {
        init();
    }

protected:
    std::string getSystemPrompt() const override {
        return "You are a helpful assistant. Use tools to answer questions.";
    }

    void registerTools() override {
        toolRegistry().registerTool(
            "get_time",
            "Return the current UTC time as a string.",
            [](const gaia::json&) -> gaia::json {
                return {{"time", "2026-02-24T00:00:00Z"}};
            },
            {} // no parameters
        );
    }

private:
    static gaia::AgentConfig makeConfig() {
        gaia::AgentConfig cfg;
        cfg.baseUrl = "http://localhost:13305/api/v1";
        cfg.modelId = "Gemma-4-E4B-it-GGUF";  // or any model on your server
        cfg.maxSteps = 20;
        return cfg;
    }
};

int main() {
    MyAgent agent;
    auto result = agent.processQuery("What time is it?");
    std::cout << result["result"].get<std::string>() << std::endl;
}
```

To connect an MCP server dynamically:

```cpp
agent.connectMcpServer("my_server", {
    {"command", "uvx"},
    {"args", {"my-mcp-package"}}
});
```

All tools exposed by the MCP server are automatically registered under the naming convention `mcp_<server_name>_<tool_name>`.

Each discovered tool is registered with `ToolPolicy::CONFIRM` — the user is asked before it runs — **unless the server proves it read-only** (`annotations.readOnlyHint == true` *and* no state-changing verb in the tool name). MCP tool names are chosen by the server, so a static allowlist can never gate them; this classifier is what stops injected content from driving an `mcp_*_delete_file` call. A headless agent (`silentMode = true`) has no confirmation callback and is therefore denied every gated MCP tool; see the [Security Guide](../docs/cpp/security.mdx) for how to opt in deliberately, including a server entry's `"alwaysAllow"` globs, which pre-approve that server's own tools by name (C++ only; the Python agent ignores the key and keeps asking).

---

## Text Extraction and Chunking

`gaia/chunking.h` turns a file on disk into retrieval-ready chunks:

```cpp
#include <gaia/chunking.h>

// Extract + split in one call (500-token chunks, 100-token overlap by default).
for (const auto& chunk : gaia::chunkFile("notes.md")) {
    index.add(embed(chunk), chunk);
}

// Or split text you already have, with explicit sizes.
gaia::ChunkingConfig config{256, 32};
auto chunks = gaia::splitTextIntoChunks(document, config);
```

The splitter is sentence-aware: it cuts on section headers and paragraph breaks
first, falls back to sentence boundaries for oversized paragraphs, and carries
`chunkOverlap` tokens of context into the next chunk so a fact spanning a
boundary is still retrievable.

**Chunk boundaries match the Python runtime.** The algorithm is a port of
`RAGSDK._split_text_into_chunks` (`src/gaia/rag/sdk.py`), pinned by a parity
test against chunks generated by the Python implementation
(`tests/fixtures/chunking/parity_expected.json`). An index built by one runtime
is directly comparable to one built by the other.

**`extractFile()` doesn't read PDF, DOCX, XLSX or PPTX** — it refuses them by
name rather than returning empty text. `gaia::DocumentIndex` reads PDFs (through
`pdftotext`, PDFKit on a Mac, or its built-in reader) and Office Open XML
(`.docx`, `.xlsx`, `.pptx`, unzipped in-process, with no unzip program) itself; for anything
else, `registerExtractor()` is the hook for linking your own parser:

```cpp
gaia::registerExtractor(".pdf", [](const std::string& path) {
    return myPdfBackend::toText(path);
});
```

Supported out of the box: `.txt`, `.md`, `.markdown`, `.rst`, `.log`, and
common source/markup/config types — `gaia::supportedExtensions()` lists them.

---

## Dependencies

No manual installation needed — CMake fetches these at configure time.

| Library | Version | License | Purpose |
|---------|---------|---------|---------|
| [nlohmann/json](https://github.com/nlohmann/json) | 3.11.3 | MIT | JSON parsing |
| [cpp-httplib](https://github.com/yhirose/cpp-httplib) | 0.67.0 | MIT | HTTP client (LLM API calls) |
| [yaml-cpp](https://github.com/jbeder/yaml-cpp) | 0.8.0 | MIT | `SKILL.md` frontmatter parsing |
| [FTXUI](https://github.com/ArthurSonzogni/FTXUI) | 6.1.9 | MIT | TUI console (optional, `GAIA_BUILD_TUI`) |
| [Google Test](https://github.com/google/googletest) | 1.14.0 | BSD-3 | Unit testing |

**Vendored in-tree** — checked in rather than fetched, so all three platform
builds compile byte-identical sources with the same feature flags:

| Library | Version | License | Purpose |
|---------|---------|---------|---------|
| [SQLite](https://sqlite.org) | 3.53.4 | public domain | Structured persistence (`gaia::Database`), FTS5 full-text search |

SQLite lives in [`third_party/sqlite/`](third_party/sqlite/) and is compiled
directly into `gaia_core`; there is deliberately no `find_package` fallback. See
that directory's README for the compile flags, the upgrade procedure, and why.

**Software Bill of Materials.** [`SBOM.spdx.json`](SBOM.spdx.json) is an SPDX 2.3
inventory of every dependency above plus OpenSSL (optional, from vcpkg or the
system), with versions, licenses, and the SHA256 of each pinned archive. It
describes the archives the build fetches; a build that picks up a system-installed
copy through `find_package` links whatever version that system has. When you
add or bump a `FetchContent_Declare`, a vendored tree, or a `vcpkg.json`
dependency, update the SBOM in the same change: `python util/check_cpp_sbom.py`
fails CI when the two drift.

---

## Relationship to Python GAIA

This C++ library implements the core agent from `src/gaia/agents/base/` of the [GAIA Python package](https://github.com/amd/gaia), and lives alongside it in the same repository under `cpp/`. It keeps the same agent loop, tools and MCP integration; what it leaves out is in the table.

| Feature | Python | C++ |
|---------|--------|-----|
| Agent loop (plan → tool → answer) | ✓ | ✓ |
| Tool registration | ✓ | ✓ |
| MCP client (stdio and HTTP) | ✓ | ✓ |
| JSON parsing with fallbacks | ✓ | ✓ |
| OpenAI-compatible LLM backend | ✓ | ✓ |
| Hosted models (`provider`) | ✓ Fireworks and AMD gateway through Lemonade, Claude | ✓ Fireworks directly, AMD gateway through Lemonade |
| Claude provider | ✓ | Python-only |
| Failed turn names who serves the model | ✓ | ✓ |
| Switch model mid-conversation | ✓ `switch_model()` | ✓ `switchModel()` |
| Conversation saved turn by turn | ✓ `start_session_history()` | ✓ `startSessionHistory()` |
| Ask the user a question mid-turn | ✓ `UserInputToolsMixin` | ✓ `setUserInputCallback()` |
| Tool allow-list | ✓ `tool_scope` | ✓ `setToolScope()` |
| OpenAI-compatible server | ✓ (`gaia api`) | ✓ (`gaiacpp serve`) |
| Document Q&A (RAG) | ✓ | ✓ (`gaia/document_index.h`: keyword, or hybrid with an embedding model) |
| Speech to text | ✓ | ✓ (`transcribe_audio`, through Lemonade) |
| Image generation (Stable Diffusion) | ✓ | ✓ (`generate_image`, through Lemonade) |
| Text to speech, speaker labels | ✓ | Python-only |

---

## License

MIT License — see [LICENSE.md](../LICENSE.md).
Copyright (C) 2025-2026 Advanced Micro Devices, Inc.
