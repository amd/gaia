// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacpp — the native GAIA agent.
//
//   gaiacpp                                  Interactive session
//   gaiacpp -p "prompt" [--output-format json]   One headless run (prompt from stdin when omitted)
//   gaiacpp serve [--host H] [--port N]      OpenAI-compatible server (for Lemonade / apps)
//   gaiacpp --stdio                          The GAIA terminal UI's agent child (JSON Lines)
//   gaiacpp acp                              An Agent Client Protocol client's agent (JSON-RPC)

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cwctype>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <mutex>
#include <optional>
#include <random>
#include <map>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <gaia/json_utils.h>
#include <gaia/api_server.h>
#include <gaia/clean_console.h>
#include <gaia/claude_compat.h>
#include <gaia/local_only.h>
#include <gaia/console.h>
#include <gaia/history_summary.h>
#include <gaia/http_client.h>
#include <gaia/mcp_stdio_server.h>
#include <gaia/model_registry.h>
#include <gaia/repl.h>
#include <gaia/secrets.h>
#include <gaia/security.h>
#include <gaia/session.h>
#include <gaia/utf8.h>
#include <gaia/web_tools.h>

#include "acp_server.h"
#include "auto_approve.h"
#include "bash_tools.h"
#include "delegation.h"
#include "embedded_skills.h"
#include "gaia/shell_audit.h"
#include "gaia/security.h"
#include "gaia_agent.h"
#include "context7.h"
#include "gaia_setup.h"
#include "learning.h"
#include "piped_input.h"
#include "result_schema.h"
#include "sidecar.h"
#include "skill_suggester.h"
#include "stdio_server.h"
#include "stoppable_stdin.h"
#include "text_util.h"
#include "settings.h"

#ifdef _WIN32
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <psapi.h>
#else
#include <poll.h>
#include <sys/resource.h>
#include <unistd.h>
#endif

#ifndef GAIACPP_VERSION
#define GAIACPP_VERSION "0.0.0-dev"
#endif

namespace fs = std::filesystem;

namespace {

// GAIA's settings from the environment, read once as gaiacpp starts. Secrets aren't in it.
const gaia::EnvSettings& startupEnv() {
    static const gaia::EnvSettings env = gaia::EnvSettings::read();
    return env;
}

// CPU seconds (user + system) this process used, children not included.
double selfCpuSeconds() {
#ifdef _WIN32
    FILETIME c, e, k, u;
    if (!GetProcessTimes(GetCurrentProcess(), &c, &e, &k, &u)) return -1;
    auto secs = [](const FILETIME& f) {
        return static_cast<double>((static_cast<unsigned long long>(f.dwHighDateTime) << 32) |
                                   f.dwLowDateTime) / 1e7;
    };
    return secs(k) + secs(u);
#else
    struct rusage ru {};
    if (getrusage(RUSAGE_SELF, &ru) != 0) return -1;
    return static_cast<double>(ru.ru_utime.tv_sec + ru.ru_stime.tv_sec) +
           static_cast<double>(ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) / 1e6;
#endif
}

// This process's own peak resident memory in MB (children not included).
double selfPeakRssMb() {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pmc{};
    if (!GetProcessMemoryInfo(GetCurrentProcess(), &pmc, sizeof(pmc))) return -1;
    return static_cast<double>(pmc.PeakWorkingSetSize) / (1024.0 * 1024.0);
#elif defined(__linux__)
    // VmHWM, not ru_maxrss: Linux keeps ru_maxrss across exec, so it holds the launcher's peak.
    std::ifstream status("/proc/self/status");
    std::string line;
    while (std::getline(status, line)) {
        if (line.rfind("VmHWM:", 0) == 0) return std::strtod(line.c_str() + 6, nullptr) / 1024.0;
    }
    return -1;
#else
    struct rusage ru {};
    if (getrusage(RUSAGE_SELF, &ru) != 0) return -1;
#ifdef __APPLE__
    return static_cast<double>(ru.ru_maxrss) / (1024.0 * 1024.0);  // bytes on macOS
#else
    return static_cast<double>(ru.ru_maxrss) / 1024.0;  // kilobytes elsewhere
#endif
#endif
}

constexpr const char* kFireworksUrl = "https://api.fireworks.ai/inference/v1";

struct Cli {
    enum class Mode { Interactive, Print, Serve, Mcp, Stdio, Acp } mode = Mode::Interactive;
    // An app drives the agent over the stdio protocol; `acp` wraps that protocol.
    bool appChild() const { return mode == Mode::Stdio || mode == Mode::Acp; }
    std::optional<std::string> prompt;
    std::string promptFile;
    std::optional<std::string> appendSystemPrompt;  // --append-system-prompt
    std::string appendSystemPromptFile;              // --append-system-prompt-file
    std::string historyFile;                         // --history-file PATH (stdio)
    std::string sessionKind;                         // --session-kind KIND (stdio)
    std::string resume;                              // --resume ID
    bool resumeGiven = false;                        // --resume was passed, even empty
    bool continueLast = false;                       // --continue
    std::string jsonSchema;                          // --json-schema FILE|JSON
    bool noSessionPersistence = false;               // --no-session-persistence
    std::string outputFormat = "text";
    bool quiet = false;  // -p --quiet: no step trace on stderr, only the record/answer
    std::string model;
    std::string baseUrl;
    std::string provider;
    bool useClaude = false;
    std::string claudeModel;
    std::string apiKeyEnv;
    std::optional<std::string> apiKeyHeader;  // "" resets a settings-file apiKeyHeader to Bearer
    std::string nativeTools;
    std::string featureTier;
    std::string promptSize;
    std::string cwd;
    std::string mcpConfig;
    size_t mcpToolLimit = 0;  // Zero leaves the configured tool set intact.
    size_t chunkSize = 500;
    std::optional<size_t> chunkOverlap;
    size_t maxIndexedFiles = 0;
    size_t maxTotalChunks = 0;
    size_t maxChunks = 0;  // No additional ceiling on document retrieval.
    std::string embeddingModel;
    std::string visionModel;
    std::string transcribeModel;
    std::string imageModel;
    std::string effort;
    std::string configFile;
    std::string host = "127.0.0.1";
    std::string serveKeyEnv;
    std::vector<std::string> allowedOrigins;
    int port = 8200;
    int maxSteps = 0;
    int ctxSize = 0;
    int maxTokens = 0;
    int reasoningBudget = -1;  // -1 = not given
    int timeLimit = -1;        // -1 = not given
    bool noFinalCheck = false;
    bool noResendReasoning = false;
    bool resendAcrossRequests = false;
    int maxHelpers = -1;  // -1 = not given
    gaia::ChatLaunch chat;
    bool skipPermissions = false;
    bool preApproveTools = false;  // GAIA_AUTO_APPROVE_TOOLS, read at startup
    bool yes = false;
    bool noWeb = false;
    bool bareWeb = false;  // --bare: no web_search/web_fetch, shell fetches still allowed
    bool noSkills = false;
    bool noLearnedSkills = false;
    bool learning = false;
    bool noMemory = false;
    bool noDocuments = false;
    bool noVision = false;
    bool noBrowser = false;
    gaia::WebRequestLimits webLimits;
    bool noFileTools = false;
    bool noScratchpad = false;
    std::string filesystemIndexPath;
    std::string scratchpadDbPath;
    bool noStepList = false;
    bool noImageGeneration = false;
    bool enableImageEditing = false;
    bool enable3dTools = false;
    bool noAudioGeneration = false;
    bool noMedia = false;
    bool noFullModelServer = false;
    bool screenshots = false;
    bool fullAccess = false;
    bool acceptEdits = false;
    bool workspace = false;
    bool denyGated = false;
    bool verbose = false;
    std::vector<std::string> indexPaths;
    std::vector<std::string> libraryDocuments;
    std::vector<std::string> watchDirs;
    std::vector<std::string> allowDirs;
    std::vector<std::string> disallowedTools;
    std::vector<std::string> allowedTools;
    std::optional<double> maxTurnSeconds;
    std::optional<long long> maxTurnTokens;
    std::string skillManifest, skillSet;
    bool showPrompts = false;
    bool stats = false;
    bool trace = false;
    bool debug = false;
    bool apiRequest = false;
    bool questions = false;
    bool dev = false;
    bool exposeToolRoutes = false;
};

void printUsage() {
    std::cout <<
        "gaiacpp " GAIACPP_VERSION " — GAIA agent (native)\n\n"
        "Usage:\n"
        "  gaiacpp [options]                    Interactive session\n"
        "  gaiacpp -p [PROMPT] [options]        One headless run; PROMPT or stdin, or both:\n"
        "                                        git diff | gaiacpp -p \"Review this\"\n"
        "  gaiacpp serve [options]              OpenAI-compatible server\n"
        "  gaiacpp --mcp [options]              MCP server on stdin/stdout: the tools,\n"
        "                                        for another program's agent to call\n"
        "  gaiacpp --stdio [options]            Agent child of the GAIA terminal UI:\n"
        "                                        queries in, JSON Lines events out\n"
        "  gaiacpp acp [options]                Agent Client Protocol on stdin/stdout, for\n"
        "                                        Open WebUI, Zed and other ACP clients\n"
        "  gaiacpp skills list|install DIR|NAME[@VER] [--allow-experimental]|remove NAME\n"
        "                                        Manage installed skills (hub or folder)\n"
        "  gaiacpp models list|pull NAME [--checkpoint C --recipe R]\n"
        "                                        Lemonade models; takes --base-url,\n"
        "                                        --provider, --api-key-env, --config\n\n"
        "Model:\n"
        "  -m, --model ID            Model id (env GAIA_MODEL_ID; default the model GAIA\n"
        "                            picked: last_model, then default_model, in\n"
        "                            ~/.gaia/config.json; a Fireworks pick runs on\n"
        "                            Fireworks with the key saved in GAIA)\n"
        "  --base-url URL            OpenAI-compatible endpoint (env GAIA_BASE_URL,\n"
        "                            LEMONADE_BASE_URL; default GAIA's own model server)\n"
        "  --use-claude              Send chat directly to Anthropic using ANTHROPIC_API_KEY\n"
        "  --claude-model ID         Claude model for --use-claude (default claude-sonnet-5)\n"
        "  --provider NAME           lemonade (default) or fireworks (key from\n"
        "                            FIREWORKS_API_KEY, else the one saved in GAIA)\n"
        "  --api-key-env VAR         Variable holding the endpoint key (default\n"
        "                            GAIA_API_KEY, then LEMONADE_API_KEY)\n"
        "  --api-key-header NAME     Send the key as 'NAME: <key>' instead of\n"
        "                            'Authorization: Bearer <key>' (e.g. api-key;\n"
        "                            \"\" for Bearer)\n"
        "  --native-tools MODE       auto | always | never (OpenAI tool calls)\n"
        "  --feature-tier TIER       auto | full | compact: compact offers fewer tools\n"
        "                            for a shorter prompt (env GAIA_FEATURE_TIER)\n"
        "  --prompt-size SIZE        short | full | auto: short keeps the safety rules and\n"
        "                            drops the long working and style guidance, for a small\n"
        "                            window, a small model or an app with its own style.\n"
        "                            Fewer tools are listed; call_tool reaches the rest.\n"
        "                            auto (the default) is short for a small model, and\n"
        "                            in a window under 16384.\n"
        "                            Add --allowed-tools for the smallest prompt\n"
        "                            (settings \"promptSize\")\n"
        "  --ctx-size N              Context window to load the model with\n"
        "  --max-tokens N            Max tokens per reply (default: sized from the\n"
        "                            window the model is loaded with)\n"
        "  --temperature T           Sampling temperature (0 to 2)\n"
        "  --top-p P                 Nucleus probability (0 to 1)\n"
        "  --top-k K                 Candidate token count (0 disables the limit)\n"
        "  --min-p P                 Minimum relative probability (0 to 1)\n"
        "  --repeat-penalty N        Repetition penalty (1 is neutral)\n"
        "  --thinking MODE           on | off | auto (model default), instead of --effort\n"
        "  --reasoning-budget N      Stop a reply whose reasoning passes about N tokens\n"
        "                            before any tool call or answer, and ask the model to\n"
        "                            act (0 = no budget; default 32768 with -p, none\n"
        "                            otherwise; env GAIA_REASONING_BUDGET)\n"
        "  --time-limit SECONDS      The whole task's time limit: the model is told, hears\n"
        "                            at half and 80% of it, tools are cut to it, and the run\n"
        "                            stops for a closing answer just before (0 = none, the\n"
        "                            default; env GAIA_TIME_LIMIT)\n"
        "  --max-minutes N           The same limit in whole minutes, as gaiacode takes it\n"
        "  --no-final-check          With -p, take the first answer as given: don't send it\n"
        "                            back once to be checked against the task (env\n"
        "                            GAIA_FINAL_CHECK=0)\n"
        "  --no-resend-reasoning     Don't send a reply's reasoning back with it for the rest\n"
        "                            of the turn (sent only when the server returned it; env\n"
        "                            GAIA_RESEND_REASONING=0)\n"
        "  --resend-reasoning-across-requests\n"
        "                            With --stdio, also send reasoning on following turns\n"
        "                            to the same model. Kept in memory until a chat reset or\n"
        "                            model switch. Requires memory and within-turn reasoning.\n"
        "  --effort LEVEL            Reasoning effort sent with every agent request as\n"
        "                            reasoning_effort: a word the model takes, such as\n"
        "                            low or high; the levels differ by model, and one\n"
        "                            it refuses ends the run with the levels it takes\n"
        "                            (env GAIA_REASONING_EFFORT; default: not sent)\n"
        "Run:\n"
        "  -p, --print [PROMPT]      Headless: answer on stdout, exit 0/1 (pass -- before\n"
        "                            a flag-shaped prompt). Text piped in goes to the model\n"
        "                            with the prompt; with no prompt, it is the prompt\n"
        "  --prompt-file FILE        Read the prompt from FILE (not with an inline PROMPT)\n"
        "  --append-system-prompt TEXT\n"
        "                            Add TEXT to the end of the agent's own instructions,\n"
        "                            apart from the task (settings file\n"
        "                            \"appendSystemPrompt\"; -p only)\n"
        "  --append-system-prompt-file FILE\n"
        "                            The same, read from FILE\n"
        "  --history-file PATH       Keep this --stdio session's conversation in PATH and\n"
        "                            carry on from what is already there (GAIA_HISTORY_FILE)\n"
        "  --session-kind KIND       Also keep a listing beside --history-file, so a host can\n"
        "                            show and reopen the session: chat, or another word a\n"
        "                            host hides by default (GAIA_SESSION_KIND)\n"
        "  --resume ID               Carry on the saved session ID: its conversation comes\n"
        "                            first. Every -p run saves one; --output-format json\n"
        "                            reports it as session_id\n"
        "  --continue                Carry on the last session saved in this folder\n"
        "  --json-schema FILE|JSON   The answer must be JSON meeting this JSON Schema (a\n"
        "                            file, or the schema itself): returned as\n"
        "                            structured_result, else the run fails\n"
        "  --no-session-persistence  Don't save this run's session (no session_id)\n"
        "  --verbose                 Include conversation in JSON or stream-json result\n"
        "  --output-format FMT       text (default), json, or stream-json (step and\n"
        "                            status lines, then the final record)\n"
        "  --quiet                   With -p: no step trace on stderr, only the answer/record\n"
        "  -y, --yes                 Download the model without asking when it is not\n"
        "                            on disk (otherwise asked; refused with no terminal)\n"
        "  --cwd DIR                 Work in DIR\n"
        "  --max-steps N             Step budget (default 1000; 0 = no limit)\n"
        "  --max-turn-seconds S      End a turn once it has run S seconds (decimals allowed;\n"
        "                            0 = no limit; settings \"maxTurnSeconds\"). The result\n"
        "                            is incomplete, with stop_reason time_limit_reached\n"
        "  --max-turn-tokens N       End a turn once its model calls have used N tokens\n"
        "                            (0 = no limit; settings \"maxTurnTokens\"); stop_reason\n"
        "                            token_limit_reached\n"
        "  --max-helpers N           Read-only helpers delegate_task runs at once. Default:\n"
        "                            what the model serves (its slot count up to 4 locally,\n"
        "                            8 on a cloud model). 0 turns the tool off\n"
        "                            (env GAIA_MAX_HELPERS)\n"
        "  --mcp-tool-limit N        Disable MCP servers together if they exceed N tools\n"
        "  --mcp-config FILE         Connect the MCP servers in FILE (mcp.json) instead\n"
        "                            of the ones connected in GAIA\n"
        "  --vision-model ID         Model analyze_image uses (default: the main model)\n"
        "  --transcribe-model ID     Whisper model for transcribe_audio (e.g. Whisper-Base on Lemonade)\n"
        "  --image-model ID          Override the image model (default: image_model in config.json, else SDXL-Turbo); also enables image tools on compact models\n"
        "  --embedding-model ID      Embedding model for document search (default with\n"
        "                            --provider fireworks; otherwise keyword search)\n"
        "  --config FILE             Settings file (default $GAIACPP_CONFIG, else\n"
        "                            $XDG_CONFIG_HOME/gaiacpp/config.json or\n"
        "                            ~/.config/gaiacpp/config.json when present;\n"
        "                            %APPDATA%\\gaiacpp\\config.json on Windows)\n"
        "  --no-web                  No web access: leave out web_search/web_fetch and refuse shell fetches\n"
        "  --no-skills               Leave out installed SKILL.md skills (a skill set named by\n"
        "                            --skill-manifest / --skill-set still loads)\n"
        "  --skill-manifest FILE     A gaia-agent.yaml whose skills: and skill_sets: load at start\n"
        "                            (experimental; \"skillManifest\" in the settings file)\n"
        "  --skill-set NAME          Which of its skill_sets to load (\"skillSet\"); default: the\n"
        "                            manifest's default_skill_set\n"
        "  --no-learned-skills       Run skills as written, without corrections saved in memory\n"
        "  --learning                As the daemon's sidecar: while idle, suggest skill corrections\n"
        "                            from what you typed; nothing applies until you approve it\n"
        "                            (also GAIA_LEARNING=1). Off by default\n"
        "  --no-memory               Don't remember or recall facts across sessions\n"
        "                            (env GAIA_MEMORY_DISABLED=1)\n"
        "  --no-documents            No document search: leave out index_document, query_documents\n"
        "                            and code search, and never load the embedding model\n"
        "  --no-browser              Omit interactive browser tools. Use --no-web to block web access.\n"
        "  --browser-timeout SECONDS  Deadline for a direct fetch or download, including redirects (1-30)\n"
        "  --browser-max-download-size BYTES  Limit a saved download to 1-104857600 bytes\n"
        "  --browser-rate-limit-ms MS  Minimum interval per host for fetch and download (1-30000, default 1000)\n"
        "  --no-file-tools           Omit file read, edit, write, search, listing and bookmark tools.\n"
        "                            Shell, document and data tools still follow workspace permissions.\n"
        "  --no-scratchpad           Omit the scratchpad table tools\n"
        "  --filesystem-index-path FILE  Bookmark database for an interactive or --stdio chat\n"
        "  --scratchpad-db-path FILE     Saved table database for an interactive or --stdio chat\n"
        "  --no-step-list            Omit the task plan tool in stdio and desktop sessions\n"
        "  --enable-sd-edit-tools    Allow local image edits and upscaling with installed image models\n"
        "  --enable-3d-tools         Allow local image-to-GLB with installed TRELLIS and image tools\n"
        "  --no-image-generation     Disable image generation and its model and history tools\n"
        "  --no-audio-generation     Disable audio generation while keeping transcription available\n"
        "  --no-media                Disable image generation, audio generation and transcription\n"
        "  --no-vision               No image reading: leave out analyze_image and refuse image\n"
        "                            attachments (for a text-only chat model)\n"
        "  --no-full-model-server    Load the chat model with one slot instead of three, which\n"
        "                            frees about 1 GB (GAIA's light and balanced modes)\n"
        "  --screenshots             Offer take_screenshot (off by default: privacy)\n"
        "  --disallowed-tools TOOLS  Tools the agent may not see or call, comma- or\n"
        "                            space-separated, with * globs (e.g. 'web_*,mcp_github_*').\n"
        "                            Repeatable. A name that matches no tool is an error\n"
        "  --allowed-tools TOOLS     The only tools the agent may see or call, written as for\n"
        "                            --disallowed-tools. Any other tool, including one an MCP\n"
        "                            server or skill adds later, is withheld; a tool both lists\n"
        "                            name is withheld. Repeatable; with \"allowedTools\" in\n"
        "                            the settings file, it narrows that list\n"
        "  --chunk-overlap N         Shared tokens between passages (default 20% of chunk size)\n"
        "  --chunk-size N            Target estimated tokens per document passage (default 500)\n"
        "  --max-indexed-files N     Retain up to N documents (least recently used evicted first)\n"
        "  --max-total-chunks N      Retain up to N passages across all indexed documents\n"
        "  --max-chunks N            Cap returned document passages per query (default automatic)\n"
        "  --index PATH              Index a document or folder before chatting (repeatable)\n"
        "  --library-document FILE   List an available file without indexing it (repeatable)\n"
        "  --watch DIR               Refresh this folder before each turn (repeatable)\n"
        "  --allow-dir DIR           Also let the tools use DIR (repeatable). By default\n"
        "                            they are confined to the working directory. A -p run\n"
        "                            is confined only once this names a folder\n"
        "  --full-access             Let the tools reach any path the user can, and run\n"
        "                            shell commands GAIA can't check (scripts, python, make).\n"
        "                            A -p run has this unless --allow-dir, GAIA_ALLOWED_PATHS\n"
        "                            or --accept-edits narrows it\n"
        "  --dangerously-skip-permissions\n"
        "                            Run gated tools (shell, writes, web) without asking.\n"
        "                            -p does this on its own, and also runs shell commands\n"
        "                            GAIA can't check. --mcp denies gated tools without it;\n"
        "                            serve runs them either way. Both need --full-access\n"
        "                            for those commands.\n"
        "  --deny-gated              With -p: refuse tools that require approval, including edits\n"
        "  --accept-edits            With --stdio or acp: file edits inside the working directory\n"
        "                            run without asking and every other gated tool still\n"
        "                            asks. With -p: only those edits run and every other\n"
        "                            gated tool is refused\n"
        "  --yolo                    --full-access and --dangerously-skip-permissions:\n"
        "                            nothing asks and nothing is confined (with --stdio:\n"
        "                            only a command GAIA can't check asks; the tools stay\n"
        "                            in the folder). Only in a sandbox you can throw away.\n"
        "                            Settings file \"yolo\": true\n"
        "                            does the same for -p runs\n"
        "  --bare                    No web tools, --no-vision, --no-memory, --no-documents,\n"
        "                            --no-skills: only the model, files and the shell, as an\n"
        "                            unattended benchmark run wants. Shell commands keep the\n"
        "                            network; add --no-web to refuse it. Settings file\n"
        "                            \"bare\": true does the same for -p runs\n"
        "Serve:\n"
        "  --host H                  Bind address (default 127.0.0.1)\n"
        "  --port N                  Port (default 8200; 0 = any free port)\n"
        "  --server-key-env VAR      Require 'Authorization: Bearer $VAR' from clients (required)\n"
        "  --allow-origin ORIGIN     Allow a browser origin (repeatable)\n"
        "  --expose-tool-routes      Enable POST /v1/tools/:name (direct tool runs)\n"
        "Stdio (the terminal UI passes these):\n"
        "  --full-access             With --stdio: approval prompts off. The tools stay\n"
        "                            inside the working directory and --allow-dir, and a\n"
        "                            shell command GAIA can't check still asks\n"
        "  --workspace               Allow ordinary edits and supported sandboxed commands in the start folder.\n"
        "  --api-request             With --stdio, read one structured API request on stdin\n"
        "  --stdio-questions         Let a live stdio host answer clarification questions\n"
        "  --dev                     Step-by-step status events, debug lines on stderr\n"
        "Other:\n"
        "  --show-prompts            Display model messages (can contain private data)\n"
        "  --stats, --show-stats     Show elapsed time and token counts per model call\n"
        "  --trace                   Save step timings to GAIA_HOME/traces or use GAIA_STEP_LOG\n"
        "  --debug, -v/--version, -h/--help\n\n"
        "Environment: GAIA_BASE_URL, GAIA_MODEL_ID, GAIA_API_KEY, LEMONADE_BASE_URL,\n"
        "LEMONADE_API_KEY, FIREWORKS_API_KEY (with --provider fireworks),\n"
        "GAIA_REASONING_EFFORT.\n";
}

// Set while `acp` serves sessions: a bad setting is that request's error, not the process's exit.
bool usageErrorsThrow = false;

[[noreturn]] void usageError(const std::string& msg) {
    if (usageErrorsThrow) throw std::invalid_argument(msg);
    std::cerr << "gaiacpp: " << msg << "\nRun 'gaiacpp --help' for usage.\n";
    std::exit(2);
}

int toInt(const std::string& flag, const std::string& v) {
    try {
        size_t used = 0;
        const int n = std::stoi(v, &used);
        if (used != v.size()) throw std::invalid_argument(v);
        return n;
    } catch (const std::exception&) {
        usageError(flag + " needs a whole number, got '" + v + "'");
    }
}

int toPositiveInt(const std::string& flag, const std::string& v) {
    const int n = toInt(flag, v);
    if (n <= 0) usageError(flag + " needs a whole number above 0, got '" + v + "'");
    return n;
}

// A step limit: a whole number, 0 meaning no limit (kept as the largest int, so the loop's
// arithmetic stays as it is).
int toStepLimit(const std::string& flag, const std::string& v) {
    const int n = toInt(flag, v);
    if (n < 0) usageError(flag + " needs a whole number, 0 for no limit, got '" + v + "'");
    return n == 0 ? (std::numeric_limits<int>::max)() : n;
}

int toHelperCount(const std::string& flag, const std::string& v) {
    const int n = toInt(flag, v);
    if (n < 0 || n > 64) usageError(flag + " needs a whole number from 0 to 64, got '" + v + "'");
    return n;
}

// GAIA_MAX_HELPERS, or -1 when it is not set.
int maxHelpersFromEnv() {
    const std::string& v = startupEnv()[gaia::Setting::MaxHelpers];
    return v.empty() ? -1 : toHelperCount("GAIA_MAX_HELPERS", v);
}

// GAIA_CONTEXT_SIZE (or the older GAIA_CPP_CTX_SIZE), or 0 when neither is set.
int contextSizeFromEnv(bool allowDeprecated = true) {
    for (const gaia::Setting s : {gaia::Setting::ContextSize, gaia::Setting::CppCtxSize}) {
        if (s == gaia::Setting::CppCtxSize && !allowDeprecated) break;
        const std::string& v = startupEnv()[s];
        if (!v.empty()) return toPositiveInt(gaia::settingName(s), v);
    }
    return 0;
}

bool validTemperature(double t) { return std::isfinite(t) && t >= 0.0 && t <= 2.0; }

// --max-turn-seconds: what "maxTurnSeconds" takes, 0 (no limit) to 1e9.
double toTurnSeconds(const std::string& flag, const std::string& v) {
    double s = std::numeric_limits<double>::quiet_NaN();
    try {
        size_t used = 0;
        s = std::stod(v, &used);
        if (used != v.size()) s = std::numeric_limits<double>::quiet_NaN();
    } catch (const std::exception&) {
    }
    // A comparison, not isfinite: it refuses NaN and infinity too.
    if (!(s >= 0.0 && s <= 1e9)) {
        usageError(flag + " needs a number of seconds from 0 (no limit) to 1e9, got '" + v + "'");
    }
    return s;
}

// --max-turn-tokens: what "maxTurnTokens" takes, a whole number, 0 for no limit.
long long toTurnTokens(const std::string& flag, const std::string& v) {
    try {
        size_t used = 0;
        const long long n = std::stoll(v, &used);
        if (used == v.size() && n >= 0) return n;
    } catch (const std::exception&) {
    }
    usageError(flag + " needs a whole number of tokens, 0 for no limit, got '" + v + "'");
}

double toSamplingNumber(const std::string& flag, const std::string& v, int limit) {
    double t = std::numeric_limits<double>::quiet_NaN();
    try {
        size_t used = 0;
        t = std::stod(v, &used);
        if (used != v.size()) t = std::numeric_limits<double>::quiet_NaN();
    } catch (const std::exception&) {
        t = std::numeric_limits<double>::quiet_NaN();
    }
    if (!std::isfinite(t) || t < 0 || (limit && t > limit)) {
        const std::string range = limit ? "from 0 to " + std::to_string(limit) : "at least 0";
        usageError(flag + " needs a number " + range + ", got '" + v + "'");
    }
    return t;
}

std::string toEffort(const std::string& flag, const std::string& v) {
    if (v.empty() || !gaia::validReasoningEffort(v)) {
        usageError(flag + " needs one word such as low or high, got '" + v + "'");
    }
    return v;
}

// True when a token looks like a CLI option (`-x`, `--flag`, `--flag=value`, or `--`), so `-p`
// leaves it to the flag parser instead of consuming it as a prompt.
bool looksLikeOption(const std::string& s) {
    if (s == "--") return true;
    if (s.size() == 2 && s[0] == '-' && std::isalpha(static_cast<unsigned char>(s[1]))) return true;
    if (s.size() >= 3 && s[0] == '-' && s[1] == '-' && std::isalpha(static_cast<unsigned char>(s[2]))) {
        for (size_t i = 3; i < s.size(); ++i) {
            const unsigned char c = static_cast<unsigned char>(s[i]);
            if (c == '=') return true;
            if (!std::isalnum(c) && c != '-' && c != '_') return false;
        }
        return true;
    }
    return false;
}

// --yolo: every approval answered and the folder confinement lifted.
void applyYolo(Cli& cli) {
    cli.fullAccess = true;
    cli.skipPermissions = true;
}

// Comma- or space-separated tool names or globs, as the Python agent's --disallowed-tools takes.
void addToolPatterns(std::vector<std::string>& out, const std::string& value, const std::string& flag) {
    const size_t before = out.size();
    std::string cur;
    for (const char c : value + ",") {
        if (c == ',' || std::isspace(static_cast<unsigned char>(c))) {
            if (!cur.empty()) out.push_back(cur);
            cur.clear();
        } else {
            cur += c;
        }
    }
    if (out.size() == before) usageError(flag + " needs at least one tool name");
}

// --bare: none of the features that reach past the model, the files and the shell. The shell
// keeps the network (that is --no-web's job), so a task that downloads still can.
void applyBare(Cli& cli) {
    cli.bareWeb = true;
    cli.noVision = true;
    cli.noMemory = true;
    cli.noDocuments = true;
    cli.noSkills = true;
}

Cli parseArgs(int argc, char** argv) {
    Cli cli;
    auto need = [&](int& i, const std::string& flag) -> std::string {
        if (i + 1 >= argc) usageError(flag + " needs a value");
        return argv[++i];
    };
    auto databasePath = [](const std::string& raw, const std::string& flag) {
        const auto file = fs::path(raw);
        const auto ext = gaia::detail::lowerAscii(file.extension().u8string());
        const bool network = raw.size() >= 2 && raw.find_first_not_of("/\\") >= 2;
        if (!file.is_absolute() || network ||
            file.relative_path().u8string().find_first_of("\r\n:") != std::string::npos ||
            std::find(file.begin(), file.end(), fs::path("..")) != file.end() ||
            (ext != ".db" && ext != ".sqlite" && ext != ".sqlite3")) {
            usageError(flag + " needs an absolute local .db, .sqlite or .sqlite3 file");
        }
        return file.lexically_normal().u8string();
    };
    std::string modeFlag;
    auto setMode = [&](Cli::Mode mode, const std::string& flag) {
        if (cli.mode != Cli::Mode::Interactive && cli.mode != mode) {
            usageError(modeFlag + " and " + flag + " are different ways to run gaiacpp: pick one");
        }
        cli.mode = mode;
        modeFlag = flag;
    };
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "--") {
            for (++i; i < argc; ++i) {
                if (cli.mode == Cli::Mode::Print && !cli.prompt) {
                    cli.prompt = argv[i];
                } else {
                    usageError(std::string("unknown argument '") + argv[i] + "'");
                }
            }
            break;
        }
        if (a == "-h" || a == "--help") { printUsage(); std::exit(0); }
        else if (a == "-v" || a == "--version") { std::cout << "gaiacpp " GAIACPP_VERSION "\n"; std::exit(0); }
        else if (a == "serve" && i == 1) setMode(Cli::Mode::Serve, a);
        else if (a == "acp" && i == 1) setMode(Cli::Mode::Acp, a);
        else if (a == "-p" || a == "--print") {
            setMode(Cli::Mode::Print, a);
            if (!cli.prompt && i + 1 < argc && !looksLikeOption(argv[i + 1])) cli.prompt = argv[++i];
        }
        else if (a == "--mcp") setMode(Cli::Mode::Mcp, a);
        else if (a == "--stdio") setMode(Cli::Mode::Stdio, a);
        else if (a == "--verbose") cli.verbose = true;
        else if (a == "--deny-gated") cli.denyGated = true;
        else if (a == "--accept-edits") cli.acceptEdits = true;
        else if (a == "--workspace") cli.workspace = true;
        else if (a == "--api-request") cli.apiRequest = true;
        else if (a == "--stdio-questions") cli.questions = true;
        else if (a == "--dev") cli.dev = true;
        else if (a == "--use-claude") cli.useClaude = true;
        else if (a == "--claude-model") cli.claudeModel = need(i, a);
        else if (a == "--prompt-file") { setMode(Cli::Mode::Print, a); cli.promptFile = need(i, a); }
        else if (a == "--append-system-prompt") {
            if (cli.appendSystemPrompt) usageError("--append-system-prompt is given twice; pass it once");
            cli.appendSystemPrompt = need(i, a);
        } else if (a == "--append-system-prompt-file") {
            if (!cli.appendSystemPromptFile.empty()) {
                usageError("--append-system-prompt-file is given twice; pass it once");
            }
            cli.appendSystemPromptFile = need(i, a);
        }
        else if (a == "--history-file") cli.historyFile = need(i, a);
        else if (a == "--session-kind") cli.sessionKind = need(i, a);
        else if (a == "--resume") {
            cli.resume = need(i, a);
            cli.resumeGiven = true;
        } else if (a == "--continue") cli.continueLast = true;
        else if (a == "--no-session-persistence") cli.noSessionPersistence = true;
        else if (a == "--json-schema") cli.jsonSchema = need(i, a);
        else if (a == "--output-format") cli.outputFormat = need(i, a);
        else if (a == "--quiet") cli.quiet = true;
        else if (a == "-m" || a == "--model") cli.model = need(i, a);
        else if (a == "--base-url") cli.baseUrl = need(i, a);
        else if (a == "--provider") cli.provider = need(i, a);
        else if (a == "--api-key-env") cli.apiKeyEnv = need(i, a);
        else if (a == "--api-key-header") cli.apiKeyHeader = need(i, a);
        else if (a == "--native-tools") cli.nativeTools = need(i, a);
        else if (a == "--feature-tier") cli.featureTier = need(i, a);
        else if (a == "--prompt-size") {
            cli.promptSize = need(i, a);
            if (cli.promptSize != "auto" && cli.promptSize != "full" && cli.promptSize != "short")
                usageError(a + " needs short, full or auto, got '" + cli.promptSize + "'");
        }
        else if (a == "--ctx-size") cli.ctxSize = toPositiveInt(a, need(i, a));
        else if (a == "--max-tokens") cli.maxTokens = toPositiveInt(a, need(i, a));
        else if (a == "--temperature") cli.chat.sampling["temperature"] = toSamplingNumber(a, need(i, a), 2);
        else if (a == "--top-p") cli.chat.sampling["top_p"] = toSamplingNumber(a, need(i, a), 1);
        else if (a == "--min-p") cli.chat.sampling["min_p"] = toSamplingNumber(a, need(i, a), 1);
        else if (a == "--repeat-penalty") cli.chat.sampling["repeat_penalty"] = toSamplingNumber(a, need(i, a), 0);
        else if (a == "--top-k") {
            const int k = toInt(a, need(i, a));
            if (k < 0) usageError("--top-k needs a nonnegative integer");
            cli.chat.sampling["top_k"] = k;
        } else if (a == "--thinking") {
            const auto mode = need(i, a);
            if (mode != "auto" && mode != "on" && mode != "off") usageError("--thinking needs on, off or auto, got '" + mode + "'");
            cli.chat.automaticThinking = mode == "auto";
            if (cli.chat.automaticThinking) cli.chat.sampling.erase("enable_thinking");
            else cli.chat.sampling["enable_thinking"] = mode == "on";
        }
        else if (a == "--no-final-check") cli.noFinalCheck = true;
        else if (a == "--no-resend-reasoning") cli.noResendReasoning = true;
        else if (a == "--resend-reasoning-across-requests") cli.resendAcrossRequests = true;
        else if (a == "--time-limit") {
            const std::string v = need(i, a);
            cli.timeLimit = toInt(a, v);
            if (cli.timeLimit < 0) usageError(a + " needs a whole number of seconds, 0 for none, got '" + v + "'");
        }
        else if (a == "--max-minutes") {
            const std::string v = need(i, a);
            const int minutes = toInt(a, v);
            if (minutes < 0 || minutes > (std::numeric_limits<int>::max)() / 60)
                usageError(a + " needs a whole number of minutes, 0 for none, got '" + v + "'");
            cli.timeLimit = minutes * 60;
        }
        else if (a == "--reasoning-budget") {
            const std::string v = need(i, a);
            cli.reasoningBudget = toInt(a, v);
            if (cli.reasoningBudget < 0) usageError(a + " needs a whole number, 0 for no budget, got '" + v + "'");
        }
        else if (a == "--effort" || a == "--reasoning-effort") cli.effort = toEffort(a, need(i, a));
        else if (a == "--max-steps") cli.maxSteps = toStepLimit(a, need(i, a));
        else if (a == "--max-helpers") cli.maxHelpers = toHelperCount(a, need(i, a));
        else if (a == "--cwd") cli.cwd = need(i, a);
        else if (a == "--mcp-tool-limit") cli.mcpToolLimit = toPositiveInt(a, need(i, a));
        else if (a == "--mcp-config") cli.mcpConfig = need(i, a);
        else if (a == "--embedding-model") cli.embeddingModel = need(i, a);
        else if (a == "--vision-model") cli.visionModel = need(i, a);
        else if (a == "--transcribe-model") cli.transcribeModel = need(i, a);
        else if (a == "--image-model") cli.imageModel = need(i, a);
        else if (a == "--config") cli.configFile = need(i, a);
        else if (a == "--no-web") cli.noWeb = true;
        else if (a == "--no-skills") cli.noSkills = true;
        else if (a == "--skill-manifest") cli.skillManifest = need(i, a);
        else if (a == "--skill-set") cli.skillSet = need(i, a);
        else if (a == "--no-learned-skills") cli.noLearnedSkills = true;
        else if (a == "--learning") cli.learning = true;
        else if (a == "--no-memory") cli.noMemory = true;
        else if (a == "--no-documents") cli.noDocuments = true;
        else if (a == "--no-browser") cli.noBrowser = true;
        else if (a == "--browser-timeout") {
            const int seconds = toPositiveInt(a, need(i, a));
            if (seconds > gaia::WebRequestLimits::kMaxTimeoutSec) usageError(a + " cannot exceed 30 seconds");
            cli.webLimits.timeout = std::chrono::seconds(seconds);
        } else if (a == "--browser-max-download-size") {
            const auto bytes = static_cast<size_t>(toPositiveInt(a, need(i, a)));
            if (bytes > gaia::WebRequestLimits::kMaxDownloadBytes) usageError(a + " cannot exceed 100 MiB");
            cli.webLimits.maxDownloadBytes = bytes;
        } else if (a == "--browser-rate-limit-ms") {
            const int ms = toPositiveInt(a, need(i, a));
            if (ms > gaia::WebRequestLimits::kMaxIntervalMs) usageError(a + " cannot exceed 30000 milliseconds");
            cli.webLimits.interval = std::chrono::milliseconds(ms);
        }
        else if (a == "--no-file-tools") cli.noFileTools = true;
        else if (a == "--no-scratchpad") cli.noScratchpad = true;
        else if (a == "--filesystem-index-path") cli.filesystemIndexPath = databasePath(need(i, a), a);
        else if (a == "--scratchpad-db-path") cli.scratchpadDbPath = databasePath(need(i, a), a);
        else if (a == "--no-step-list") cli.noStepList = true;
        else if (a == "--enable-sd-edit-tools") cli.enableImageEditing = true;
        else if (a == "--enable-3d-tools") cli.enable3dTools = true;
        else if (a == "--no-image-generation") cli.noImageGeneration = true;
        else if (a == "--no-audio-generation") cli.noAudioGeneration = true;
        else if (a == "--no-media") cli.noMedia = true;
        else if (a == "--no-vision") cli.noVision = true;
        else if (a == "--no-full-model-server") cli.noFullModelServer = true;
        else if (a == "--screenshots") cli.screenshots = true;
        else if (a == "--disallowed-tools") addToolPatterns(cli.disallowedTools, need(i, a), a);
        else if (a == "--allowed-tools") addToolPatterns(cli.allowedTools, need(i, a), a);
        else if (a == "--max-turn-seconds") cli.maxTurnSeconds = toTurnSeconds(a, need(i, a));
        else if (a == "--max-turn-tokens") cli.maxTurnTokens = toTurnTokens(a, need(i, a));
        else if (a == "--chunk-overlap") {
            const int n = toInt(a, need(i, a));
            if (n < 0) usageError("--chunk-overlap must be nonnegative");
            cli.chunkOverlap = static_cast<size_t>(n);
        }
        else if (a == "--chunk-size") cli.chunkSize = toPositiveInt(a, need(i, a));
        else if (a == "--max-indexed-files") cli.maxIndexedFiles = toPositiveInt(a, need(i, a));
        else if (a == "--max-total-chunks") cli.maxTotalChunks = toPositiveInt(a, need(i, a));
        else if (a == "--max-chunks") cli.maxChunks = toPositiveInt(a, need(i, a));
        else if (a == "--index") cli.indexPaths.push_back(need(i, a));
        else if (a == "--library-document") cli.libraryDocuments.push_back(need(i, a));
        else if (a == "--watch") cli.watchDirs.push_back(need(i, a));
        else if (a == "--allow-dir") cli.allowDirs.push_back(need(i, a));
        else if (a == "--full-access") cli.fullAccess = true;
        else if (a == "--dangerously-skip-permissions") cli.skipPermissions = true;
        else if (a == "--yolo") applyYolo(cli);
        else if (a == "--bare") applyBare(cli);
        else if (a == "--yes" || a == "-y") cli.yes = true;
        else if (a == "--host") cli.host = need(i, a);
        else if (a == "--port") {
            const std::string v = need(i, a);
            cli.port = toInt(a, v);
            if (cli.port < 0 || cli.port > 65535) usageError("--port needs a number from 0 to 65535, got '" + v + "'");
        }
        else if (a == "--server-key-env") cli.serveKeyEnv = need(i, a);
        else if (a == "--allow-origin") cli.allowedOrigins.push_back(need(i, a));
        else if (a == "--expose-tool-routes") cli.exposeToolRoutes = true;
        else if (a == "--show-prompts") cli.showPrompts = true;
        else if (a == "--stats" || a == "--show-stats") cli.stats = true;
        else if (a == "--trace") cli.trace = true;
        else if (a == "--debug") cli.debug = true;
        else usageError("unknown argument '" + a + "'");
    }
    if (!cli.promptSize.empty() && cli.mode == Cli::Mode::Mcp) {
        usageError("--prompt-size doesn't apply to --mcp, which offers tools without a model prompt");
    }
    if (cli.prompt && !cli.promptFile.empty()) {
        usageError("pass a prompt argument or --prompt-file, not both");
    }
    if (cli.appendSystemPrompt && !cli.appendSystemPromptFile.empty()) {
        usageError("pass --append-system-prompt or --append-system-prompt-file, not both");
    }
    if (cli.appendSystemPrompt && gaia::detail::trim(*cli.appendSystemPrompt).empty()) {
        usageError("--append-system-prompt needs text: drop the flag to run with the agent's own instructions only");
    }
    if (cli.mode != Cli::Mode::Print && (cli.appendSystemPrompt || !cli.appendSystemPromptFile.empty())) {
        usageError("--append-system-prompt and --append-system-prompt-file go with -p");
    }
    // An empty id (an unset shell variable) must never turn into a fresh session.
    if (cli.resumeGiven && cli.resume.empty()) {
        usageError("--resume needs a session id, got an empty value. Pass the session_id an earlier "
                   "--output-format json run reported, or drop --resume to start a new session");
    }
    if (cli.resumeGiven && cli.continueLast) {
        usageError("pass --resume ID or --continue, not both");
    }
    if (cli.mode != Cli::Mode::Print && cli.mode != Cli::Mode::Interactive &&
        (cli.resumeGiven || cli.continueLast || cli.noSessionPersistence)) {
        usageError("--resume, --continue and --no-session-persistence need an interactive run or -p");
    }
    if (cli.mode != Cli::Mode::Print && cli.mode != Cli::Mode::Interactive && cli.mode != Cli::Mode::Stdio &&
        (!cli.indexPaths.empty() || !cli.watchDirs.empty() || !cli.libraryDocuments.empty() ||
         cli.maxIndexedFiles || cli.maxTotalChunks)) {
        usageError("--index, --watch, --library-document, --max-indexed-files and --max-total-chunks "
                   "need an interactive run, --stdio or -p");
    }
    if (cli.mode != Cli::Mode::Print && cli.mode != Cli::Mode::Interactive &&
        (cli.stats || cli.trace || cli.showPrompts)) {
        usageError("--stats, --trace and --show-prompts need an interactive run or -p");
    }
    if (cli.mode != Cli::Mode::Print && !cli.jsonSchema.empty()) usageError("--json-schema goes with -p");
    if (!cli.filesystemIndexPath.empty() || !cli.scratchpadDbPath.empty()) {
        if (cli.apiRequest || (cli.mode != Cli::Mode::Stdio && cli.mode != Cli::Mode::Interactive))
            usageError("--filesystem-index-path and --scratchpad-db-path need an interactive run or --stdio");
        const auto home = fs::u8path(gaia::gaiaHome());
        auto storeKey = [&](const std::string& choice, const char* fallback) {
            auto key = (choice.empty() ? home / fallback : fs::u8path(choice)).lexically_normal().generic_u8string();
#ifdef _WIN32
            key = gaia::detail::lowerAscii(std::move(key));
#endif
            return key;
        };
        if (storeKey(cli.filesystemIndexPath, "file_index.db") == storeKey(cli.scratchpadDbPath, "scratchpad.db"))
            usageError("--filesystem-index-path and --scratchpad-db-path must be different files");
    }
    if (cli.mode != Cli::Mode::Stdio && (!cli.historyFile.empty() || !cli.sessionKind.empty())) {
        usageError("--history-file and --session-kind go with --stdio");
    }
    if (cli.mode == Cli::Mode::Stdio) {
        // The terminal app may set these for every launch instead of passing the flags.
        if (cli.historyFile.empty()) cli.historyFile = gaia::getEnvVar("GAIA_HISTORY_FILE");
        if (cli.sessionKind.empty()) cli.sessionKind = gaia::getEnvVar("GAIA_SESSION_KIND");
        if (!cli.sessionKind.empty() && cli.historyFile.empty()) {
            usageError("--session-kind needs --history-file: the listing is kept beside the session's transcript");
        }
    }
    for (const char c : cli.resume) {
        if (!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '_') {
            usageError("--resume needs a session id as -p reports it (letters, digits, - and _), got '" +
                       cli.resume + "'");
        }
    }
    const bool thinkingFlag = cli.chat.automaticThinking || cli.chat.sampling.contains("enable_thinking");
    if (thinkingFlag && !cli.effort.empty()) usageError("--thinking conflicts with --effort '" + cli.effort + "'");
    // Serve already accepts a temperature at launch. Keep the new per-chat flags out of server modes.
    if ((cli.mode == Cli::Mode::Serve && (thinkingFlag || cli.chat.sampling.size() > cli.chat.sampling.count("temperature"))) ||
        (cli.mode == Cli::Mode::Mcp && (thinkingFlag || !cli.chat.sampling.empty()))) {
        usageError("sampling options need a chat or -p");
    }
    if (cli.apiRequest && (thinkingFlag || cli.chat.sampling.size() > cli.chat.sampling.count("temperature"))) {
        usageError("--api-request takes sampling options from the request");
    }
    if (!cli.claudeModel.empty() && !cli.useClaude) usageError("--claude-model requires --use-claude");
    if (cli.useClaude) {
        if (cli.mode == Cli::Mode::Mcp || cli.mode == Cli::Mode::Serve)
            usageError("--use-claude requires interactive chat, --stdio or -p");
        if (!cli.baseUrl.empty() || !cli.provider.empty() || cli.apiKeyHeader || !cli.apiKeyEnv.empty())
            usageError("--use-claude fixes the server and key. Drop --base-url, --provider and API key overrides.");
        if (cli.claudeModel.empty()) cli.claudeModel = gaia::kDefaultClaudeModel;
        if (!gaia::isClaudeModelId(cli.claudeModel))
            usageError("--claude-model needs a Claude model id such as claude-sonnet-5");
        if (!cli.chat.sampling.empty() || thinkingFlag || !cli.effort.empty() || cli.reasoningBudget >= 0)
            usageError("--use-claude does not support sampling or reasoning overrides");
        if (!cli.imageModel.empty() || !cli.transcribeModel.empty() || !cli.embeddingModel.empty())
            usageError("--use-claude cannot run Lemonade media or embedding models");
        cli.noMedia = true;
    }
    if (cli.apiKeyHeader && !cli.apiKeyHeader->empty() && !gaia::validApiKeyHeader(*cli.apiKeyHeader)) {
        usageError("--api-key-header must be an HTTP header name such as api-key");
    }
    if (cli.outputFormat != "text" && cli.outputFormat != "json" && cli.outputFormat != "stream-json") {
        usageError("--output-format must be text, json or stream-json");
    }
    if (cli.verbose && (cli.mode != Cli::Mode::Print || cli.outputFormat == "text")) {
        usageError("--verbose requires -p --output-format json or stream-json");
    }
    if (cli.denyGated && cli.mode != Cli::Mode::Print) usageError("--deny-gated goes with -p");
    if (cli.quiet && cli.mode != Cli::Mode::Print) {
        usageError("--quiet goes with -p");
    }
    if (cli.acceptEdits && !cli.appChild() && cli.mode != Cli::Mode::Print) {
        usageError("--accept-edits goes with --stdio, acp or -p");
    }
    if (cli.workspace && cli.mode != Cli::Mode::Stdio) usageError("--workspace goes with --stdio");
    if (cli.apiRequest && (cli.mode != Cli::Mode::Stdio || !cli.historyFile.empty() ||
                           cli.fullAccess || cli.acceptEdits || cli.workspace || cli.skipPermissions)) {
        usageError("--api-request needs --stdio without a history file or permission overrides");
    }
    if (cli.resendAcrossRequests && (cli.mode != Cli::Mode::Stdio || cli.apiRequest))
        usageError("--resend-reasoning-across-requests needs a single --stdio conversation");
    if (cli.questions && (cli.mode != Cli::Mode::Stdio || cli.apiRequest))
        usageError("--stdio-questions needs an interactive --stdio host");
    if (cli.dev && cli.mode != Cli::Mode::Stdio) usageError("--dev goes with --stdio");
    if (cli.chunkOverlap && *cli.chunkOverlap >= cli.chunkSize)
        usageError("--chunk-overlap must be smaller than --chunk-size");
    return cli;
}

fs::path defaultConfigPath() {
    const std::string& env = startupEnv()[gaia::Setting::GaiacppConfig];
    if (!env.empty()) return fs::u8path(env);
#ifdef _WIN32
    const std::string base = gaia::getEnvVar("APPDATA");
    return base.empty() ? fs::path() : fs::u8path(base) / "gaiacpp" / "config.json";
#else
    std::string base = gaia::getEnvVar("XDG_CONFIG_HOME");
    if (base.empty()) {
        const std::string home = gaia::getEnvVar("HOME");
        if (home.empty()) return {};
        base = home + "/.config";
    }
    return fs::u8path(base) / "gaiacpp" / "config.json";
#endif
}

void applyProvider(gaia::json& merged, const std::string& provider, const std::string& where) {
    if (provider == "fireworks") {
        merged["baseUrl"] = kFireworksUrl;
        merged["apiKeyEnv"] = "FIREWORKS_API_KEY";
        merged["nativeToolCalls"] = "always";
        merged["embeddingModel"] = "nomic-ai/nomic-embed-text-v1.5";
    } else if (provider != "lemonade") {
        throw std::runtime_error(where + ": provider must be lemonade or fireworks, got '" +
                                 provider + "'");
    }
}

// The keys that give an agent its role, which the daemon's agent reads too.
void checkRoleKeys(const gaia::json& j, const std::string& where) {
    auto fail = [&](const std::string& key, const std::string& expected) {
        throw std::runtime_error(where + ": \"" + key + "\" must be " + expected + ", got " +
                                 j[key].dump(-1, ' ', false, gaia::json::error_handler_t::replace).substr(0, 200) +
                                 ". Fix that value in the file and run again.");
    };
    for (const char* key : {"skillSet", "skillManifest"}) {
        if (j.contains(key) && !j[key].is_string()) fail(key, "a string");
    }
    for (const char* key : {"disallowedTools", "allowedTools"}) {
        if (!j.contains(key)) continue;
        const gaia::json& tools = j[key];
        const bool ok = tools.is_array() && std::all_of(tools.begin(), tools.end(), [](const gaia::json& t) {
            return t.is_string() && t.get<std::string>().find_first_not_of(" \t\r\n") != std::string::npos;
        });
        if (!ok) fail(key, "a list of tool names or globs, such as [\"web_*\"]");
    }
    // An empty allow-list would read as no list at all: said, not guessed.
    if (j.contains("allowedTools") && j["allowedTools"].empty()) {
        fail("allowedTools", "at least one tool name or glob (leave the key out to allow every tool)");
    }
}

// Edits that turn `a` into `b`, letter case aside.
size_t editDistance(std::string a, std::string b) {
    a = gaia::detail::lowerAscii(std::move(a));
    b = gaia::detail::lowerAscii(std::move(b));
    std::vector<size_t> row(b.size() + 1);
    for (size_t k = 0; k <= b.size(); ++k) row[k] = k;
    for (size_t i = 1; i <= a.size(); ++i) {
        size_t diagonal = row[0];
        row[0] = i;
        for (size_t k = 1; k <= b.size(); ++k) {
            const size_t above = row[k];
            row[k] = (std::min)({above + 1, row[k - 1] + 1, diagonal + (a[i - 1] == b[k - 1] ? 0 : 1)});
            diagonal = above;
        }
    }
    return row[b.size()];
}

// A key this version does not read is said, not refused: older and newer versions share the file.
// On stderr, so a headless run's output stays as it was. A misspelt key gets the nearest real one.
void warnUnknownSettings(const gaia::json& j, const std::string& where) {
    std::vector<std::string> known = {"apiKey",       "mcpConfig",  "provider",   "embeddingModel", "transcribeModel",
                                      "audioBaseUrl", "imageModel", "maxHelpers", "yolo",           "bare",
                                      "appendSystemPrompt"};
    const gaia::json fields = gaia::AgentConfig().toJson();  // every key AgentConfig::fromJson reads
    for (const auto& item : fields.items()) known.push_back(item.key());
    static std::mutex mu;
    static std::set<std::string> said;
    for (const auto& item : j.items()) {
        const std::string& key = item.key();
        // "_comment" and "$schema" are notes for people and editors.
        if (key.empty() || key[0] == '_' || key[0] == '$') continue;
        if (std::find(known.begin(), known.end(), key) != known.end()) continue;
        {
            std::lock_guard<std::mutex> lock(mu);
            if (!said.insert(where + "\n" + key).second) continue;
        }
        std::string nearest;
        size_t best = 3;  // at most two edits away
        for (const auto& k : known) {
            const size_t d = editDistance(key, k);
            if (d < best) {
                best = d;
                nearest = k;
            }
        }
        const std::string shown = gaia::json(key).dump(-1, ' ', false, gaia::json::error_handler_t::replace).substr(0, 80);
        std::cerr << "gaiacpp: warning: " << where << ": the key " << shown << " is not one gaiacpp reads, so it "
                  << "changes nothing." << (nearest.empty() ? "" : " Did you mean \"" + nearest + "\"?") << "\n";
    }
}

// A wrongly typed or out-of-range value is named with its key and file, not left to a JSON type error.
void checkSettingsFile(const gaia::json& j, const std::string& where) {
    checkRoleKeys(j, where);
    warnUnknownSettings(j, where);
    auto fail = [&](const std::string& key, const std::string& expected) {
        throw std::runtime_error(where + ": \"" + key + "\" must be " + expected + ", got " +
                                 j[key].dump(-1, ' ', false, gaia::json::error_handler_t::replace) +
                                 ". Fix that value in the file and run again.");
    };
    for (const char* key : {"baseUrl", "modelId", "apiKeyEnv", "apiKeyHeader", "featureTier", "responseMode",
                            "nativeToolCalls", "embeddingModel", "transcribeModel", "audioBaseUrl",
                            "imageModel", "mcpConfig", "provider", "reasoningEffort",
                            "appendSystemPrompt"}) {
        if (j.contains(key) && !j[key].is_string()) fail(key, "a string");
    }
    if (j.contains("maxTurnTokens")) {
        const gaia::json& v = j["maxTurnTokens"];
        if (!(v.is_number_integer() && v >= 0)) fail("maxTurnTokens", "a whole number of tokens, 0 for no limit");
    }
    if (j.contains("maxTurnSeconds")) {
        const gaia::json& v = j["maxTurnSeconds"];
        // A comparison, not isfinite: it refuses NaN and infinity too.
        if (!(v.is_number() && v.get<double>() >= 0.0 && v.get<double>() <= 1e9)) {
            fail("maxTurnSeconds", "a number of seconds from 0 (no limit) to 1e9");
        }
    }
    for (const char* key : {"contextSize", "maxTokens"}) {
        if (!j.contains(key)) continue;
        const gaia::json& v = j[key];
        const bool ok = v.is_number_integer() && v >= 1 && v <= (std::numeric_limits<int>::max)();
        if (!ok) fail(key, "a whole number above 0");
    }
    if (j.contains("maxSteps")) {
        const gaia::json& v = j["maxSteps"];
        const bool ok = v.is_number_integer() && v >= 0 && v <= (std::numeric_limits<int>::max)();
        if (!ok) fail("maxSteps", "a whole number, 0 for no limit");
    }
    for (const char* key : {"debug", "showPrompts", "streaming", "silentMode", "structuredEvents", "yolo", "bare",
                            "cardSampling", "stepBudgetNotices"}) {
        if (j.contains(key) && !j[key].is_boolean()) fail(key, "true or false");
    }
    if (j.contains("reasoningBudget") &&
        !(j["reasoningBudget"].is_number_integer() && j["reasoningBudget"] >= 0 &&
          j["reasoningBudget"] <= (std::numeric_limits<int>::max)())) {
        fail("reasoningBudget", "a whole number, 0 for no budget");
    }
    if (j.contains("finalCheck") && !j["finalCheck"].is_boolean()) fail("finalCheck", "true or false");
    if (j.contains("resendReasoning") && !j["resendReasoning"].is_boolean()) fail("resendReasoning", "true or false");
    if (j.contains("timeLimitSec") &&
        !(j["timeLimitSec"].is_number_integer() && j["timeLimitSec"] >= 0 &&
          j["timeLimitSec"] <= (std::numeric_limits<int>::max)())) {
        fail("timeLimitSec", "a whole number of seconds, 0 for none");
    }
    if (j.contains("toolChoice") && !j["toolChoice"].is_string()) fail("toolChoice", "\"auto\" or \"required\"");
    for (const char* key : {"llmRetries", "maxToolResultChars", "maxPlanIterations", "maxConsecutiveRepeats",
                            "maxHistoryMessages"}) {
        if (!j.contains(key)) continue;
        const gaia::json& v = j[key];
        constexpr long long kMin = (std::numeric_limits<int>::min)(), kMax = (std::numeric_limits<int>::max)();
        const bool fits = v.is_number_unsigned() ? v.get<unsigned long long>() <= static_cast<unsigned long long>(kMax)
                                                 : v.is_number_integer() && v.get<long long>() >= kMin &&
                                                       v.get<long long>() <= kMax;
        if (!fits) fail(key, "a whole number");
    }
    if (j.contains("maxHelpers") &&
        !(j["maxHelpers"].is_number_integer() && j["maxHelpers"] >= 0 && j["maxHelpers"] <= 64)) {
        fail("maxHelpers", "a whole number from 0 to 64");
    }
    if (j.contains("reasoningEffort") && j["reasoningEffort"].is_string() &&
        !gaia::validReasoningEffort(j["reasoningEffort"].get<std::string>())) {
        fail("reasoningEffort", "one word such as low or high");
    }
    if (j.contains("temperature") &&
        !(j["temperature"].is_number() && validTemperature(j["temperature"].get<double>()))) {
        fail("temperature", "a number from 0 to 2");
    }
    if (j.contains("promptSize") && j["promptSize"] != "auto" && j["promptSize"] != "full" && j["promptSize"] != "short") {
        fail("promptSize", "\"short\", \"full\" or \"auto\"");
    }
}

// "yolo": true and "bare": true in the settings file switch on what the flags do (false
// leaves the flags as given), for a headless -p run only: a default settings file is read by
// every mode, and approvals must not quietly vanish from the terminal UI, serve or the
// interactive session. A file that can't be read or parsed is left to buildSettings.
void applySettingsFileSwitches(Cli& cli) {
    const fs::path file = cli.configFile.empty() ? defaultConfigPath() : fs::path(cli.configFile);
    std::error_code ec;
    if (file.empty() || !fs::is_regular_file(file, ec)) return;
    std::ifstream in(file);
    gaia::json j;
    try {
        j = gaia::parseConfigJson(std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>()));
    } catch (const std::runtime_error&) {
        return;  // buildSettings reports it
    }
    if (!j.is_object()) return;
    for (const char* key : {"yolo", "bare"}) {
        const auto it = j.find(key);
        if (it == j.end() || !it->is_boolean() || !it->get<bool>()) continue;
        if (cli.mode != Cli::Mode::Print) {
            std::cerr << "gaiacpp: \"" << key << "\": true in " << file.string()
                      << " applies to headless -p runs only; ignored here. Pass --" << key
                      << " to use it.\n";
            continue;
        }
        if (std::string(key) == "yolo") applyYolo(cli);
        else applyBare(cli);
    }
    // The terminal UI, serve and the REPL keep the agent's own instructions.
    const auto extra = j.find("appendSystemPrompt");
    if (cli.mode != Cli::Mode::Print && extra != j.end() && extra->is_string()) {
        std::cerr << "gaiacpp: \"appendSystemPrompt\" in " << file.string()
                  << " applies to headless -p runs only; ignored here.\n";
    }
}

// The settings file as a JSON object, or null when there is none; `file` receives its path.
// A "skillManifest" in it is read from the file's own folder.
gaia::json readSettingsFile(const Cli& cli, fs::path& file) {
    file = cli.configFile.empty() ? defaultConfigPath() : fs::path(cli.configFile);
    std::error_code ec;
    if (file.empty() || (cli.configFile.empty() && !fs::exists(file, ec))) return nullptr;
    std::ifstream in(file);
    if (!in) throw std::runtime_error("Cannot read settings file " + file.string());
    gaia::json j;
    try {
        j = gaia::parseConfigJson(std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>()));
    } catch (const std::exception& e) {
        throw std::runtime_error("Settings file " + file.string() + " is not valid JSON: " + e.what() +
                                 ". Fix the JSON in that file, or remove the file, and start gaiacpp again.");
    }
    if (!j.is_object()) {
        throw std::runtime_error("Settings file " + file.string() + " must hold a JSON object");
    }
    if (j.contains("skillManifest") && j["skillManifest"].is_string()) {
        const fs::path m = fs::u8path(j["skillManifest"].get<std::string>());
        if (!m.empty() && m.is_relative()) j["skillManifest"] = (fs::absolute(file).parent_path() / m).u8string();
    }
    return j;
}

// --skill-manifest and --skill-set, over the settings file's. A relative flag path is the caller's.
void applySkillFlags(gaia::json& merged, const Cli& cli) {
    if (!cli.skillManifest.empty()) merged["skillManifest"] = fs::absolute(cli.skillManifest).u8string();
    if (!cli.skillSet.empty()) merged["skillSet"] = cli.skillSet;
}

// The daemon's agent takes its model and server from GAIA, so the role is all it reads here.
void applyRole(gaia::SidecarOptions& so, const Cli& cli) {
    fs::path file;
    gaia::json role = readSettingsFile(cli, file);
    if (role.is_null()) role = gaia::json::object();
    checkRoleKeys(role, "Settings file " + file.string());
    warnUnknownSettings(role, "Settings file " + file.string());
    applySkillFlags(role, cli);
    so.skillManifest = role.value("skillManifest", "");
    so.skillSet = role.value("skillSet", "");
    so.disallowedTools = role.value("disallowedTools", std::vector<std::string>{});
    so.allowedTools = role.value("allowedTools", std::vector<std::string>{});
    so.settingsFile = file.string();
}

// Settings precedence: built-in defaults < settings file < environment < flags.
struct Settings {
    gaia::AgentConfig cfg;
    std::string mcpConfig;
    std::string embeddingModel;  // empty = keyword-only document retrieval
    std::string transcribeModel, audioBaseUrl, imageModel;
    std::string file;     // the settings file read, "" when none
    int maxHelpers = -1;  // -1 = sized to the model
    gaia::ServerOrigin server;  // what chose cfg.baseUrl
    // Choices from the command line, GAIA_REASONING_EFFORT or the launch settings file.
    gaia::ChatLaunch chat;
    std::string appendSystemPrompt;  // the settings file's "appendSystemPrompt" (-p only)
    bool windowSet = false;  // A flag, environment variable or settings file chose the window
};

// The window a model starts from when nobody set one, before its own floor.
constexpr int kUnsetWindow = 32768;

// Whether a provider runs the model, asking the server only when its name doesn't say.
bool hostedModel(gaia::LemonadeClient& client, const gaia::AgentConfig& cfg, const std::string& provider) {
    if (provider == "fireworks" || gaia::isHostedModel(cfg.modelId, cfg.baseUrl)) return true;
    const std::optional<gaia::json> entry = gaia::catalogEntry(client, cfg.modelId);  // any other cloud provider
    return entry && entry->is_object() && entry->value("recipe", "") == "cloud";
}

Settings buildSettings(const Cli& cli) {
    // The model and server default to what GAIA set up, resolved below only when nothing names them.
    gaia::ServerOrigin server;
    gaia::json merged = {{"contextSize", kUnsetWindow},
                         // No message-count cap: history is fitted to the loaded window instead.
                         {"maxHistoryMessages", 0},
                         {"temperature", 0.2},
                         {"responseMode", "conversational"},
                         {"maxSteps", 1000}};
    // Nobody watches a headless run to send it again: a server that answers with a failure
    // (5xx, 429, an unreadable reply) gets about a minute and a half (2+4+8+16+30+30 s)
    // instead of fourteen seconds. One that can't be reached, or a cloud provider that drops
    // the connection, still gets three tries, so a wrong address fails fast. A settings file's
    // "llmRetries" still wins.
    if (cli.mode == Cli::Mode::Print) merged["llmRetries"] = 6;
    // A headless run has nobody to stop a think that never ends: DeepSeek V4.1 Flash reasoned
    // 32768 and 131072 tokens on one step without a tool call. A file, the
    // environment or the flag still sets it.
    if (cli.mode == Cli::Mode::Print) merged["reasoningBudget"] = 32768;
    // Unattended, each step sees the reasoning that led to the last ones (a step that
    // couldn't see why it had chosen something chose again). A file, the environment or the flag
    // still sets it.
    if (cli.mode == Cli::Mode::Print || cli.resendAcrossRequests) merged["resendReasoning"] = true;
    std::string mcpConfig;
    std::string provider;  // "" when nothing names one
    std::string settingsFrom = "The settings";
    std::string settingsFile;
    bool fileSetsWindow = false;
    bool userTemperature = false;  // a settings-file temperature overrides only that field in chat

    fs::path file;
    if (gaia::json j = readSettingsFile(cli, file); !j.is_null()) {
        checkSettingsFile(j, "Settings file " + file.string());
        if (j.contains("temperature")) userTemperature = true;
        settingsFrom = "Settings file " + file.string();
        settingsFile = file.string();
        if (j.contains("baseUrl")) server = {gaia::ServerSource::SettingsFile, settingsFrom};
        if (j.contains("mcpConfig")) {
            fs::path m = j["mcpConfig"].get<std::string>();
            if (m.is_relative()) m = file.parent_path() / m;
            mcpConfig = m.string();
            j.erase("mcpConfig");
        }
        fileSetsWindow = j.contains("contextSize");
        if (j.contains("provider")) {
            provider = j["provider"].get<std::string>();
            applyProvider(merged, provider, "Settings file " + file.string());
            if (!j.contains("baseUrl")) server = {gaia::ServerSource::Provider, settingsFrom};
            j.erase("provider");
        }
        merged.update(j);
    }

    const std::string& envModel = startupEnv()[gaia::Setting::ModelId];
    if (!envModel.empty()) merged["modelId"] = envModel;
    const std::string& envTier = startupEnv()[gaia::Setting::FeatureTier];
    if (!envTier.empty()) merged["featureTier"] = envTier;
    // Resolve the same aliases as the library before pinConfig reapplies the launch settings.
    for (const auto s : {gaia::Setting::BaseUrl, gaia::Setting::CppBaseUrl}) {
        const std::string& url = startupEnv()[s];
        if (url.empty()) continue;
        merged["baseUrl"] = url;
        server = {gaia::ServerSource::GaiaBaseUrlEnv, gaia::settingName(s)};
        break;
    }
    // Keep validating the current name. An unused legacy value must not break an explicit window.
    const int envWindow = contextSizeFromEnv(cli.ctxSize <= 0 && !cli.useClaude);
    if (envWindow > 0) merged["contextSize"] = envWindow;
    for (const auto& [s, field] : {std::pair<gaia::Setting, const char*>{gaia::Setting::AgentMaxSteps, "maxSteps"},
                                   {gaia::Setting::MaxSteps, "maxSteps"},
                                   {gaia::Setting::MaxTokens, "maxTokens"}}) {
        const char* var = gaia::settingName(s);
        const std::string& v = startupEnv()[s];
        if (v.empty()) continue;
        merged[field] = std::string(field) == "maxSteps" ? toStepLimit(var, v) : toPositiveInt(var, v);
    }

    if (const std::string v = gaia::detail::trim(startupEnv()[gaia::Setting::ReasoningEffort]); !v.empty()) {
        merged["reasoningEffort"] = toEffort("GAIA_REASONING_EFFORT", v);
    }

    if (const std::string v = gaia::getEnvVar("GAIA_RESEND_REASONING"); !v.empty()) {
        if (v != "0" && v != "1") usageError("GAIA_RESEND_REASONING needs 0 or 1, got '" + v + "'");
        merged["resendReasoning"] = v == "1";
    }
    if (const std::string v = gaia::getEnvVar("GAIA_FINAL_CHECK"); !v.empty()) {
        if (v != "0" && v != "1") usageError("GAIA_FINAL_CHECK needs 0 or 1, got '" + v + "'");
        merged["finalCheck"] = v == "1";
    }
    if (const std::string v = gaia::getEnvVar("GAIA_TIME_LIMIT"); !v.empty()) {
        const int n = toInt("GAIA_TIME_LIMIT", v);
        if (n < 0) usageError("GAIA_TIME_LIMIT needs a whole number of seconds, 0 for none, got '" + v + "'");
        merged["timeLimitSec"] = n;
    }
    if (const std::string v = gaia::getEnvVar("GAIA_REASONING_BUDGET"); !v.empty()) {
        const int n = toInt("GAIA_REASONING_BUDGET", v);
        if (n < 0) usageError("GAIA_REASONING_BUDGET needs a whole number, 0 for no budget, got '" + v + "'");
        merged["reasoningBudget"] = n;
    }

    if (const int n = maxHelpersFromEnv(); n >= 0) merged["maxHelpers"] = n;
    if (cli.maxHelpers >= 0) merged["maxHelpers"] = cli.maxHelpers;

    if (!cli.provider.empty()) {
        provider = cli.provider;
        applyProvider(merged, cli.provider, "--provider");
        server = {gaia::ServerSource::Provider, "--provider"};
    }
    if (!cli.baseUrl.empty()) {
        merged["baseUrl"] = cli.baseUrl;
        server = {gaia::ServerSource::Flag, "--base-url"};
    }
    if (!cli.model.empty()) merged["modelId"] = cli.model;
    if (!cli.apiKeyEnv.empty()) merged["apiKeyEnv"] = cli.apiKeyEnv;
    if (cli.apiKeyHeader) merged["apiKeyHeader"] = *cli.apiKeyHeader;
    if (!cli.nativeTools.empty()) merged["nativeToolCalls"] = cli.nativeTools;
    if (!cli.featureTier.empty()) merged["featureTier"] = cli.featureTier;
    if (!cli.promptSize.empty()) merged["promptSize"] = cli.promptSize;
    if (cli.ctxSize > 0) merged["contextSize"] = cli.ctxSize;
    if (cli.maxTokens > 0) merged["maxTokens"] = cli.maxTokens;
    if (cli.reasoningBudget >= 0) merged["reasoningBudget"] = cli.reasoningBudget;
    if (cli.timeLimit >= 0) merged["timeLimitSec"] = cli.timeLimit;
    if (cli.noFinalCheck) merged["finalCheck"] = false;
    if (cli.noResendReasoning) merged["resendReasoning"] = false;
    if (cli.maxSteps > 0) merged["maxSteps"] = cli.maxSteps;
    if (cli.maxTurnSeconds) merged["maxTurnSeconds"] = *cli.maxTurnSeconds;
    if (cli.maxTurnTokens) merged["maxTurnTokens"] = *cli.maxTurnTokens;
    if (!cli.effort.empty()) merged["reasoningEffort"] = cli.effort;
    if (cli.chat.automaticThinking || cli.chat.sampling.contains("enable_thinking")) merged.erase("reasoningEffort");
    if (cli.apiRequest && cli.chat.sampling.contains("temperature")) {
        merged["temperature"] = cli.chat.sampling.at("temperature");
        userTemperature = true;
    }
    // Chat applies explicit values after the card. API requests keep their existing all-or-nothing policy.
    merged["cardSampling"] = !cli.apiRequest || !userTemperature;
    if (!cli.mcpConfig.empty()) mcpConfig = cli.mcpConfig;
    applySkillFlags(merged, cli);
    if (!cli.embeddingModel.empty()) merged["embeddingModel"] = cli.embeddingModel;
    if (!cli.transcribeModel.empty()) merged["transcribeModel"] = cli.transcribeModel;
    if (!cli.imageModel.empty()) merged["imageModel"] = cli.imageModel;

    if (cli.useClaude) {
        if (gaia::localOnly()) throw std::runtime_error("--use-claude is unavailable in local-only mode");
        // Select endpoint, credential and model together, after settings and
        // environment resolution. Never reuse a local server's key or URL.
        provider = "claude";
        server = {gaia::ServerSource::Provider, "--use-claude"};
        merged["baseUrl"] = gaia::kClaudeEndpoint;
        merged["modelId"] = cli.claudeModel;
        merged.erase("apiKey");
        merged["apiKeyEnv"] = "ANTHROPIC_API_KEY";
        merged["apiKeyHeader"] = "";
        merged["nativeToolCalls"] = cli.nativeTools.empty() ? "always" : cli.nativeTools;
        merged.erase("embeddingModel");
        merged.erase("audioBaseUrl");
        if (cli.ctxSize <= 0) merged["contextSize"] = 200000;
        if (cli.maxTokens <= 0) merged["maxTokens"] = 8192;
    }

    // --mcp contacts no model, so it reads nothing of GAIA's.
    const bool reachesModel = cli.mode != Cli::Mode::Mcp;
    const bool explicitTarget = merged.contains("modelId") && merged.contains("baseUrl");
    const bool windowGiven = cli.useClaude || fileSetsWindow || envWindow > 0 || cli.ctxSize > 0;
    // The apps' --stdio child starts on the saved default and switches models per turn through Lemonade.
    const bool appChild = cli.appChild();
    const gaia::ModelOrder order = appChild ? gaia::ModelOrder::SavedDefaultFirst : gaia::ModelOrder::LastPickFirst;
    std::optional<gaia::GaiaServer> resolvedServer;  // resolveGaiaServer(), when already read
    if (!merged.contains("modelId") && provider == "fireworks") {
        // GAIA's local default isn't served by Fireworks.
        merged["modelId"] = reachesModel ? gaia::resolveFireworksModel(order) : gaia::kFireworksDefaultModel;
    } else if (!merged.contains("modelId") && !reachesModel) {
        merged["modelId"] = gaia::kGaiaFallbackModel;
    } else if (!merged.contains("modelId")) {
        const std::string chosen = gaia::resolveGaiaModel(order);
        const std::string onFireworks = gaia::fireworksModelId(chosen);
        bool ownServer = !onFireworks.empty() && !appChild && !merged.contains("baseUrl") &&
                         !merged.contains("apiKeyEnv") && provider.empty();
        if (ownServer) {
            // A Lemonade the user named (LEMONADE_BASE_URL, `gaia lemonade connect`) serves the pick itself.
            resolvedServer = gaia::resolveGaiaServer();
            const gaia::ServerSource from = resolvedServer->origin.source;
            ownServer = from != gaia::ServerSource::LemonadeEnv && from != gaia::ServerSource::SavedExternal;
        }
        if (ownServer) {
            provider = "fireworks";
            gaia::json fireworks;
            applyProvider(fireworks, provider, "");
            for (const auto& [key, value] : fireworks.items()) {
                if (key == "contextSize" ? !windowGiven : !merged.contains(key)) merged[key] = value;
            }
            server = {gaia::ServerSource::Provider, "The Fireworks model picked in GAIA (" + chosen + ")"};
            merged["modelId"] = onFireworks;
        } else {
            merged["modelId"] = chosen;
        }
    } else if (reachesModel && gaia::isHybridModel(merged.value("modelId", ""))) {
        merged["modelId"] = gaia::resolveHybridModel(merged["modelId"].get<std::string>());
    }
    // GAIA's running server is read either way: an explicit URL may still be that server.
    gaia::GaiaServer gaiaServer = reachesModel ? gaia::runningGaiaServer() : gaia::GaiaServer{};
    if (!reachesModel && !merged.contains("baseUrl")) merged["baseUrl"] = gaia::defaultBaseUrl();
    if (!merged.contains("baseUrl")) {
        gaiaServer = gaia::startStoppedGaiaServer(resolvedServer ? *resolvedServer : gaia::resolveGaiaServer());
        merged["baseUrl"] = gaiaServer.baseUrl;
        server = gaiaServer.origin;
    }

    // A hosted model reached through Lemonade has the provider's window, not a local one.
    const std::string model = merged.value("modelId", "");
    const std::string explicitEffort = merged.value("reasoningEffort", "");
    // A hosted model gets its provider's window, read off its server's catalogue once the key is
    // known; a model GAIA lists is never loaded below the window GAIA guarantees it. The sidecar
    // and a --stdio /model switch size the same way.
    const bool hostedUnset = !windowGiven && reachesModel &&
                             (provider == "fireworks" || gaia::isHostedModel(model, merged.value("baseUrl", "")));
    if (!windowGiven && !hostedUnset) {
        const int base = merged["contextSize"].get<int>();
        merged["contextSize"] =
            gaia::unsetWindowFor(model, merged.value("baseUrl", ""), base, false, [base] { return base; });
    }

    Settings s;
    s.windowSet = windowGiven;
    if (merged.contains("appendSystemPrompt")) {
        // Read by -p only; every other mode ignores the key with a note, blank or not.
        if (cli.mode == Cli::Mode::Print) {
            s.appendSystemPrompt = merged["appendSystemPrompt"].get<std::string>();
            if (gaia::detail::trim(s.appendSystemPrompt).empty()) {
                throw std::runtime_error(settingsFrom + ": \"appendSystemPrompt\" must be instructions, not blank "
                                         "text (remove the key to add none). Fix that value in the file and run "
                                         "again.");
            }
        }
        merged.erase("appendSystemPrompt");
    }
    if (merged.contains("maxHelpers")) {
        s.maxHelpers = merged["maxHelpers"].get<int>();
        merged.erase("maxHelpers");
    }
    for (auto [key, field] : {std::pair<const char*, std::string*>{"embeddingModel", &s.embeddingModel},
                              {"transcribeModel", &s.transcribeModel},
                              {"audioBaseUrl", &s.audioBaseUrl},
                              {"imageModel", &s.imageModel}}) {
        if (merged.contains(key)) {
            *field = merged[key].get<std::string>();
            merged.erase(key);
        }
    }
    // "maxSteps": 0 in the settings file is no limit, as --max-steps 0 is.
    if (merged.value("maxSteps", 1) == 0) merged["maxSteps"] = (std::numeric_limits<int>::max)();
    try {
        s.cfg = gaia::AgentConfig::fromJson(merged);
    } catch (const gaia::json::exception& e) {
        throw std::runtime_error(settingsFrom + ": a value has the wrong type (" + e.what() +
                                 "). Fix that value and run again.");
    }
    // --model with --base-url reads only the environment, so a broken config.json can't stop it.
    if (reachesModel) {
        s.cfg.historyCompaction = explicitTarget ? gaia::history_summary::envOverride().value_or(true)
                                                 : gaia::historyCompactionEnabled();
    }
    // With no limit given anywhere, the reply limit follows the loaded window.
    if (!merged.contains("maxTokens")) {
        s.cfg.maxTokensFromWindow = true;
        s.cfg.maxTokens = gaia::localMaxOutputTokens(s.cfg.contextSize);
    }
    s.cfg.debug = cli.debug;
    if (cli.showPrompts) s.cfg.showPrompts = true;
    // GAIA never reloads a model on the user's own server; the window it is loaded with is the budget.
    if (reachesModel) {
        try {
            s.cfg.usersServer = gaia::isUsersServer(s.cfg.baseUrl);
        } catch (const std::runtime_error& e) {
            // A run naming its model and server doesn't need GAIA's config.json, so a broken one can't stop it.
            if (!explicitTarget) throw;
            std::cerr << "gaiacpp: can't tell whether " << gaia::redactUrlCredentials(s.cfg.baseUrl)
                      << " is your own Lemonade Server, so a model loaded there too small may be reloaded: "
                      << e.what() << '\n';
        }
        // GAIA's own apps never name a server for their child, so a named one means another app hosts it.
        const bool named = server.source == gaia::ServerSource::Flag || server.source == gaia::ServerSource::GaiaBaseUrlEnv ||
                           server.source == gaia::ServerSource::SettingsFile ||
                           (!appChild && server.source == gaia::ServerSource::LemonadeEnv && !gaiaServer.envKeyForeign);
        // A guest on a server GAIA doesn't run reloads a model only for a window it can't work in or was asked for.
        if (!s.cfg.usersServer && named && gaia::isSharedLemonade(s.cfg.baseUrl, gaiaServer)) {
            s.cfg.usersServer = true;
            s.cfg.reloadBelowWindow = windowGiven ? s.cfg.contextSize : gaia::kSmallestSharedWindow;
        }
    }
    s.mcpConfig = mcpConfig;
    s.file = settingsFile;
    s.server = server;
    s.chat = cli.chat;
    s.chat.effort = explicitEffort;
    if (userTemperature && !s.chat.sampling.contains("temperature")) s.chat.sampling["temperature"] = s.cfg.temperature;
    if (s.cfg.topP && !s.chat.sampling.contains("top_p")) s.chat.sampling["top_p"] = *s.cfg.topP;
    // A key the user chose wins; GAIA's own export (env.sh) may hold a key its restarted server dropped.
    gaia::dropForeignLemonadeKey(gaiaServer);
    bool gaiaKey = false;
    if (s.cfg.apiKey.empty() && s.cfg.apiKeyEnv.empty() && gaia::setting(gaia::Setting::ApiKey).empty() &&
        gaia::setting(gaia::Setting::LemonadeApiKey).empty()) {
        const std::string key = gaia::embeddedKeyFor(gaiaServer, s.cfg.baseUrl);
        if (!key.empty()) s.cfg.apiKey = key;
        gaiaKey = !key.empty();
    }
    if (server.source == gaia::ServerSource::SavedExternal && gaiaServer.savedKeyElsewhere &&
        gaia::resolveApiKey(s.cfg).empty()) {
        throw std::runtime_error("GAIA is set to use the Lemonade Server at " +
                                 gaia::redactUrlCredentials(s.cfg.baseUrl) +
                                 " and keeps its key in GAIA's credential store, which gaiacpp can't read. "
                                 "Export LEMONADE_API_KEY with that key, or pass --base-url for another server.");
    }
    // A Fireworks key saved in GAIA's TUI or Agent UI; FIREWORKS_API_KEY still wins.
    if (provider == "fireworks" && s.cfg.apiKey.empty() && s.cfg.apiKeyEnv == "FIREWORKS_API_KEY" &&
        gaia::setting(gaia::Setting::FireworksApiKey).empty()) {
        // The saved key goes only to Fireworks, never to a --base-url, GAIA_BASE_URL or "baseUrl" elsewhere.
        const std::string fireworksHost = "https://api.fireworks.ai/";
        const bool toFireworks = (s.cfg.baseUrl + "/").rfind(fireworksHost, 0) == 0;
        if (!toFireworks && reachesModel) {
            throw std::runtime_error("The Fireworks key saved in GAIA is sent only to " + fireworksHost +
                                     ", and this run's server is " + gaia::redactUrlCredentials(s.cfg.baseUrl) +
                                     ". Set FIREWORKS_API_KEY to the key for that server, or drop the other address.");
        }
        try {
            if (toFireworks) s.cfg.apiKey = gaia::savedFireworksKey();
        } catch (const std::exception& e) {
            if (reachesModel) throw;
            std::cerr << "gaiacpp: " << e.what() << "\n";
        }
        if (s.cfg.apiKey.empty() && reachesModel) {
            throw std::runtime_error("Fireworks needs your API key, and none is set. Save it in GAIA (the terminal "
                                     "UI's /provider, or the Agent UI's Settings), or set FIREWORKS_API_KEY to it.");
        }
    }
    // Without a model, --mcp reports a missing key only from a tool that needs one.
    if (reachesModel) (void)gaia::resolveApiKey(s.cfg);
    s.cfg.contextSizeChosen = windowGiven;
    if (reachesModel) {
        gaia::LemonadeClient catalogue(
            gaia::LemonadeClientConfig{s.cfg.baseUrl, s.cfg.modelId, s.cfg.contextSize, s.cfg.debug});
        catalogue.setApiKey(gaia::resolveApiKey(s.cfg), s.cfg.apiKeyHeader);
        if (hostedUnset) s.cfg.contextSize = gaia::hostedContextWindow(catalogue, s.cfg.modelId);
        if (!appChild && !cli.useClaude) {
            gaia::applyChatChoices(s.cfg, s.chat, [&] { return hostedModel(catalogue, s.cfg, provider); }, explicitTarget);
        }
        try {
            if (!windowGiven && !hostedUnset) {
                s.cfg.contextSize = gaia::localWindowFor(catalogue, s.cfg.modelId, s.cfg.contextSize);
            }
        } catch (const std::runtime_error& e) {
            // As above: only a config.json that can't be read, never a bad value in one.
            if (!explicitTarget) throw;
            std::cerr << "gaiacpp: this run leaves out the context size set in GAIA: "
                      << e.what() << '\n';
        }
        if (s.cfg.maxTokensFromWindow) s.cfg.maxTokens = gaia::localMaxOutputTokens(s.cfg.contextSize);
    }
    gaia::noteKeySource(s.server, s.cfg, gaiaKey);
    return s;
}

// The REPL's /model: the new model starts at its own window and effort, as after a --stdio switch.
void switchReplModel(gaia::Agent& agent, const std::string& modelId, const Settings& settings) {
    gaia::AgentConfig cfg = agent.config();
    cfg.modelId = modelId;
    const bool hosted =
        gaia::isHostedModel(modelId, cfg.baseUrl) || !agent.resolveCloudProvider(cfg).empty();
    gaia::applyChatChoices(cfg, settings.chat, [&] { return hosted; });
    if (!settings.windowSet) {
        cfg.contextSize = gaia::unsetWindowFor(modelId, cfg.baseUrl, kUnsetWindow, hosted,
                                               [&] { return agent.hostedContextWindow(cfg); });
        if (!hosted) cfg.contextSize = gaia::localWindowFor(agent.lemonade(), modelId, cfg.contextSize);
        if (cfg.maxTokensFromWindow) cfg.maxTokens = gaia::localMaxOutputTokens(cfg.contextSize);
    }
    agent.setConfig(cfg);
}

// The Agent constructor lets GAIA_* variables override its config; re-apply the
// resolved settings so a flag always beats the environment.
void pinConfig(gaia::Agent& agent, const gaia::AgentConfig& cfg) {
    agent.setConfig(cfg);
}

void connectMcp(gaia::Agent& agent, const std::string& path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("Cannot open MCP config " + path);
    gaia::json doc;
    try {
        doc = gaia::parseConfigJson(std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>()));
    } catch (const std::exception& e) {
        throw std::runtime_error("MCP config " + path + " is not valid JSON: " + e.what());
    }
    const char* key = doc.contains("mcpServers") ? "mcpServers" : "servers";
    if (!doc.contains(key) || !doc[key].is_object()) {
        throw std::runtime_error("MCP config " + path +
                                 " has no \"mcpServers\" object naming the servers to connect");
    }
    std::map<std::string, gaia::json> specs;
    std::set<std::string> required;
    for (auto& [name, server] : doc[key].items()) {
        if (!server.is_object()) continue;
        for (const char* flag : {"disabled", "optional"}) {
            if (server.contains(flag) && !server[flag].is_boolean()) {
                throw std::runtime_error("MCP server '" + name + "' in " + path + ": \"" + flag +
                                         "\" must be true or false, got " +
                                         server[flag].dump(-1, ' ', false, gaia::json::error_handler_t::replace)
                                             .substr(0, 200) +
                                         ". Fix that value in the file and run again.");
            }
        }
        if (server.value("disabled", false)) continue;
        // "optional" is this file's own word for "start without it"; the server never sees it.
        if (!server.value("optional", false)) required.insert(name);
        server.erase("optional");
        specs.emplace(name, std::move(server));
    }
    std::map<std::string, std::string> failed;
    try {
        failed = agent.startMcpServers(specs, std::chrono::seconds(3), required);
    } catch (const std::invalid_argument& e) {
        // A wrong entry stops the agent even when optional.
        throw std::runtime_error(std::string(e.what()) + " (MCP config " + path + ")");
    }
    for (const auto& [name, why] : failed) {
        if (required.count(name)) {
            throw std::runtime_error("Could not connect MCP server '" + name + "' from " + path +
                                     ". " + why + " Fix or disable it, or mark it "
                                     "\"optional\": true to start without it, then retry.");
        }
        std::cerr << "gaiacpp: MCP server '" << name << "' (" << path
                  << ") could not be reached and is marked optional, so its tools are not "
                     "available in this session. " << why << "\n";
    }
}

// An explicit MCP config replaces the servers the user set up in GAIA, as an explicit file does for the Python agent.
void connectMcpServers(gaia::GaiaAgent& agent, const Settings& settings, bool noWeb) {
    if (!settings.mcpConfig.empty()) {
        connectMcp(agent, settings.mcpConfig);
        if (!noWeb) gaia::context7::registerSearch(agent.toolRegistry(), agent.fastMode());
        return;
    }
    agent.connectUserMcpServers();
}

// The configured skill set, then the withheld tools: after the MCP servers connect, so their
// tools can be named; one connected later can't add one back.
void applyLaunchConfig(gaia::GaiaAgent& agent, const Cli& cli, const Settings& settings) {
    // What a skill load reports goes to stderr: stdout may be a -p run's answer.
    struct ToStderr {
        std::streambuf* saved = std::cout.rdbuf(std::cerr.rdbuf());
        ~ToStderr() { std::cout.rdbuf(saved); }
    } redirect;
    agent.applyLaunchConfig(cli.disallowedTools, settings.file.empty() ? "" : "settings file " + settings.file,
                            nullptr, cli.allowedTools);
    // The agent's own flag: a plain -p run gets full access without --full-access.
    // The stdio server installs its own: there full access can change while it runs.
    if (agent.fullAccess() && cli.mode != Cli::Mode::Stdio) {
        agent.toolRegistry().setRunObserver(gaia::shellAuditObserver(
            [] { return true; }, [] { return gaia::BashTools::defaultSession().cwd(); }));
    }
}

std::string readAll(std::istream& in) {
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

// The working directory first (relative paths resolve there), then --allow-dir.
gaia::GaiaAgent::Options agentOptions(const Cli& cli, const Settings& settings) {
    gaia::GaiaAgent::Options o;
    o.mcpToolLimit = cli.mcpToolLimit;
    o.chunkSize = cli.chunkSize;
    o.chunkOverlap = cli.chunkOverlap;
    o.maxIndexedFiles = cli.maxIndexedFiles;
    o.maxTotalChunks = cli.maxTotalChunks;
    o.maxChunks = cli.maxChunks;
    o.embeddingModel = settings.embeddingModel;
    o.browser = !cli.noBrowser && !cli.noWeb;
    o.webLimits = cli.webLimits;
    o.fileTools = !cli.noFileTools;
    o.scratchpad = !cli.noScratchpad;
    o.filesystemIndexPath = cli.filesystemIndexPath;
    o.scratchpadDbPath = cli.scratchpadDbPath;
    o.imageTools = !cli.noMedia && !cli.noImageGeneration;
    o.enable3dTools = o.imageTools && cli.enable3dTools;
    o.enableImageEditing = o.imageTools && cli.enableImageEditing;
    o.audioGeneration = !cli.noMedia && !cli.noAudioGeneration;
    if (!cli.noMedia) o.transcribeModel = settings.transcribeModel;
    o.audioBaseUrl = settings.audioBaseUrl;
    if (o.imageTools) o.imageModel = settings.imageModel;
    o.visionModel = cli.visionModel;
    o.webTools = !cli.noWeb && !cli.bareWeb;
    o.webOff = cli.noWeb;
    o.skills = !cli.noSkills;
    o.learnedSkills = !cli.noLearnedSkills;
    o.memory = !cli.noMemory;
    o.documents = !cli.noDocuments;
    o.documentsOff = cli.noDocuments;
    o.vision = !cli.noVision;
    o.visionOff = cli.noVision;
    o.screenshots = cli.screenshots;
    o.desktop = !cli.apiRequest && (cli.mode == Cli::Mode::Stdio || cli.mode == Cli::Mode::Interactive);
    o.fullAccess = cli.fullAccess;
    o.maxHelpers = settings.maxHelpers;
    std::error_code ec;
    o.workspaceRoots.push_back(fs::current_path(ec).u8string());
    for (const auto& d : cli.allowDirs) {
        if (!fs::is_directory(d, ec)) usageError("--allow-dir " + d + " is not a folder");
        o.workspaceRoots.push_back(fs::absolute(d).u8string());  // argv is in the code page
    }
    std::optional<std::vector<std::string>> allowed;
    try {
        allowed = gaia::envAllowedPaths();  // a malformed scope stops the run before any tool can use it
    } catch (const std::invalid_argument& e) {
        usageError(e.what());
    }
    // Full access builds no folder scope, so it could not apply the setting. --stdio keeps the scope.
    if (allowed && cli.fullAccess && !cli.appChild()) {
        usageError("Full access (--full-access, --yolo, or \"yolo\": true in the settings file) and "
                   "GAIA_ALLOWED_PATHS can't be used together: full access lifts the folder scope that "
                   "GAIA_ALLOWED_PATHS narrows. Drop one of them.");
    }
    return o;
}

// For a run where a switch answers the approvals and no person does.
gaia::GaiaAgent::Options unattended(gaia::GaiaAgent::Options o) {
    o.unattended = true;
    return o;
}

std::atomic<int> g_signals{0};

// The server answers and the model is on disk, before a person waits on a load.
void checkModelOnDisk(const Cli& cli, const Settings& settings) {
    if (cli.useClaude) return;  // Direct chat has no local model to provision.
    gaia::LemonadeClient client(gaia::LemonadeClientConfig{settings.cfg.baseUrl});
    client.setApiKey(gaia::resolveApiKey(settings.cfg), settings.cfg.apiKeyHeader);
    client.setAbortCheck([] { return g_signals.load() > 0; });  // the first Ctrl+C ends a download
    gaia::checkServerAndModel(client, settings.cfg.modelId, settings.server, cli.yes, gaia::terminalPrompt());
}

std::atomic<gaia::Agent*> g_agent{nullptr};

// How far a -p turn got before it threw, for the record main() prints after the agent is gone.
struct PartialTurn {
    int steps = 0;
    int toolCalls = 0;
    int toolErrors = 0;
};
PartialTurn g_partialTurn;
std::atomic<gaia::ApiServer*> g_server{nullptr};

// How long `serve`, `acp` and --mcp have to stop cleanly after SIGTERM or Ctrl+C before they exit anyway.
constexpr unsigned kStopGraceSeconds = 10;

bool stopAsked() { return g_signals.load() > 0; }

// First signal: stop gracefully. A second one exits at once, since a blocking
// model call or tool can't see the cancel flag until it returns.
extern "C" void onSignal(int) {
    if (g_signals.fetch_add(1) > 0) std::_Exit(130);
#ifndef _WIN32
    // A server must go down when told to, even if a request never reaches a cancel point.
    if (g_server.load()) alarm(kStopGraceSeconds);
#endif
    if (auto* s = g_server.load()) s->stop();
    if (auto* a = g_agent.load()) a->requestCancel();
}

#ifndef _WIN32
extern "C" void onStopGraceOver(int) { std::_Exit(143); }
#endif

std::function<void(const gaia::json&)> writeStepLog(gaia::GaiaAgent& agent, const Cli& cli, bool tui = false);

// Tools/list and tools/call can finish connecting a server after startup.
// Report those diagnostics without writing progress or chat output to the transport.
class McpConsole final : public gaia::SilentConsole {
public:
    void printWarning(const std::string& message) override { std::cerr << "gaiacpp: warning: " << message << "\n"; }
    void printError(const std::string& message) override { std::cerr << "gaiacpp: error: " << message << "\n"; }
};

// Tools only: the calling program brings its own model, so none is contacted.
int runMcp(const Cli& cli) {
    // stdout is the transport; anything else printed goes to stderr.
    std::ostream transport(std::cout.rdbuf());
    std::cout.rdbuf(std::cerr.rdbuf());
    const Settings settings = buildSettings(cli);
    gaia::AgentConfig cfg = settings.cfg;
    cfg.silentMode = true;
    gaia::GaiaAgent::Options options = unattended(agentOptions(cli, settings));
    options.uncheckedNeedsFullAccess = true;
    // Many MCP clients give up on a call after 60 seconds.
    options.searchPatience = std::chrono::seconds(45);
    options.searchPatiencePerCall = true;
    gaia::GaiaAgent agent(cfg, options);
    pinConfig(agent, cfg);
    agent.setOutputHandler(std::make_unique<McpConsole>());
    agent.setToolConfirmCallback([skip = cli.skipPermissions](const std::string& tool, const gaia::json&) {
        if (!skip) {
            std::cerr << "[gaiacpp] denied " << tool
                      << " (nobody to ask over MCP; pass --dangerously-skip-permissions to allow)\n";
        }
        return skip ? gaia::ToolConfirmResult::ALLOW_ONCE : gaia::ToolConfirmResult::UNATTENDED;
    });
    agent.setUnattendedRemedy(
        "Use your MCP client's own file tools, or, if you configured gaiacpp manually, "
        "add --dangerously-skip-permissions to that server's arguments.");
    if (cli.preApproveTools && !cli.skipPermissions) agent.setPreApproval([] { return true; });
    if (!settings.mcpConfig.empty()) connectMcp(agent, settings.mcpConfig);
    applyLaunchConfig(agent, cli, settings);
    writeStepLog(agent, cli);
    gaia::StoppableStdin input(stopAsked, std::chrono::seconds(kStopGraceSeconds));
    std::istream in(&input);
    gaia::McpStdioServer server(agent, "gaiacpp", GAIACPP_VERSION, in, transport);
    const gaia::CommandCancelScope stopCommands(stopAsked);
    g_agent = &agent;
    server.run();
    g_agent = nullptr;
    return 0;
}

// False once stdout is a pipe nobody reads any more.
bool stdoutHasReader() {
#ifdef _WIN32
    const HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    if (out == nullptr || out == INVALID_HANDLE_VALUE) return false;
    if (GetFileType(out) != FILE_TYPE_PIPE) return true;
    // An empty write reaches no reader but still fails on a broken pipe.
    DWORD written = 0;
    if (WriteFile(out, "", 0, &written, nullptr)) return true;
    const DWORD err = GetLastError();
    return err != ERROR_BROKEN_PIPE && err != ERROR_NO_DATA;
#else
    struct pollfd p {};
    p.fd = STDOUT_FILENO;
    p.events = POLLOUT;
    if (poll(&p, 1, 0) < 0) return true;
    return (p.revents & (POLLERR | POLLHUP | POLLNVAL)) == 0;
#endif
}

// A new -p session id. The random tail keeps two runs started in the same second apart.
std::string newPrintSessionId() {
    std::random_device rd;
    char tail[9];
    std::snprintf(tail, sizeof tail, "%08x", static_cast<unsigned>(rd()));
    return gaia::SessionStore::generateId() + "-" + tail;
}

// Keep explicit GAIA_STEP_LOG records intact. An automatically named trace
// omits message text, tool arguments and errors because they can contain user data.
// Returns the writer, for lines that are not steps; empty when nothing is written.
std::function<void(const gaia::json&)> writeStepLog(gaia::GaiaAgent& agent, const Cli& cli, bool tui) {
    std::string path = startupEnv()[gaia::Setting::StepLog];
    // Capture stdout before print mode redirects progress to stderr.
    std::streambuf* wire = cli.outputFormat == "stream-json" ? std::cout.rdbuf() : nullptr;
    if (path.empty() && !cli.trace && !cli.stats && !wire) return {};
    const bool automatic = cli.trace && path.empty();
    if (automatic) {
        const auto home = gaia::gaiaHome();
        if (home.empty()) throw std::runtime_error("--trace needs a home folder or GAIA_STEP_LOG");
        const auto dir = fs::u8path(home) / "traces";
        gaia::makePrivateDir(dir.u8string());
        path = (dir / (newPrintSessionId() + "-gaiacpp.jsonl")).u8string();
        gaia::makePrivateFile(path);
    }
    // Helpers may finish concurrently and outlive the main turn.
    struct Writer {
        std::mutex mutex;
        std::ofstream log;
    };
    auto writer = std::make_shared<Writer>();
    if (!path.empty()) {
        writer->log.open(fs::u8path(path), std::ios::app);
        if (!writer->log) {
            throw std::runtime_error("Cannot write the step log at " + path +
                                     ". Point GAIA_STEP_LOG at a writable file, or unset it.");
        }
        if (cli.trace) std::cerr << "gaiacpp trace: " << path << '\n';
    }
    const auto write = [writer, automatic, stats = cli.stats, tui, &agent, wire](const gaia::json& step) {
        std::lock_guard<std::mutex> lock(writer->mutex);
        if (stats && step.value("kind", "") == "llm") {
            std::ostringstream line;
            line << "[stats] " << step.value("wall_s", 0.0) << "s, "
                 << step.value("input_tokens", 0) << " input tokens, "
                 << step.value("output_tokens", 0) << " output tokens";
            if (tui) agent.console().printInfo(line.str());
            else std::cerr << line.str() << '\n';
        }
        if (wire) {
            gaia::json event = step;
            event["schema"] = "gaiacpp.step/1";
            std::ostream out(wire);
            out << event.dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
        }
        if (!writer->log.is_open()) return;
        gaia::json line;
        if (automatic) {
            for (const auto* key : {"kind", "step", "name", "ok", "wall_s", "ttft_s", "input_tokens",
                                    "output_tokens", "cached_tokens", "llm_retries", "rate_limited",
                                    "native_tool_calls", "reply_chars", "result_chars", "phase", "max_tokens",
                                    "reasoning_budget", "reasoning_bytes", "prior_reasoning_bytes", "first_tool_s",
                                    "tool_argument_bytes", "usage_estimated", "reasoning_stopped", "batch_rejected"}) {
                if (step.contains(key)) line[key] = step[key];
            }
            // A server can put arbitrary text in its stop reason. Only standard
            // labels and token counts belong in an automatically created trace.
            if (const auto reason = step.find("finish_reason"); reason != step.end() && reason->is_string()) {
                for (const auto* known : {"stop", "length", "tool_calls", "function_call", "content_filter"}) {
                    if (*reason == known) line["finish_reason"] = known;
                }
            }
            if (step.value("kind", "") == "discarded_reply" && step.contains("usage")) {
                const auto& usage = step["usage"];
                for (const auto* key : {"prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens",
                                        "peak_context_tokens"}) {
                    if (usage.contains(key) && usage[key].is_number_integer()) line["usage"][key] = usage[key];
                }
                if (usage.contains("estimated") && usage["estimated"].is_boolean()) {
                    line["usage"]["estimated"] = usage["estimated"];
                }
            }
        } else {
            line = step;
        }
        line["schema"] = "gaiacpp.step/1";
        writer->log << line.dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
        if (!writer->log) {
            writer->log.close();
            std::cerr << "gaiacpp: step log write failed. Check available disk space.\n";
        }
    };
    agent.setStepLogger(write);
    return write;
}

void indexNamedDocuments(gaia::GaiaAgent& agent, const Cli& cli) {
    if (!cli.libraryDocuments.empty()) {
        std::vector<std::string> paths;
        for (const auto& path : cli.libraryDocuments) paths.push_back(fs::path(path).u8string());
        agent.setDocumentLibrary(paths);
    }
    for (const auto& path : cli.indexPaths) agent.indexForUser(fs::path(path).u8string(), false);
    for (const auto& path : cli.watchDirs) agent.indexForUser(fs::path(path).u8string(), true);
}

// Queries and controls on stdin, events on stdout.
int runStdio(const Cli& cli) {
#ifdef _WIN32
    // A text-mode stdin ends at a 0x1A byte, which a line may carry. Each line's CR is still trimmed.
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    // stdout is the wire; anything else printed goes to stderr.
    std::ostream wire(std::cout.rdbuf());
    std::cout.rdbuf(std::cerr.rdbuf());
    try {
        const std::string surface = gaia::StdioServer::surfaceFromEnv();
        const Settings settings = buildSettings(cli);
        gaia::AgentConfig cfg = settings.cfg;
        if (cli.resendAcrossRequests) {
            if (cli.noMemory || surface == "messaging")
                usageError("--resend-reasoning-across-requests is unavailable for private or messaging sessions");
            if (gaia::fastModeEnabled())
                usageError("--resend-reasoning-across-requests requires a full session. Set GAIA_FAST=0.");
            if (!cfg.resendReasoning)
                usageError("--resend-reasoning-across-requests requires within-turn reasoning (GAIA_RESEND_REASONING=1)");
            cfg.resendReasoningAcrossRequests = true;
        }
        cfg.silentMode = true;
        cfg.debug = cli.debug || cli.dev;
        const gaia::NativeToolCalls launchMode = cfg.nativeToolCalls;
        gaia::applyStdioModel(cfg, cfg.modelId, launchMode);
        gaia::GaiaAgent::Options options = agentOptions(cli, settings);
        // Here --full-access turns approval prompts off; it does not widen the folders.
        options.fullAccess = false;
        if (surface == "messaging") options.desktop = false;
        options.stepList = !cli.noStepList;
        gaia::GaiaAgent agent(cfg, options);
        agent.setAppSurface(surface);
        pinConfig(agent, cfg);
        connectMcpServers(agent, settings, cli.noWeb);
        applyLaunchConfig(agent, cli, settings);
        indexNamedDocuments(agent, cli);
        writeStepLog(agent, cli);

        gaia::StdioOptions so;
        so.fullAccess = cli.fullAccess || cli.skipPermissions;
        if (cli.workspace && (cli.fullAccess || cli.skipPermissions))
            usageError("--workspace conflicts with full access or automatic approval of all tools");
        so.workspace = cli.workspace;
        so.acceptEdits = cli.acceptEdits;
        so.preApproveTools = cli.preApproveTools;
        so.apiRequest = cli.apiRequest;
        if (cli.questions && surface == "messaging")
            usageError("--stdio-questions is unavailable for messaging");
        so.questions = cli.questions;
        so.dev = cli.dev;
        so.agentVersion = GAIACPP_VERSION;
        // UTF-8, as the server reads it: workspaceRoots holds the code page's spelling.
        so.editRoots = {gaia::workingFolderUtf8()};
        so.memory = options.memory;
        so.nativeTools = launchMode;
        so.chat = settings.chat;
        so.unsetWindow = settings.windowSet ? 0 : kUnsetWindow;
        so.hostAlive = stdoutHasReader;
        so.exitWhenHostGone = true;
        so.historyFile = cli.historyFile;
        so.sessionKind = cli.sessionKind;
        gaia::StdioServer server(agent, std::cin, wire, so);
        g_agent = &agent;
        const int code = server.run();
        g_agent = nullptr;
        // The reader may still be blocked on stdin, which a normal exit would wait for.
        if (code != 0 || server.hostGone()) {
            gaia::releaseAllScratchDirs();
            std::cerr.flush();
            std::_Exit(code);
        }
        return code;
    } catch (const std::exception& e) {
        // The UI reads the failure off the wire; main() prints it on stderr.
        wire << gaia::json{{"type", "error"}, {"detail", std::string("gaiacpp could not start: ") + e.what()}}
                    .dump(-1, ' ', false, gaia::json::error_handler_t::replace)
             << std::endl;
        throw;
    }
}

// An Agent Client Protocol client's agent: JSON-RPC on stdin and stdout. Each ACP
// session is a stdio session of its own, built when the client asks for it.
int runAcp(const Cli& cli) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    // stdout is the wire; anything else printed goes to stderr.
    std::ostream wire(std::cout.rdbuf());
    std::cout.rdbuf(std::cerr.rdbuf());
    std::string folder;  // the first session's: a process has one working directory
    const gaia::AcpBackendFactory factory = [&cli, &folder](const gaia::AcpSessionRequest& request,
                                                            gaia::AcpEventSink sink)
        -> std::unique_ptr<gaia::AcpBackend> {
        std::error_code ec;
        const bool first = folder.empty();
        if (first) {
            fs::current_path(fs::u8path(request.cwd), ec);
            if (ec) throw std::runtime_error("Cannot work in " + request.cwd + ": " + ec.message());
        } else if (!fs::equivalent(fs::u8path(folder), fs::u8path(request.cwd), ec) || ec) {
            throw std::runtime_error("This gaiacpp acp process already works in " + folder +
                                     ", and a process has one working folder. Start another "
                                     "gaiacpp acp for " + request.cwd + ".");
        }
        const Settings settings = buildSettings(cli);
        gaia::AgentConfig cfg = settings.cfg;
        cfg.silentMode = true;
        cfg.debug = cli.debug;
        const gaia::NativeToolCalls launchMode = cfg.nativeToolCalls;
        gaia::applyStdioModel(cfg, cfg.modelId, launchMode);
        gaia::GaiaAgent::Options options = agentOptions(cli, settings);
        // As with --stdio, --full-access turns approval prompts off; it does not widen the folders.
        options.fullAccess = false;
        auto agent = std::make_unique<gaia::GaiaAgent>(cfg, options);
        pinConfig(*agent, cfg);
        connectMcpServers(*agent, settings, cli.noWeb);
        // The servers the client handed this session, such as the chat's own tools.
        const auto requested = request.mcpServers.get<std::map<std::string, gaia::json>>();
        std::set<std::string> required;
        for (const auto& [name, _] : requested) required.insert(name);
        auto failed = agent->startMcpServers(requested, std::chrono::seconds(3), required);
        for (auto& [name, why] : failed) {
            while (!why.empty() && (why.back() == '.' || std::isspace(static_cast<unsigned char>(why.back())))) {
                why.pop_back();
            }
            throw std::runtime_error("Could not connect the MCP server '" + name +
                                     "' the client passed with this session: " + why +
                                     ". Fix or remove it in the client, then start a new session.");
        }
        applyLaunchConfig(*agent, cli, settings);
        writeStepLog(*agent, cli);

        gaia::StdioOptions so;
        so.fullAccess = cli.fullAccess || cli.skipPermissions;
        so.acceptEdits = cli.acceptEdits;
        so.preApproveTools = cli.preApproveTools;
        so.agentVersion = GAIACPP_VERSION;
        so.editRoots = {gaia::workingFolderUtf8()};
        so.memory = options.memory;
        so.nativeTools = launchMode;
        so.chat = settings.chat;
        so.unsetWindow = settings.windowSet ? 0 : kUnsetWindow;
        so.reasoningDeltas = true;  // ACP clients show them as the agent's thoughts
        auto backend = std::make_unique<gaia::StdioAcpBackend>(std::move(agent), std::move(so), std::move(sink));
        // Only a session that started claims the folder; a failed one leaves the next free to choose.
        if (first) folder = request.cwd;
        return backend;
    };
    gaia::AcpOptions ao;
    ao.agentVersion = GAIACPP_VERSION;
    gaia::StoppableStdin input(stopAsked, std::chrono::seconds(kStopGraceSeconds));
    std::istream in(&input);
    gaia::AcpServer server(in, wire, factory, ao);
    usageErrorsThrow = true;
    const int code = server.run();
    // A stop lets the commands its turns run end first.
    for (int i = 0; i < 50 && stopAsked() && server.busy(); ++i) {
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    // A model call in flight can't be interrupted, and the client is no longer there to read its answer.
    if (server.busy()) {
        gaia::releaseAllScratchDirs();
        std::cerr.flush();
        std::_Exit(code);
    }
    return code;
}

struct PrintSession {
    std::string id;
    std::vector<gaia::Message> history;  // empty for a new session
};

// Whether two working folders are the same one: full, normalized paths, on Windows regardless of case.
bool sameFolder(const std::string& a, const std::string& b) {
    if (a.empty() || b.empty()) return false;
    const auto normal = [](const std::string& p) {
        std::error_code ec;
        fs::path full = fs::weakly_canonical(fs::u8path(p), ec);
        if (ec) full = fs::u8path(p).lexically_normal();
        std::wstring w = full.wstring();
        while (w.size() > 1 && (w.back() == L'/' || w.back() == L'\\')) w.pop_back();
#ifdef _WIN32
        for (auto& c : w) c = static_cast<wchar_t>(std::towlower(c));
#endif
        return w;
    };
    return normal(a) == normal(b);
}

// --resume's session, the folder's latest for --continue, else a new one. Never a quiet fresh start.
PrintSession openPrintSession(const Cli& cli, const gaia::SessionStore& store, const std::string& folder) {
    if (cli.resumeGiven) {
        if (!store.exists(cli.resume)) {
            throw std::runtime_error("No saved session '" + cli.resume + "' in " + store.directory() +
                                     ". Pass a session_id an earlier --output-format json run reported, or "
                                     "drop --resume to start a new session.");
        }
        PrintSession resumed;
        resumed.history = store.loadForResume(cli.resume, resumed.id);
        if (resumed.id != cli.resume && !cli.quiet && (cli.mode == Cli::Mode::Print || cli.noSessionPersistence)) {
            std::cerr << "Imported legacy chat text. The original is unchanged. Reattach documents as needed.\n";
        }
        return resumed;
    }
    if (!cli.continueLast) return {newPrintSessionId(), {}};
    // The time saved in the session decides, which list() sorts by: file times can be whole seconds, and
    // copying or syncing the folder changes them. Only a file that can't be read has nothing else to go by.
    const std::vector<gaia::SessionInfo> saved = store.list();
    const auto writtenAt = [](const gaia::SessionInfo& info) {
        std::error_code ec;
        const auto written = fs::last_write_time(fs::u8path(info.file), ec);
        if (ec) {
            throw std::runtime_error("Cannot read when session file " + info.file + " was saved (" + ec.message() +
                                     "), so --continue can't tell which session is the latest. Pass --resume ID "
                                     "instead.");
        }
        return written;
    };
    const gaia::SessionInfo* latest = nullptr;
    for (const auto& info : saved) {
        // Unreadable files come last, and one of them might be this folder's newest.
        if (info.problem.empty() ? !latest && sameFolder(info.workingDirectory, folder)
                                 : !latest || writtenAt(info) >= writtenAt(*latest)) {
            latest = &info;
        }
    }
    if (!latest) {
        throw std::runtime_error("No gaiacpp -p session was saved in " + folder +
                                 ", so --continue has nothing to carry on. Drop --continue to start one "
                                 "here, or pass --resume ID for a session saved in another folder.");
    }
    if (!latest->problem.empty()) {
        throw std::runtime_error("The newest saved session file, " + latest->file + ", can't be read (" +
                                 latest->problem + "), so --continue can't tell whether it is this folder's "
                                 "last session. Repair or remove that file, or pass --resume ID.");
    }
    const std::string id = fs::u8path(latest->file).stem().u8string();
    return {id, store.load(id)};
}

// --json-schema: the schema itself when the value is JSON text, else a file holding it.
gaia::json loadResultSchema(const std::string& value) {
    const std::string text = gaia::detail::trim(value);
    std::string where = "--json-schema";
    gaia::json schema;
    if (!text.empty() && (text[0] == '{' || text[0] == '[' || text == "true" || text == "false")) {
        schema = gaia::json::parse(text, nullptr, false);
        if (schema.is_discarded()) throw std::runtime_error("--json-schema is not valid JSON. Pass a JSON Schema object, or a file that holds one.");
    } else {
        std::ifstream in(fs::u8path(value), std::ios::binary);
        if (!in) throw std::runtime_error("Cannot read --json-schema " + value + ". Pass a JSON Schema file, or the schema itself.");
        where += " " + value;
        schema = gaia::json::parse(readAll(in), nullptr, false);
        if (schema.is_discarded()) throw std::runtime_error(where + " is not valid JSON. Fix the file and run again.");
    }
    if (const std::string problem = gaia::resultSchemaProblem(schema); !problem.empty()) {
        throw std::runtime_error(where + " can't be checked in full: " + problem +
                                 ". Use only the keywords listed in the gaiacpp guide, then run again.");
    }
    return schema;
}

// The one repair attempt: the answer, the schema and what is wrong, sent to the run's model with no tools.
// Returns the reply's text, and adds the request to the turn's counters in `result`.
std::string repairToSchema(const gaia::AgentConfig& cfg, const gaia::json& schema, const std::string& answer,
                           const std::vector<std::string>& problems, gaia::json& result) {
    std::string listed;
    for (const auto& p : problems) listed += "- " + p + "\n";
    gaia::json body = {
        {"model", cfg.modelId},
        {"max_tokens", cfg.replyTokenLimit()},
        {"temperature", 0},
        {"messages",
         gaia::json::array(
             {{{"role", "system"},
               {"content", "You rewrite an answer as JSON that meets a JSON Schema. Keep the answer's facts; do not "
                           "add any. Reply with only the JSON value: no other text and no code fence."}},
              {{"role", "user"},
               {"content", "JSON Schema:\n" + schema.dump(2) + "\n\nAnswer:\n" + answer +
                               "\n\nWhy it does not meet the schema:\n" + listed}}})}};
    // GAIA's level for hosted models isn't for a side call, and this one couldn't ask again without it.
    if (!cfg.reasoningEffort.empty() && !cfg.reasoningEffortOptional) body["reasoning_effort"] = cfg.reasoningEffort;
    gaia::LemonadeClient client(gaia::LemonadeClientConfig{cfg.baseUrl, cfg.modelId, cfg.contextSize, cfg.debug});
    client.setApiKey(gaia::resolveApiKey(cfg), cfg.apiKeyHeader);
    // Counted whether or not it succeeds: it was sent.
    const auto sent = std::chrono::steady_clock::now();
    const auto record = [&](const gaia::json& reply, const std::string& error) {
        const double wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - sent).count();
        result["llm_calls"] = result.value("llm_calls", 0) + 1;
        gaia::json call = {{"step", result.value("steps_taken", 0)}, {"purpose", "schema_repair"},
                           {"wall_s", std::round(wall * 1000) / 1000}, {"input_tokens", 0}, {"cached_tokens", 0},
                           {"output_tokens", 0}};
        if (reply.is_object() && reply.contains("usage") && reply["usage"].is_object()) {
            call["input_tokens"] = reply["usage"].value("prompt_tokens", 0);
            call["output_tokens"] = reply["usage"].value("completion_tokens", 0);
        }
        if (!error.empty()) call["error"] = error;
        if (result.contains("telemetry") && result["telemetry"].is_object()) {
            gaia::json& calls = result["telemetry"]["llm_calls"];
            if (!calls.is_array()) calls = gaia::json::array();
            calls.push_back(call);
        }
    };
    gaia::json reply;
    try {
        reply = gaia::json::parse(client.chatCompletions(body), nullptr, false);
    } catch (const std::exception& e) {
        record(gaia::json(), e.what());
        throw;
    }
    record(reply, "");
    if (reply.is_object() && reply.contains("usage") && reply["usage"].is_object()) {
        const gaia::json& u = reply["usage"];
        gaia::json& total = result["usage"];
        if (!total.is_object()) total = gaia::json::object();
        const int in = u.value("prompt_tokens", 0), outTokens = u.value("completion_tokens", 0);
        total["prompt_tokens"] = total.value("prompt_tokens", 0) + in;
        total["completion_tokens"] = total.value("completion_tokens", 0) + outTokens;
        total["total_tokens"] = total.value("total_tokens", 0) + in + outTokens;
        total["peak_context_tokens"] = (std::max)(total.value("peak_context_tokens", 0), in + outTokens);
    }
    if (!reply.is_object() || !reply.contains("choices") || !reply["choices"].is_array() || reply["choices"].empty() ||
        !reply["choices"][0].contains("message") || !reply["choices"][0]["message"].value("content", gaia::json()).is_string()) {
        throw std::runtime_error("The model server's reply to the --json-schema repair request had no answer text in it.");
    }
    return reply["choices"][0]["message"]["content"].get<std::string>();
}

// Why an answer does not meet the schema; empty when it does, with the value in `value`.
std::vector<std::string> schemaProblems(const std::string& answer, const gaia::json& schema, gaia::json& value) {
    const std::optional<gaia::json> parsed = gaia::answerAsJson(answer);
    if (!parsed) return {"$: the answer is not a JSON value (it must be only JSON, or one ```json block)"};
    value = *parsed;
    return gaia::resultSchemaErrors(value, schema);
}

// The model supplies the command. Mask credentials before shortening it for stderr and the JSON result.
std::string refusalDetail(const std::string& text) {
    const auto masked = gaia::redactCredentials(gaia::maskCredentials(gaia::sanitizeTerminalText(text)));
    const auto line = gaia::utf8Clip(masked.substr(0, masked.find_first_of("\n\t")), 160);
    return line + (line.size() < masked.size() ? "…" : "");
}

std::string unattendedRefusal(const std::string& tool, const Cli& cli, const gaia::GaiaAgent::ShellRefusal& shell) {
    const std::string stopped = "I stopped before running '" + tool +
                                "' because it needs your approval, and this run has nobody to ask. ";
    if (gaia::isShellTool(tool)) {
        const std::string mode = cli.denyGated ? "--deny-gated" : "--accept-edits";
        std::string review = stopped;
        if (!shell.command.empty()) review += "The command was `" + refusalDetail(shell.command) + "`. ";
        if (shell.privateFetch) {
            return review + refusalDetail(shell.reason) + " Review the request in an interactive session. "
                            "For a trusted loopback service, name the exact host in GAIA_WEB_ALLOWED_HOSTS. " +
                   mode + " still requires approval for the command.";
        }
        if (!shell.reason.empty()) {
            review += "GAIA can't check where this command reads or writes because " + refusalDetail(shell.reason) +
                      ". If approved, it can reach outside the allowed folders. ";
        }
        review += "Review the command in an interactive session. Only for a trusted task, replace " + mode +
                  " with --dangerously-skip-permissions";
        if (gaia::envAllowedPaths()) return review + ". GAIA_ALLOWED_PATHS rules out --full-access.";
        review += cli.allowDirs.empty() ? " --allow-dir ." : " and keep --allow-dir";
        return review + " to retain folder limits and shell guardrails. --full-access would remove both.";
    }
    const std::string remedy =
        tool == "allow_path_access"
            ? "Use --allow-dir DIR to include a specific folder within the limits of GAIA_ALLOWED_PATHS."
            : cli.denyGated ? "Only for a trusted task, replace --deny-gated with --dangerously-skip-permissions."
            : "Re-run without --accept-edits to let this run use gated tools "
              "without asking, or with --full-access to also turn the shell guardrails off.";
    return stopped + remedy;
}

// The -p record's error_kind: why the run failed, in words a caller can branch on; null when it didn't.
gaia::json printErrorKind(bool isError, const std::string& status, bool refused, const gaia::json& result) {
    if (refused) return "refused";
    if (!isError) return nullptr;
    if (status == "cancelled") return "cancelled";
    if (result.contains("error_kind") && result["error_kind"].is_string()) return result["error_kind"];
    const gaia::json stop = result.value("stop_reason", gaia::json());
    for (const char* limit : {"step_limit", "time", "reply_limit", "time_limit_reached", "token_limit_reached"}) {
        if (stop == limit) return "limit";
    }
    return "task_failed";
}

// What is piped in beside a prompt, as text; empty when there is none.
std::string readPipedInput(const gaia::PipedInput& input) {
    gaia::PipedInput::Result piped = input.read(stopAsked);
    if (piped.stopped) throw gaia::SetupError("cancelled", "Stopped while reading the piped text.");
    if (!piped.unread.empty()) {
        std::cerr << "gaiacpp: standard input is open but " << piped.unread
                  << ", so the run goes on with the prompt alone. If you meant to pipe text in, save it to a file "
                     "first and add `< FILE`.\n";
    }
    size_t repaired = 0;
    std::string text = gaia::pipedText(std::move(piped.bytes), repaired);
    if (repaired > 0) {
        std::cerr << "gaiacpp: " << repaired << " byte(s) of the piped text are not UTF-8 and were read as Windows-1252; "
                     "some characters may be wrong.\n";
        text.insert(0, "[" + std::to_string(repaired) +
                           " byte(s) of this text were not UTF-8 and were read as Windows-1252; some characters may be "
                           "wrong.]\n");
    }
    return text.find_first_not_of(" \t\r\n") == std::string::npos ? std::string() : text;
}

// The library's errors carry the TUI's advice; a -p run says what a terminal user does (surface_hints.py "cli").
std::string headlessWording(std::string text) {
    static const std::pair<std::string, std::string> kSwaps[] = {
        {"Pick another model with /model in the TUI.",
         "Pick another model with --model, or change the default with "
         "`gaia config set default_model <model-id>`."},
        {"Run /provider in the TUI to reconnect the provider, and check your account's model access.",
         "Reconnect the provider with /provider in the TUI or under Settings > Models > Model provider in the "
         "Agent UI, then run the command again, and check your account's model access."},
        {"in the TUI provider settings",
         "with /provider in the TUI or under Settings > Models > Model provider in the Agent UI"},
    };
    for (const auto& [tui, cli] : kSwaps) {
        for (size_t at = text.find(tui); at != std::string::npos; at = text.find(tui, at + cli.size())) {
            text.replace(at, tui.size(), cli);
        }
    }
    return text;
}

class HeadlessConsole : public gaia::CleanConsole {
public:
    using Line = std::function<void(const gaia::json&)>;

    /// `statusLine` also gets each progress message, for a program that reads the run as it happens.
    explicit HeadlessConsole(Line statusLine = nullptr) : statusLine_(std::move(statusLine)) {}

    void printError(const std::string& message) override { CleanConsole::printError(headlessWording(message)); }
    void printToolProgress(const std::string& phase, const std::string& message) override {
        CleanConsole::printToolProgress(phase, message);
        if (statusLine_) statusLine_({{"kind", "status"}, {"phase", phase}, {"message", message}});
    }

private:
    Line statusLine_;
};

int runPrint(const Cli& cli) {
    const bool promptGiven = cli.prompt || !cli.promptFile.empty();
    const std::optional<gaia::PipedInput> pipedInput =
        promptGiven ? std::optional<gaia::PipedInput>(std::in_place) : std::nullopt;
    // Another program reads this run's output: colour codes would only be noise in it.
    gaia::ansi::setColourOff(cli.outputFormat != "text" || !gaia::ReplRunner::isInteractiveTerminal());
    const bool streamJson = cli.outputFormat == "stream-json";
    std::string prompt;
    if (cli.prompt) prompt = *cli.prompt;
    else if (!cli.promptFile.empty()) {
        std::ifstream in(cli.promptFile, std::ios::binary);
        if (!in) throw std::runtime_error("Cannot read prompt file " + cli.promptFile);
        prompt = readAll(in);
    } else {
        prompt = readAll(std::cin);
    }
    if (prompt.find_first_not_of(" \t\r\n") == std::string::npos) {
        usageError("-p needs a prompt: pass it as an argument, with --prompt-file, or on stdin");
    }

    const Settings settings = buildSettings(cli);
    // The flag beats the settings file. Passed on as written, as the prompt is.
    std::string appendSystemPrompt = settings.appendSystemPrompt;
    if (cli.appendSystemPrompt) {
        appendSystemPrompt = *cli.appendSystemPrompt;
    } else if (!cli.appendSystemPromptFile.empty()) {
        std::ifstream in(cli.appendSystemPromptFile, std::ios::binary);
        if (!in) throw std::runtime_error("Cannot read --append-system-prompt-file " + cli.appendSystemPromptFile);
        appendSystemPrompt = readAll(in);
        if (gaia::detail::trim(appendSystemPrompt).empty()) {
            throw std::runtime_error("--append-system-prompt-file " + cli.appendSystemPromptFile +
                                     " is empty: put the instructions in it, or drop the flag.");
        }
    }
    const std::optional<gaia::json> resultSchema =
        cli.jsonSchema.empty() ? std::nullopt : std::optional<gaia::json>(loadResultSchema(cli.jsonSchema));
    // The interactive session's store (<GAIA home>/sessions), so a -p session is a saved chat too.
    // Not opened for a run that neither saves nor carries on a session.
    std::optional<gaia::SessionStore> sessions;
    if (!cli.noSessionPersistence || cli.resumeGiven || cli.continueLast) sessions.emplace();
    const std::string folder = gaia::workingFolderUtf8();
    PrintSession session = sessions ? openPrintSession(cli, *sessions, folder) : PrintSession{};
    checkModelOnDisk(cli, settings);
    gaia::AgentConfig cfg = settings.cfg;
    cfg.silentMode = true;  // stdout carries only the answer
    // Streamed: bytes flow from the first second, so a proxy that drops idle connections (one egress
    // proxy dropped a 60 s non-streamed reply) keeps the call, and only a
    // streamed reply can be stopped at the reasoning budget. stdout is the answer's alone: what
    // streams goes to stderr with the rest of the run's progress.
    cfg.streaming = true;
    cfg.headless = true;  // nobody to send it again: cut-offs asked again up to ten times, dropped streams retried
    // Check after settings have been applied so even a saved yolo cannot override --deny-gated.
    if (cli.denyGated && (cli.skipPermissions || cli.fullAccess || cli.acceptEdits)) {
        usageError("--deny-gated conflicts with automatic approvals or full access");
    }
    const bool approved = !cli.denyGated && (cli.skipPermissions || !cli.acceptEdits);
    gaia::GaiaAgent::Options options = unattended(agentOptions(cli, settings));
    options.operatorApproved = approved;
    options.searchPatience = gaia::SearchPatience::kDefault;  // nobody is there to ask again
    // Nothing narrowed the folders (--allow-dir, GAIA_ALLOWED_PATHS), so the run has full access.
    if (approved && cli.allowDirs.empty() && !gaia::envAllowedPaths()) options.fullAccess = true;
    if (!gaia::detail::trim(appendSystemPrompt).empty()) options.appendSystemPrompt = appendSystemPrompt;
    if (resultSchema) options.answerSchema = resultSchema->dump(2);
    std::string refusal;
    const auto stopOnRefusal = [&refusal, &cli](const std::string& tool, const gaia::GaiaAgent::ShellRefusal& shell) {
        if (refusal.empty()) refusal = unattendedRefusal(tool, cli, shell);
        if (!cli.quiet) {
            std::cerr << "[gaiacpp] denied " << tool
                      << " (headless run started with " << (cli.acceptEdits ? "--accept-edits" : "--deny-gated") << ")\n";
        }
    };
    options.onShellApprovalRefused = stopOnRefusal;
    gaia::GaiaAgent agent(cfg, options);
    pinConfig(agent, cfg);
    if (!session.history.empty()) agent.setHistory(std::move(session.history));
    agent.setOutputHandler(std::make_unique<HeadlessConsole>());
    // Capture the real directory once, just as stdio does. A Windows short
    // name is not the canonical grant, and resolving it again at approval
    // time could follow a replaced directory to a different target.
    const auto editRoot = cli.acceptEdits ? gaia::workspaceGrantRoot(folder) : std::string();
    agent.setToolConfirmCallback([skip = approved, editRoot, stopOnRefusal](const std::string& tool, const gaia::json& args) {
        if (skip) return gaia::ToolConfirmResult::ALLOW_ONCE;
        if (!editRoot.empty() && gaia::acceptsEdit(tool, args, {editRoot})) return gaia::ToolConfirmResult::ALLOW_ONCE;
        const auto command = args.find("command");
        const bool hasCommand = gaia::isShellTool(tool) && command != args.end() && command->is_string();
        stopOnRefusal(tool, {hasCommand ? command->get<std::string>() : "", ""});
        return gaia::ToolConfirmResult::UNATTENDED;
    });
    agent.setCancelCheck([&refusal] { return !refusal.empty(); });
    agent.setUnattendedRemedy(cli.denyGated ? "This run denies gated tools (--deny-gated)."
                                           : "Run gaiacpp again without --accept-edits to allow it.");
    if (cli.preApproveTools && !approved && !cli.denyGated) agent.setPreApproval([] { return true; });
    {
        std::streambuf* saved = std::cout.rdbuf(std::cerr.rdbuf());
        try { connectMcpServers(agent, settings, cli.noWeb); } catch (...) { std::cout.rdbuf(saved); throw; }
        std::cout.rdbuf(saved);
    }
    applyLaunchConfig(agent, cli, settings);
    indexNamedDocuments(agent, cli);

    // Opened before the run so a bad path fails before any model time is spent.
    std::ofstream turnLog;
    if (const std::string& path = startupEnv()[gaia::Setting::TurnLog]; !path.empty()) {
        turnLog.open(fs::u8path(path), std::ios::app);
        if (!turnLog) {
            throw std::runtime_error(std::string("Cannot write the turn log at ") + path +
                                     ". Point GAIA_TURN_LOG at a writable file, or unset it.");
        }
    }
    const auto writeStep = writeStepLog(agent, cli);
    if (streamJson) agent.setOutputHandler(std::make_unique<HeadlessConsole>(writeStep));

    // Last, so start-up uses up the wait for a pipe that stays silent.
    if (pipedInput) agent.setTurnMaterial(readPipedInput(*pipedInput));
    g_agent = &agent;
    const auto t0 = std::chrono::steady_clock::now();
    // Progress goes to stderr; stdout carries only the answer. With --quiet the trace
    // goes nowhere instead: stdout is pointed at a null sink, so stderr stays clean too.
    struct NullStreambuf : std::streambuf {
        int overflow(int) override { return 0; }
    };
    NullStreambuf quietSink;
    std::streambuf* stdoutBuf = std::cout.rdbuf(cli.quiet ? &quietSink : std::cerr.rdbuf());
    gaia::json result;
    try {
        result = agent.processQuery(prompt);
    } catch (...) {
        std::cout.rdbuf(stdoutBuf);
        g_agent = nullptr;
        const gaia::Agent::TurnToolCallCounts calls = agent.turnToolCallCounts();
        g_partialTurn.steps = agent.turnStep();
        g_partialTurn.toolCalls = calls.calls;
        g_partialTurn.toolErrors = calls.errors;
        throw;
    }
    std::cout.rdbuf(stdoutBuf);
    if (result.contains("result") && result["result"].is_string()) {
        result["result"] = headlessWording(result["result"].get<std::string>());
    }
    const double secs =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    g_agent = nullptr;
    // Whatever the turn's status, so a follow-up can pick up from where it stopped. The agent has
    // already acted, so a failed save still reports the turn, just without a session_id.
    std::string sessionSaveError;
    if (!cli.noSessionPersistence) {
        try {
            sessions->save(session.id, agent.history(), folder);
        } catch (const std::exception& e) {
            sessionSaveError = e.what();
            std::cerr << "gaiacpp: warning: the run ended, but its session " << session.id
                      << " could not be saved, so --resume and --continue can't carry it on: " << e.what()
                      << "\n";
        }
    }

    // A finished answer must meet --json-schema: one repair request, then a failed run, never free text instead.
    std::optional<gaia::json> structured;
    std::vector<std::string> schemaErrors;
    if (resultSchema && refusal.empty() && result.value("status", "success") == "success") {
        gaia::json value;
        const std::string answer = result.value("result", "");
        schemaErrors = schemaProblems(answer, *resultSchema, value);
        if (!schemaErrors.empty()) {
            std::cerr << "gaiacpp: the answer does not meet --json-schema (" << schemaErrors.front()
                      << "); asking the model once to fix it\n";
            // A failed repair request fails the run like a bad repair, keeping the record and session.
            try {
                const std::string repaired = repairToSchema(cfg, *resultSchema, answer, schemaErrors, result);
                schemaErrors = schemaProblems(repaired, *resultSchema, value);
            } catch (const std::exception& e) {
                schemaErrors = {std::string("$: the repair request failed: ") + e.what()};
            }
        }
        if (schemaErrors.empty()) {
            structured = value;
        } else {
            result["status"] = "error";
            std::cerr << "gaiacpp: the answer still does not meet --json-schema after one repair attempt:\n";
            for (const auto& e : schemaErrors) std::cerr << "  " << e << "\n";
        }
    }

    const std::string status = refusal.empty() ? result.value("status", "success") : "error";
    const gaia::json usage = result.value("usage", gaia::json::object());
    const gaia::json helpers = agent.helperStats();
    // Helpers are separate agents: their retries are theirs to count, and the totals carry them too.
    const int llmRetries = result.value("llm_retries", 0) + helpers.value("llm_retries", 0);
    const int rateLimited = result.value("rate_limited", 0) + helpers.value("rate_limited", 0);
    // Same names as `gaia -p --output-format json`, so one reader takes both agents.
    gaia::json out = {{"type", "result"},
                      {"status", status},
                      {"is_error", status != "success" && !result.value("caveats_only", false)},
                      {"steps", result.value("steps_taken", 0)},
                      {"tool_errors", result.value("tool_errors", 0)},
                      {"model", cfg.modelId},
                      {"duration_s", std::round(secs * 10) / 10},
                      {"peak_rss_mb", std::round(selfPeakRssMb() * 10) / 10},
                      {"cpu_s", std::round(selfCpuSeconds() * 100) / 100},
                      {"num_steps", result.value("steps_taken", 0)},
                      {"num_llm_calls", result.value("llm_calls", 0)},
                      {"num_tool_calls", result.value("tool_calls", 0)},
                      {"error_count", result.value("tool_errors", 0)},
                      {"llm_retries", llmRetries},
                      {"rate_limited", rateLimited},
                      {"input_tokens", usage.value("prompt_tokens", 0)},
                      {"cached_tokens", usage.value("cached_tokens", 0)},
                      {"output_tokens", usage.value("completion_tokens", 0)},
                      {"peak_context_tokens", usage.value("peak_context_tokens", 0)},
                      {"cleared_tool_results", result.value("cleared_tool_results", 0)},
                      {"cleared_tool_tokens", result.value("cleared_tool_tokens", 0L)}};
    // The limit the turn ran under (null: none), and whether it is what ended the turn.
    if (result.contains("steps_limit") && result["steps_limit"].is_number_integer()) {
        const int stepsLimit = result["steps_limit"].get<int>();
        out["max_steps"] = stepsLimit == (std::numeric_limits<int>::max)() ? gaia::json(nullptr) : gaia::json(stepsLimit);
        out["step_limit_reached"] = status != "success" && result.value("steps_taken", 0) >= stepsLimit;
    }
    // What ended an incomplete turn early, such as time_limit_reached; absent when nothing did.
    if (result.contains("stop_reason") && result["stop_reason"].is_string()) out["stop_reason"] = result["stop_reason"];
    out["error_kind"] = printErrorKind(out["is_error"].get<bool>(), status, !refusal.empty(), result);
    if (!cli.noSessionPersistence) {
        if (sessionSaveError.empty()) {
            out["session_id"] = session.id;
            if (cli.resumeGiven && session.id != cli.resume) out["resumed_from"] = cli.resume;
        } else {
            out["session_saved"] = false;
            out["session_error"] = sessionSaveError;
        }
    }
    // A turn can carry an internal "estimated" flag without any counts.
    // In print mode an absent usage object means the server sent none.
    if (usage.value("total_tokens", 0) > 0 || usage.value("prompt_tokens", 0) > 0 ||
        usage.value("completion_tokens", 0) > 0 || usage.contains("reported")) {
        out["usage"] = usage;
    }
    if (helpers.value("runs", 0) > 0) out["helpers"] = helpers;
    if (result.value("caveats_only", false)) out["caveats_only"] = true;
    if (!schemaErrors.empty()) out["schema_errors"] = schemaErrors;
    // Each call with its masked arguments, so a run can be audited from stdout alone.
    out["tool_calls"] = result.contains("telemetry") ? result["telemetry"].value("tool_calls", gaia::json::array())
                                                     : gaia::json::array();
    if (turnLog.is_open()) {
        gaia::json line = out;
        line["schema"] = "gaiacpp.turn/1";
        line["llm_calls"] = result["telemetry"]["llm_calls"];
        line["tool_calls"] = result["telemetry"]["tool_calls"];
        turnLog << line.dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
    }
    // History may contain sensitive tool inputs and outputs. Keep it out of telemetry.
    if (cli.verbose) {
        out["conversation"] = gaia::json::array();
        for (const auto& message : agent.history()) out["conversation"].push_back(message.toJson());
    }
    if (!refusal.empty()) {
        // Quiet drops the trace, never the failure: a script must still get the reason.
        std::cerr << refusal << "\n";
        if (cli.outputFormat == "json" || streamJson) {
            out["result"] = refusal;
            out["error"] = refusal;
            std::cout << out.dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
        }
        return 1;
    }
    const bool failedRun = status != "success" && !(status == "incomplete" && result.value("caveats_only", false));
    // The trace that names the failure went to the quiet sink: one stderr line keeps the reason.
    if (cli.quiet && failedRun && schemaErrors.empty()) {
        std::string reason = result.value("result", "");
        reason = gaia::sanitizeTerminalText(gaia::utf8Clip(reason.substr(0, reason.find('\n')), 600));
        std::cerr << "gaiacpp: the run ended with status " << status << " ("
                  << out["error_kind"].get<std::string>() << ")" << (reason.empty() ? "" : ": " + reason) << "\n";
    }
    if (cli.outputFormat == "json" || streamJson) {
        out["result"] = result.value("result", "");
        if (structured) out["structured_result"] = *structured;
        std::cout << out.dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
    } else if (structured) {
        std::cout << structured->dump(-1, ' ', false, gaia::json::error_handler_t::replace) << std::endl;
    } else if (!resultSchema) {
        std::cout << gaia::answerForStdout(result.value("result", ""),
                                           gaia::ReplRunner::isInteractiveTerminal())
                  << std::endl;
    }  // with --json-schema, stdout carries only checked JSON; the answer is already on stderr
    // A finished turn whose answer only carries a caveat (a claim it didn't show) exits 0; the
    // caveat stays in the answer and the JSON (status incomplete, caveats_only true).
    return failedRun ? 1 : 0;
}

int runServe(const Cli& cli) {
    // Tools run unasked here, so a server anyone on this PC can reach would run their commands.
    if (cli.serveKeyEnv.empty()) {
        usageError("serve needs --server-key-env VAR naming a variable that holds the clients' key, "
                   "for example: SERVE_KEY=$(openssl rand -hex 32) gaiacpp serve --server-key-env SERVE_KEY");
    }
    const Settings settings = buildSettings(cli);
    gaia::AgentConfig cfg = settings.cfg;
    cfg.silentMode = true;
    gaia::GaiaAgent::Options options = unattended(agentOptions(cli, settings));
    options.searchPatience = gaia::SearchPatience::kDefault;
    gaia::GaiaAgent agent(cfg, options);
    pinConfig(agent, cfg);
    writeStepLog(agent, cli);
    agent.setOutputHandler(std::make_unique<gaia::CleanConsole>());
    // No person at the keyboard: the client that started the server owns safety.
    agent.setToolConfirmCallback([](const std::string&, const gaia::json&) {
        return gaia::ToolConfirmResult::ALLOW_ONCE;
    });
    if (!settings.mcpConfig.empty()) connectMcp(agent, settings.mcpConfig);
    applyLaunchConfig(agent, cli, settings);

    gaia::ServerOptions opts;
    opts.host = cli.host;
    opts.port = cli.port;
    opts.allowedOrigins = cli.allowedOrigins;
    opts.exposeToolRoutes = cli.exposeToolRoutes;
    opts.agentVersion = GAIACPP_VERSION;
    if (cli.noVision) opts.imagesOffNotice = gaia::GaiaAgent::visionOffNotice();
    if (!cli.serveKeyEnv.empty()) {
        opts.apiKey = gaia::getEnvVar(cli.serveKeyEnv.c_str());
        if (opts.apiKey.empty()) {
            usageError("--server-key-env names " + cli.serveKeyEnv + ", which is not set");
        }
    }
    // No session store: each request carries its conversation, and the REPL's
    // saved chats must not be readable or deletable over HTTP.
    gaia::ApiServer server(agent, opts);
    g_server = &server;
    g_agent = &agent;
    // One JSON line on stdout once bound, so a supervisor learns the real port.
    std::atomic<bool> failed{false};
    std::thread announce([&server, &cli, &cfg, &failed] {
        for (int i = 0; i < 500 && !server.isRunning() && !failed.load(); ++i) {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
        if (!server.isRunning()) return;
        const std::string url = "http://" + cli.host + ":" + std::to_string(server.port());
        std::cout << gaia::json{{"event", "ready"}, {"url", url}, {"model", cfg.modelId},
                                {"version", GAIACPP_VERSION}}.dump()
                  << std::endl;
        std::cerr << "gaiacpp " GAIACPP_VERSION " serving " << cfg.modelId << " on " << url
                  << " (Ctrl+C to stop)\n";
    });
    try {
        server.run();
    } catch (...) {
        failed.store(true);
        announce.join();
        throw;
    }
    announce.join();
    g_server = nullptr;
    g_agent = nullptr;
    return 0;
}

int runInteractive(const Cli& cli) {
    const Settings settings = buildSettings(cli);
    checkModelOnDisk(cli, settings);
    gaia::GaiaAgent::Options options = cli.skipPermissions ? unattended(agentOptions(cli, settings)) : agentOptions(cli, settings);
    options.operatorApproved = cli.skipPermissions;
    gaia::GaiaAgent agent(settings.cfg, options);
    pinConfig(agent, settings.cfg);
    if (cli.skipPermissions) {
        agent.setToolConfirmCallback([](const std::string&, const gaia::json&) {
            return gaia::ToolConfirmResult::ALLOW_ONCE;
        });
    } else if (cli.preApproveTools) {
        agent.setPreApproval([] { return true; });
    }
    connectMcpServers(agent, settings, cli.noWeb);
    applyLaunchConfig(agent, cli, settings);
    indexNamedDocuments(agent, cli);
    gaia::ReplRunner repl(agent);
    writeStepLog(agent, cli, repl.willUseTui());
    repl.addCommand("/clear", "Clear conversation history and temporary tables",
                    [&agent](const std::string&, gaia::Agent&) {
                        agent.clearSessionHistory();
                        std::cout << "Conversation history cleared.\n";
                    });
    if (!cli.noSessionPersistence || cli.resumeGiven || cli.continueLast) {
        auto store = std::make_shared<gaia::SessionStore>();
        if (cli.resumeGiven || cli.continueLast) {
            auto session = openPrintSession(cli, *store, gaia::workingFolderUtf8());
            if (cli.noSessionPersistence) agent.setHistory(std::move(session.history));
            // The REPL loads the original before choosing its next save ID.
            // A freshly imported legacy chat has not been saved under that ID yet.
            else repl.setResumeId(cli.resumeGiven ? cli.resume : session.id);
        }
        if (!cli.noSessionPersistence) repl.setSessionStore(store);
    }
    repl.addCommand("/model", "Show or change the active model", [&](const std::string& args, gaia::Agent& a) {
        const std::string model = gaia::detail::trim(args);
        if (model.empty()) return repl.emit("Current model: " + a.config().modelId);
        try {
            switchReplModel(a, model, settings);
            repl.emit("Model set to: " + model);
        } catch (const std::exception& e) {
            repl.emit("The model was not changed. " + std::string(e.what()));
        }
    });
    repl.run();
    return 0;
}

} // namespace

void printSkillsUsage() {
    std::cout <<
        "Usage:\n"
        "  gaiacpp skills list\n"
        "  gaiacpp skills install <folder>|<name>[@version] [--allow-experimental]\n"
        "  gaiacpp skills remove <name>\n\n"
        "Manage installed SKILL.md skills (local folder or hub).\n";
}

void printModelsUsage() {
    std::cout <<
        "Usage:\n"
        "  gaiacpp models list [options]\n"
        "  gaiacpp models pull <name> [--checkpoint C --recipe R] [--yes] [options]\n\n"
        "Options:\n"
        "  --checkpoint C      Model checkpoint when registering a user.* model\n"
        "  --recipe R          Model recipe when registering a user.* model\n"
        "  -y, --yes           Download without asking first\n"
        "  --base-url URL      OpenAI-compatible / Lemonade endpoint\n"
        "  --provider NAME     lemonade (default) or fireworks\n"
        "  --api-key-env VAR   Variable holding the endpoint key\n"
        "  --config FILE       Settings file\n"
        "  -h, --help          Show this help\n";
}

// gaiacpp skills list | install <folder>|<name>[@version] [--allow-experimental] | remove <name>
int runSkills(int argc, char** argv) {
    for (int i = 2; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "-h" || a == "--help") {
            printSkillsUsage();
            return 0;
        }
    }
    const std::string sub = argc > 2 ? argv[2] : "list";
    if (sub == "list") {
        gaia::SkillLibrary lib(gaia::gaiacppSkillRoots());
        if (lib.skills().empty()) std::cout << "No skills installed.\n";
        for (const auto& [name, s] : lib.skills()) {
            std::cout << name << "  (" << s.root << ")  " << s.description.substr(0, 90) << "\n";
        }
        for (const auto& f : lib.failures()) std::cerr << "unreadable: " << f << "\n";
        for (const auto& s : lib.shadowed()) std::cerr << "shadowed: " << s << "\n";
        return 0;
    }
    if (sub == "install" && argc > 3) {
        bool allowExperimental = false;
        for (int i = 4; i < argc; ++i) {
            if (std::string(argv[i]) == "--allow-experimental") allowExperimental = true;
            else usageError(std::string("unknown argument '") + argv[i] + "'");
        }
        std::string tier;
        const std::string what = argv[3];
        std::error_code ec;
        std::string where;
        if (fs::exists(what, ec)) {
            where = gaia::SkillLibrary::installFromFolder(what, gaia::SkillLibrary::userRoot(),
                                                          allowExperimental, &tier);
        } else {
            // name or name@version from the skill hub
            const size_t at = what.find('@');
            where = gaia::SkillLibrary::installFromHub(
                what.substr(0, at), at == std::string::npos ? "" : what.substr(at + 1),
                gaia::SkillLibrary::userRoot(), allowExperimental, &tier);
        }
        gaia::SkillLibrary lib(gaia::gaiacppSkillRoots());
        const std::string name = fs::path(where).filename().string();
        std::cout << "Installed " << name << " (" << tier << ") in " << where << "\n";
        const auto installed = lib.skills().find(name);
        if (installed == lib.skills().end()) {
            std::string why;
            for (const auto& f : lib.failures()) why += "\n  " + f;
            throw std::runtime_error("Copied " + name + " to " + where +
                                     ", but gaiacpp can't load it from there." +
                                     (why.empty() ? " Run 'gaiacpp skills list' to see why." : why) +
                                     "\nFix its SKILL.md and install again, or run 'gaiacpp skills "
                                     "remove " + name + "'.");
        }
        if (!installed->second.isInstructionOnly()) {
            std::cout << "Note: its Python tools need the Python GAIA runtime; gaiacpp uses its "
                         "instructions only.\n";
        }
        return 0;
    }
    if (sub == "remove" && argc > 3) {
        if (!gaia::SkillLibrary::removeInstalled(argv[3])) {
            std::cerr << "gaiacpp: no installed skill named " << argv[3] << " in "
                      << gaia::SkillLibrary::userRoot() << "\n";
            return 1;
        }
        std::cout << "Removed " << argv[3] << "\n";
        return 0;
    }
    usageError("usage: gaiacpp skills list | install <folder>|<name>[@version] "
               "[--allow-experimental] | remove <name>");
}

// gaiacpp models list | pull <name> [--checkpoint C --recipe R] [--yes]   (Lemonade)
int runModels(int argc, char** argv) {
    static const char* kUsage =
        "usage: gaiacpp models list | pull <name> [--checkpoint C --recipe R] [--yes] "
        "[--base-url URL] [--provider NAME] [--api-key-env VAR] [--config FILE]";
    Cli cli;
    std::string checkpoint, recipe;
    std::vector<std::string> words;
    for (int i = 2; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "-h" || a == "--help") {
            printModelsUsage();
            return 0;
        }
        std::string* target = a == "--checkpoint"    ? &checkpoint
                              : a == "--recipe"      ? &recipe
                              : a == "--base-url"    ? &cli.baseUrl
                              : a == "--provider"    ? &cli.provider
                              : a == "--api-key-env" ? &cli.apiKeyEnv
                              : a == "--config"      ? &cli.configFile
                                                     : nullptr;
        if (target) {
            if (i + 1 >= argc) usageError(a + " needs a value");
            *target = argv[++i];
        } else if (a == "--yes" || a == "-y") {
            cli.yes = true;
        } else if (!a.empty() && a[0] == '-') {
            usageError("unknown argument '" + a + "'");
        } else {
            words.push_back(a);
        }
    }
    const std::string sub = words.empty() ? "list" : words[0];
    const bool isList = sub == "list" && words.size() <= 1;
    const bool isPull = sub == "pull" && words.size() == 2;
    if (!isList && !isPull) usageError(kUsage);
    if (isList && (!checkpoint.empty() || !recipe.empty() || cli.yes)) {
        usageError("--checkpoint, --recipe and --yes go with 'models pull'");
    }

    // Same endpoint and key the agent itself would use.
    const Settings settings = buildSettings(cli);
    gaia::LemonadeClient client(gaia::LemonadeClientConfig{settings.cfg.baseUrl});
    client.setApiKey(gaia::resolveApiKey(settings.cfg), settings.cfg.apiKeyHeader);
    if (isList) {
        const gaia::json models = client.listModels();
        for (const auto& m : models.value("data", gaia::json::array())) {
            std::cout << m.value("id", "") << "\n";
        }
        return 0;
    }
    const std::string& name = words[1];
    gaia::pullModelAsked(client, name, checkpoint, recipe, cli.yes, gaia::terminalPrompt());
    std::cout << "Downloaded " << name << "\n";
    return 0;
}

int main(int argc, char** argv) {
#ifndef _WIN32
    // In every mode, a closed stdout, socket or server pipe shows up as a failed write, not a signal that kills.
    std::signal(SIGPIPE, SIG_IGN);
#endif
    try {
        startupEnv();
        if (argc > 1 && std::string(argv[1]) == "skills") return runSkills(argc, argv);
        if (argc > 1 && std::string(argv[1]) == "models") return runModels(argc, argv);
        Cli cli = parseArgs(argc, argv);
        if (cli.noFullModelServer) gaia::setFullModelServerOff(true);
        // Exactly "1", as the Python agent reads it.
        if (startupEnv()[gaia::Setting::MemoryDisabled] == "1") cli.noMemory = true;
        // Chats, memory and logs readable by this account only, older installs included.
        try {
            gaia::hardenGaiaHome();
        } catch (const std::exception& e) {
            std::cerr << "[gaia] warning: " << e.what() << "\n";
        }
        if (const std::string home = gaia::gaiaHome(); !home.empty()) gaia::WebTools::setSearchStateFile(home + "/search_wait.json");
        // Before any tool runs: a command's environment must not be able to turn it on.
        cli.preApproveTools = gaia::autoApproveToolsFromEnvironment();
        // The GAIA daemon starts its "gaia" sidecar as `<binary> --host H --port P`.
        if (cli.mode == Cli::Mode::Interactive &&
            (!startupEnv()[gaia::Setting::SidecarTokenFile].empty() || !gaia::setting(gaia::Setting::SidecarToken).empty())) {
            if (!cli.promptSize.empty()) {
                usageError("--prompt-size doesn't apply to the GAIA daemon's agent, which selects its own prompt");
            }
            if (cli.useClaude) usageError("--use-claude is not a daemon setting");
            if (cli.stats || cli.trace || cli.showPrompts || cli.maxIndexedFiles || cli.maxTotalChunks) {
                usageError("Terminal diagnostics and document capacity limits do not apply to the daemon.");
            }
            if (!cli.disallowedTools.empty()) {
                usageError("--disallowed-tools doesn't apply to the GAIA daemon's agent: set \"disallowedTools\" "
                           "in its settings file, or send disallowed_tools with each /query instead");
            }
            if (!cli.allowedTools.empty()) {
                usageError("--allowed-tools doesn't apply to the GAIA daemon's agent: set \"allowedTools\" "
                           "in its settings file, or send allowed_tools with each /query instead");
            }
            if (cli.maxTurnSeconds) {
                usageError("--max-turn-seconds doesn't apply to the GAIA daemon's agent: "
                           "send time_limit with each /query instead");
            }
            if (cli.maxTurnTokens) {
                usageError("--max-turn-tokens doesn't apply to the GAIA daemon's agent, which has no per-turn "
                           "token limit; only a time limit (time_limit on each /query) is available there");
            }
            if (!cli.provider.empty() && cli.provider != "lemonade") {
                usageError("--provider " + cli.provider + " doesn't apply to the GAIA daemon's agent, which runs "
                           "every model through Lemonade: name another server with --base-url, or run "
                           "`gaiacpp -p --provider " + cli.provider + "` for a headless run");
            }
            if (!cli.apiKeyEnv.empty() || cli.apiKeyHeader) {
                usageError(std::string(cli.apiKeyEnv.empty() ? "--api-key-header" : "--api-key-env") +
                           " doesn't apply to the GAIA daemon's agent: set GAIA_API_KEY to the key for the "
                           "server --base-url names, which is sent as 'Authorization: Bearer <key>'");
            }
            gaia::SidecarOptions so;
            if (!cli.nativeTools.empty()) {
                try {
                    so.nativeToolCalls = gaia::nativeToolCallsFromString(cli.nativeTools);
                } catch (const std::exception& e) {
                    usageError(std::string("--native-tools: ") + e.what());
                }
            }
            if (const std::string v = gaia::getEnvVar("GAIA_RESEND_REASONING"); !v.empty()) {
                if (v != "0" && v != "1") usageError("GAIA_RESEND_REASONING needs 0 or 1, got '" + v + "'");
                so.resendReasoning = v == "1";
            }
            so.host = cli.host;
            so.port = cli.port;
            so.baseUrl = cli.baseUrl;
            so.defaultModel = cli.model.empty() ? startupEnv()[gaia::Setting::ModelId] : cli.model;
            so.maxHelpers = cli.maxHelpers >= 0 ? cli.maxHelpers : maxHelpersFromEnv();
            std::string tier = cli.featureTier.empty() ? startupEnv()[gaia::Setting::FeatureTier] : cli.featureTier;
            const size_t first = tier.find_first_not_of(" \t\r\n");
            if (first == std::string::npos) {
                tier.clear();
            } else {
                tier = tier.substr(first, tier.find_last_not_of(" \t\r\n") - first + 1);
                tier = gaia::detail::lowerAscii(std::move(tier));
            }
            so.featureTier = std::move(tier);
            so.noMemory = cli.noMemory;
            so.preApproveTools = cli.preApproveTools;
            so.noWeb = cli.noWeb;
            so.noSkills = cli.noSkills;
            so.noLearnedSkills = cli.noLearnedSkills;
            so.learning = cli.learning || gaia::SkillLearner::enabledByEnvironment();
            if (const std::string idle = gaia::detail::trim(startupEnv()[gaia::Setting::LearningIdleSeconds]); !idle.empty()) {
                so.learningIdleSeconds = toPositiveInt("GAIA_LEARNING_IDLE_SECONDS", idle);
            }
            if (const std::string idle = gaia::detail::trim(startupEnv()[gaia::Setting::McpIdleSeconds]); !idle.empty()) {
                so.mcpIdleSeconds = toPositiveInt("GAIA_MCP_IDLE_SECONDS", idle);
            }
            so.mcpToolLimit = cli.mcpToolLimit;
            so.chunkSize = cli.chunkSize;
            so.chunkOverlap = cli.chunkOverlap;
            so.maxChunks = cli.maxChunks;
            so.noDocuments = cli.noDocuments;
            if (!cli.noDocuments) so.embeddingModel = cli.embeddingModel;
            so.noVision = cli.noVision;
            so.noBrowser = cli.noBrowser;
            so.webLimits = cli.webLimits;
            so.noFileTools = cli.noFileTools;
            so.noScratchpad = cli.noScratchpad;
            so.noStepList = cli.noStepList;
            so.noImageGeneration = cli.noImageGeneration;
            so.enable3dTools = cli.enable3dTools;
            so.enableImageEditing = cli.enableImageEditing;
            so.noAudioGeneration = cli.noAudioGeneration;
            so.noMedia = cli.noMedia;
            if (!cli.noMedia) {
                so.transcribeModel = cli.transcribeModel;
                so.imageModel = cli.imageModel;
            }
            so.ctxSize = cli.ctxSize > 0 ? cli.ctxSize : contextSizeFromEnv();
            applyRole(so, cli);
            if (const std::string& ms = startupEnv()[gaia::Setting::ConfirmTimeoutMs]; !ms.empty()) {
                so.confirmTimeout = std::chrono::milliseconds(toPositiveInt("GAIA_CONFIRM_TIMEOUT_MS", ms));
            }
            return gaia::runSidecar(so);
        }
        if (cli.learning) {
            usageError("--learning only works when gaiacpp runs as the GAIA daemon's sidecar, which is how the "
                       "Agent UI starts it. Set GAIA_LEARNING=1 for the daemon instead.");
        }
        if (!cli.cwd.empty()) {
            std::error_code ec;
            fs::current_path(cli.cwd, ec);
            if (ec) usageError("--cwd " + cli.cwd + ": " + ec.message());
        }
        applySettingsFileSwitches(cli);
        std::signal(SIGINT, onSignal);
        std::signal(SIGTERM, onSignal);
#ifndef _WIN32
        std::signal(SIGALRM, onStopGraceOver);
#endif
#ifdef SIGBREAK
        std::signal(SIGBREAK, onSignal);  // Ctrl+Break, and what a parent sends a console child on Windows
#endif
        switch (cli.mode) {
            case Cli::Mode::Print:
                try {
                    return runPrint(cli);
                } catch (const std::exception& e) {
                    // A JSON reader parses stdout whether or not the run got as far as an answer.
                    if (cli.outputFormat != "text") {
                        const auto* setup = dynamic_cast<const gaia::SetupError*>(&e);
                        std::string kind = setup ? setup->kind : gaia::errorKindOf(e);
                        if (kind.empty()) kind = "setup";
                        const PartialTurn& got = g_partialTurn;
                        const gaia::json out = {{"type", "result"}, {"status", "error"}, {"is_error", true},
                                                {"error_kind", kind},
                                                {"result", std::string(e.what())},
                                                {"steps", got.steps}, {"num_steps", got.steps},
                                                {"num_llm_calls", 0}, {"num_tool_calls", got.toolCalls},
                                                {"tool_errors", got.toolErrors}, {"error_count", got.toolErrors},
                                                {"llm_retries", 0}, {"rate_limited", 0}};
                        std::cout << out.dump(-1, ' ', false, gaia::json::error_handler_t::replace)
                                  << std::endl;
                    }
                    throw;
                }
            case Cli::Mode::Serve: return runServe(cli);
            case Cli::Mode::Mcp: return runMcp(cli);
            case Cli::Mode::Stdio: return runStdio(cli);
            case Cli::Mode::Acp: return runAcp(cli);
            case Cli::Mode::Interactive: return runInteractive(cli);
        }
    } catch (const std::exception& e) {
        std::cerr << "gaiacpp: " << e.what() << "\n";
        return 1;
    }
    return 1;
}
