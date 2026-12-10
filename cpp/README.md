# GAIA C++ Agent Framework

<!-- Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

The [GAIA](https://github.com/amd/gaia) C++ agent framework — a native C++17 port of the Python base agent. Part of AMD's open-source AI agent platform for Ryzen AI hardware. See the [Agent UI guide](../docs/guides/agent-ui.mdx) for the consumer desktop experience.

The framework's main product is **`gaiacpp`** ([`agents/gaiacpp/`](agents/gaiacpp/)): the general-purpose GAIA agent as one native binary, and one of the GAIA agent's two harnesses beside the Python `gaiapy`. See the [gaiacpp guide](../docs/cpp/gaia-agent.mdx), its [flags, settings and tools](../docs/cpp/gaiacpp-reference.mdx), [how it works](../docs/cpp/gaiacpp-architecture.mdx), its [wire protocols](../docs/spec/gaiacpp-wire-protocol.mdx), [common tasks](../docs/cpp/gaiacpp-recipes.mdx) and [The two harnesses](../docs/reference/harnesses.mdx).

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

Install Lemonade Server v2026.50.3:

**Windows:**
```powershell
# Download and run the MSI installer
curl -L -o lemonade-server-minimal.msi https://github.com/lemonade-sdk/lemonade/releases/download/v2026.50.3/lemonade-server-minimal.msi
msiexec /i lemonade-server-minimal.msi
```

**Linux (Ubuntu 24.04+):**
```bash
# Install via Launchpad PPA
sudo add-apt-repository ppa:lemonade-team/stable
sudo apt install lemonade-server
```

Or browse all platform options on the [Lemonade v2026.50.3 release page](https://github.com/lemonade-sdk/lemonade/releases/tag/v2026.50.3).

How the server starts depends on the install, and there is no cross-platform
`serve` command — Lemonade removed the `lemonade-server` CLI in 10.7. Windows
starts `LemonadeServer.exe` from the tray icon or the Start menu; Linux runs the
`lemond` systemd unit; macOS installs a LaunchDaemon. On Windows you can also
start one from the repo (this restarts the server and frees its port first):

```powershell
.\installer\scripts\ensure-lemonade-running.ps1 -JobScoped -Port 13305 -NoModel
```

Default model: `Qwen3-4B-GGUF` (configurable via `AgentConfig::modelId`)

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
1. Query memory, disk, and CPU via PowerShell (through `mcp_windows_Shell`)
2. Format a health report and copy it to the clipboard
3. Open Notepad (`Start-Process notepad`)
4. Paste the report with `ctrl+v` (through `mcp_windows_Shortcut`)

Type `quit`, `exit`, or `q` to stop.

> The Windows MCP tools (`mcp_windows_Shell`, `mcp_windows_Shortcut`, …) run PowerShell and drive the desktop, so the agent asks for confirmation before each call. Each call asks: an MCP tool's call can do something different every time, so it is never offered **Always allow**.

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

| Variable | Default | Description |
|----------|---------|-------------|
| `LEMONADE_BASE_URL` | `http://localhost:13305/api/v1` | The default for `AgentConfig::baseUrl`. |
| `GAIA_BASE_URL` | _(unset)_ | LLM server base URL. Overrides `AgentConfig::baseUrl`. `GAIA_CPP_BASE_URL` is the old name and prints a warning. |
| `GAIA_MODEL_ID` | _(unset)_ | Overrides `AgentConfig::modelId`. |
| `GAIA_CONTEXT_SIZE` | _(unset)_ | Context window in tokens. Overrides `AgentConfig::contextSize` (default 16384). `GAIA_CPP_CTX_SIZE` is the old name. |
| `GAIA_MAX_STEPS`, `GAIA_MAX_TOKENS` | _(unset)_ | Override `maxSteps` (0 = no limit) and `maxTokens`. |
| `GAIA_REASONING_EFFORT` | _(unset)_ | Sent as `reasoning_effort` with every request. |
| `GAIA_API_KEY`, `LEMONADE_API_KEY` | _(unset)_ | The endpoint's key when `AgentConfig::apiKeyEnv` names none. `LEMONADE_API_KEY` is sent only to a loopback address or the server `LEMONADE_BASE_URL` names. |
| `GAIA_STREAMING` | _(unset)_ | Set to `1` to enable token streaming without changing code. Overrides the default for `AgentConfig::streaming`. |

**Example — enable streaming for a single run:**
```bash
GAIA_STREAMING=1 ./build/my_agent
```

**Example — point to a remote server:**
```bash
GAIA_BASE_URL=http://192.168.1.50:13305/api/v1 ./build/my_agent
```

The `Agent` constructor applies the `GAIA_*` variables over the config you pass it, so they win over values set in code. Call `setConfig()` after construction when your own value must win. `gaiacpp` reads more variables; see the [gaiacpp reference](../docs/cpp/gaiacpp-reference.mdx#environment-variables).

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
gaia/                           # repo root
└── cpp/
    ├── CMakeLists.txt          # Build configuration (fetches all dependencies)
    ├── include/gaia/
    │   ├── agent.h             # Core Agent class (processQuery, MCP connect)
    │   ├── types.h             # AgentConfig, Message, ToolInfo, ParsedResponse
    │   ├── tool_registry.h     # Tool registration and execution
    │   ├── mcp_client.h        # MCP JSON-RPC client (stdio transport)
    │   ├── json_utils.h        # JSON extraction with multi-strategy fallback
    │   ├── http_client.h       # General HTTP/HTTPS client (GET/POST/streaming)
    │   ├── lemonade_client.h   # Lemonade inference server client (built on HttpClient)
    │   ├── sse_parser.h        # SSE parser for streaming chat completions
    │   ├── console.h           # TerminalConsole / SilentConsole output handlers
    │   ├── clean_console.h     # CleanConsole — polished TUI with colors and word-wrap
    │   └── database.h          # SQLite: Database, Statement, Transaction, Migration
    ├── third_party/
    │   └── sqlite/             # Vendored SQLite amalgamation (see its README)
    ├── src/
    │   ├── agent.cpp           # Agent loop state machine
    │   ├── tool_registry.cpp
    │   ├── http_client.cpp     # HTTP transport (cpp-httplib behind a pimpl)
    │   ├── lemonade_client.cpp # Lemonade client (blocking + SSE streaming)
    │   ├── sse_parser.cpp      # SSE token stream parser
    │   ├── mcp_client.cpp      # Cross-platform subprocess + pipes (Win32 / POSIX)
    │   ├── json_utils.cpp
    │   ├── console.cpp
    │   ├── clean_console.cpp
    │   └── database.cpp
    ├── agents/
    │   ├── gaiacpp/            # gaiacpp — the general-purpose GAIA agent (CLI, headless, server)
    │   └── <id>/gaia-agent.yaml  # Packaging manifest per agent (see agents/README.md)
    ├── packaging/
    │   ├── package_agents.py   # Packages each agent's binary with its manifest and checksum
    │   └── package_lemonade.py # Packages gaiacpp as a Lemonade release archive
    ├── examples/
    │   ├── health_agent.cpp    # Windows System Health Agent (MCP/CUA demo)
    │   ├── wifi_agent.cpp      # Wi-Fi Troubleshooter (registered-tool demo)
    │   └── plan_review_agents.cpp  # Planner + reviewer agents coordinated by the caller
    ├── tests/
    │   ├── support/include/gaia/testing/
    │   │   └── mock_llm_server.h   # Mock LLM server, installed as gaia::gaia_testing
    │   ├── test_agent.cpp
    │   ├── test_tool_registry.cpp
    │   ├── test_tool_draft.cpp
    │   ├── test_json_utils.cpp
    │   ├── test_http_client.cpp
    │   ├── test_lemonade_client.cpp
    │   ├── test_sse_parser.cpp
    │   ├── test_mcp_client.cpp
    │   ├── test_console.cpp
    │   ├── test_clean_console.cpp
    │   ├── test_tool_integration.cpp
    │   ├── test_types.cpp
    │   ├── test_database.cpp
    │   └── integration/
    │       ├── test_main.cpp
    │       ├── test_integration_llm.cpp
    │       ├── test_integration_mcp.cpp
    │       ├── test_integration_wifi.cpp
    │       └── test_integration_health.cpp
    └── cmake/
        ├── gaia_coreConfig.cmake.in  # Package config for find_package consumers
        └── gaia_version.cmake    # Library version, read from src/gaia/version.py
```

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
        cfg.modelId = "Qwen3-4B-GGUF";  // or any model on your server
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

**PDF, DOCX, XLSX and PPTX are out of scope** — they need a document-parsing
backend the native binary deliberately does not link. `extractFile()` refuses
them by name rather than returning empty text, and `registerExtractor()` is the
hook for linking your own parser:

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

This C++ library implements the core agent from `src/gaia/agents/base/` of the [GAIA Python package](https://github.com/amd/gaia), and lives alongside it in the same repository under `cpp/`. It targets the same agent loop semantics and MCP integration, without pulling in Python-only features (audio, RAG, Stable Diffusion, REST API server, etc.).

| Feature | Python | C++ |
|---------|--------|-----|
| Agent loop (plan → tool → answer) | ✓ | ✓ |
| Tool registration | ✓ | ✓ |
| MCP client (stdio) | ✓ | ✓ |
| JSON parsing with fallbacks | ✓ | ✓ |
| OpenAI-compatible LLM backend | ✓ | ✓ |
| Claude provider | ✓ | Python-only |
| OpenAI-compatible server | ✓ (`gaia api`) | ✓ (`gaiacpp serve`) |
| Audio / RAG / Stable Diffusion | ✓ | Python-only |

---

## License

MIT License — see [LICENSE.md](../LICENSE.md).
Copyright (C) 2025-2026 Advanced Micro Devices, Inc.
