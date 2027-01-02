// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// What a GAIA install set up for this user, read the way the Python harness
// reads it: GAIA's own model server (<GAIA_HOME>/lemonade) and the chosen chat
// model (config.json). Used when no flag or variable names them.

#pragma once

#include <filesystem>
#include <functional>
#include <iosfwd>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "gaia/lemonade_client.h"
#include "gaia/types.h"

namespace gaia {

/// The model every GAIA agent falls back to when nothing chose one.
inline constexpr const char* kGaiaFallbackModel = "Gemma-4-E4B-it-GGUF";

/// What chose the model server, for an error that says where to fix it.
enum class ServerSource {
    Flag,           // --base-url
    GaiaBaseUrlEnv, // GAIA_BASE_URL
    SettingsFile,   // gaiacpp's settings file
    Provider,       // --provider / "provider"
    LemonadeEnv,    // LEMONADE_BASE_URL the user set
    SavedExternal,  // lemonade_mode "external" in GAIA's config.json
    GaiaRunning,    // GAIA's own server, running
    GaiaStopped,    // GAIA's own server, installed but not running
    Default,        // nothing found: Lemonade's standard port
};

/// Where the person reading a remedy is, so it names something they can do there.
enum class Surface {
    Terminal,  // a shell, the REPL or the terminal UI
    App,       // the GAIA desktop app, which is open and has its own Restart
};

struct ServerOrigin {
    ServerSource source = ServerSource::Default;
    std::string label;  // e.g. "--base-url", "Settings file /x/config.json"
    std::string keyVar;  // the variable whose key requests carry, "" when none; never the key
    bool gaiaKey = false;  // requests carry GAIA's own server's key
    bool envUrlOverridden = false;  // GAIA_LEMONADE_EMBEDDED=1 set LEMONADE_BASE_URL aside
};

/// GAIA's server for this user, and the key its running instance requires.
struct GaiaServer {
    std::string baseUrl;
    ServerOrigin origin;
    std::filesystem::path lemonadeDir;  // <GAIA_HOME>/lemonade
    int runningPort = 0;                // the running instance's port, 0 when none
    std::string runningKey;             // its API key
    bool savedKeyElsewhere = false;     // external server whose key GAIA keeps in its credential store
    // LEMONADE_API_KEY isn't the user's: GAIA's own export (env.sh), or it came with a
    // LEMONADE_BASE_URL the app chose GAIA's own server over.
    bool envKeyForeign = false;
    std::filesystem::path configFile;   // GAIA's config.json
};

/// <GAIA_HOME>/lemonade, else ~/.gaia/lemonade (as GAIA's embedded server lays it out).
std::filesystem::path gaiaLemonadeDir();

/// GAIA's config.json: GAIA_CONFIG_FILE, then GAIA_CONFIG_DIR, then GAIA_HOME, then ~/.gaia.
std::filesystem::path gaiaConfigFile();

/// Per-model reply preference from config.json, or zero for automatic.
int savedReplyLimit(const std::string& modelId);

/// Only an automatic Fireworks handoff may use the original pick's key.
std::string modelSettingsKey(const std::string& model, const std::string& routedPick);
int automaticReplyLimit(const AgentConfig& cfg, bool readSaved, const std::string& routedPick);

/// Whether a long chat's older turns are summarized instead of dropped, as the Python
/// agent decides it: GAIA_HISTORY_COMPACTION (on or off) wins, else `history_compaction`
/// in GAIA's config.json, on by default. Throws on any other value, naming its source.
bool historyCompactionEnabled();

/// Machine document search model from embedding_device, defaulting to GPU.
std::string savedEmbeddingModel();

/// Values specified at launch take precedence over the current model's saved values.
struct ChatLaunch {
    json sampling = json::object();
    std::string effort;
    bool automaticThinking = false;
    // The settings key of a model launched directly on Fireworks, before routing.
    std::string routedPick;
};

/// Parse only Lemonade's allowed fields. Invalid input throws std::invalid_argument.
ChatSampling parseChatSampling(const json& sampling);

/// Reload this model's per-turn settings, including removal of a previous selection.
/// Returns whether the configuration changed.
bool applyChatChoices(AgentConfig& cfg, const ChatLaunch& launch, const std::function<bool()>& hosted,
                      bool explicitTarget = false);

/// The thinking level saved for `modelId` in GAIA's config.json (`thinking_levels`), or "".
/// Throws when the entry is not a one-word level, naming the file.
std::string savedThinkingLevel(const std::string& modelId);

/// The effort to send the hosted model `modelId` when nothing else names one: `cloud_reasoning_effort`
/// in GAIA's config.json, or "" when it is off or gateway.json's no_reasoning_models lists the model.
/// Throws std::invalid_argument on any other value, naming the accepted ones.
std::string savedCloudEffort(const std::string& modelId);

/// Sets `cfg`'s reasoning effort to the one GAIA saved for its model: the thinking level, else, when
/// `hosted()`, savedCloudEffort(). For a session with no effort of its own. Throws as those do.
void applySavedEffort(AgentConfig& cfg, const std::function<bool()>& hosted, const std::string& routedPick = {});

/// The window for the local model `modelId` when no flag, settings file or GAIA_CONTEXT_SIZE set one,
/// in the Python agent's order: GAIA_CTX_SIZE, the size chosen for it in Settings (`context_sizes`),
/// then `automatic`, which `max_context_tokens` lowers to the model's floor at most. A chosen size is
/// held to the window `client`'s catalogue says the model was trained for; a model the catalogue says
/// is hosted keeps `automatic`. Throws std::invalid_argument on a size that can't be used, saying why.
int localWindowFor(LemonadeClient& client, const std::string& modelId, int automatic);

/// GAIA's running server alone (<GAIA_HOME>/lemonade/state.json, its process
/// alive): runningPort and runningKey, or 0 and "" when none runs.
GaiaServer runningGaiaServer();

/// The server a run uses when no flag, GAIA_BASE_URL or settings file names one:
/// LEMONADE_BASE_URL (unless it is GAIA's own export), GAIA's saved external
/// server, GAIA's running server, GAIA's stopped server on its last port, then
/// Lemonade's standard port. Throws when GAIA's config.json can't be read.
GaiaServer resolveGaiaServer();

/// `s` itself unless it is GaiaStopped. Then GAIA's running daemon (found in
/// GAIA_DAEMON_HOME, else <GAIA_HOME>/host) is asked to start the server, as
/// the TUI and gaiapy ask it, and the server it started is returned
/// (GaiaRunning). With no daemon running, `s` is returned unchanged; a running
/// daemon that can't start it throws, saying why and where its log is.
/// Only for a run or a message that needs the model now: a probe never starts it.
GaiaServer startStoppedGaiaServer(GaiaServer s);

/// A running GAIA daemon couldn't start GAIA's stopped server.
struct GaiaServerStartFailed : std::runtime_error {
    GaiaServerStartFailed(const std::string& diagnostic, std::string app)
        : std::runtime_error(diagnostic), appMessage(std::move(app)) {}
    // what() carries the daemon detail and local log path for the terminal and logs.
    std::string appMessage;
};

/// True when `url` is on the user's own server: lemonade_mode "external" picks the server
/// (no LEMONADE_BASE_URL overrides it) and `url` (a bare origin gains /api/v1) has its scheme,
/// host, port and path, as
/// Python's is_users_server compares them. GAIA never reloads a model there.
/// Throws when GAIA's config.json can't be read.
bool isUsersServer(const std::string& url);

/// True when `url` is a Lemonade Server other than `running`, GAIA's own: another app may be using
/// the models loaded there, so a run of its own neither resizes them nor saves settings on it.
bool isSharedLemonade(const std::string& url, const GaiaServer& running);

/// The smallest window a run of its own accepts on a shared server before it reloads the model.
constexpr int kSmallestSharedWindow = 8192;

/// Which of config.json's two models a run starts on.
enum class ModelOrder {
    LastPickFirst,      // a run of its own (-p, the REPL, serve): last_model, as gaia -p reopens on it
    SavedDefaultFirst,  // a child an app starts (--stdio, the daemon's sidecar): default_model
};

/// True when `modelId` selects the hybrid model ("hybrid", ignoring case and outer whitespace).
bool isHybridModel(const std::string& modelId);

/// Resolves "hybrid" to GAIA's configured `hybrid_cheap_model` (or its default when unset);
/// returns any other model id unchanged. Throws if config.json is unreadable or sets
/// `hybrid_cheap_model` to "hybrid".
std::string resolveHybridModel(const std::string& modelId);

/// The chat model a run uses when nothing chose one: config.json's last_model
/// (the model last picked in the TUI or Agent UI) and default_model, in `order`,
/// then kGaiaFallbackModel. "hybrid" runs on hybrid_cheap_model; a Claude id is
/// skipped, as gaiacpp has no Claude provider.
std::string resolveGaiaModel(ModelOrder order = ModelOrder::LastPickFirst);

/// Fireworks' model when --provider fireworks names none: the first of GAIA's
/// recommended cloud models (gaia.llm.recommended_models, tui/internal/lemonade/cloud.go).
inline constexpr const char* kFireworksDefaultModel = "accounts/fireworks/models/hy4-flash";

/// Fireworks' own id for a model GAIA names through Lemonade ("fireworks.x" or
/// "fireworks.accounts/fireworks/models/x"); an "accounts/fireworks/..." id as
/// is; "" for any other model.
std::string fireworksModelId(const std::string& model);

/// The model a Fireworks run uses when nothing named one: GAIA's chosen model
/// (resolveGaiaModel) when it is a Fireworks one, else kFireworksDefaultModel.
/// A matching pick keeps its original key for settings, even when the wire ID changes.
std::string resolveFireworksModel(ModelOrder order = ModelOrder::LastPickFirst,
                                  std::string* routedPick = nullptr);

/// The Fireworks key saved in GAIA's TUI or Agent UI, or "" when none is
/// saved. Throws, naming FIREWORKS_API_KEY as the way around it, when GAIA's
/// credential store can't be read.
std::string savedFireworksKey();

/// GAIA's running server's key when `url` is that server (http, loopback, its
/// port), else "". The key never goes anywhere else.
std::string embeddedKeyFor(const GaiaServer& server, const std::string& url);

/// Unset LEMONADE_API_KEY when it isn't the user's (envKeyForeign), so no
/// request, and no command a tool runs, carries it to a server it wasn't for.
void dropForeignLemonadeKey(const GaiaServer& server);

/// The key a request to `url` carries when no flag or settings file names one,
/// in resolveApiKey's order: GAIA_API_KEY; else `lemonadeKey` (the user's
/// LEMONADE_API_KEY) to a loopback address or the server LEMONADE_BASE_URL
/// names, never another host (lemonadeKeyGoesTo); else, when the user set
/// neither, GAIA's own key to GAIA's own server. Notes the source in `origin`.
std::string keyForNamedServer(const GaiaServer& own, const std::string& url, const std::string& lemonadeKey,
                              ServerOrigin& origin);

/// How serverDownReason() opens in the app; the remedy follows. A reply that was
/// partly written keeps the remedy and drops this.
constexpr const char* kServerStoppedUnanswered = "GAIA's model server stopped, so this message wasn't answered. ";

/// "" when the model server answers its health check. Else why not, by what
/// chose it: how to start it when nothing answers, or the key or address to
/// fix when something answers with an error. Endpoints that are not Lemonade
/// are not asked.
std::string serverDownReason(LemonadeClient& client, const ServerOrigin& origin,
                             Surface surface = Surface::Terminal, bool* nothingAnswered = nullptr);

/// Which key `cfg` sends, recorded in `origin` for an error that has to name it.
void noteKeySource(ServerOrigin& origin, const AgentConfig& cfg, bool gaiaKey);

/// The terminal a download question is asked at, and its progress drawn on.
struct DownloadPrompt {
    bool interactive = false;  // stdin and stderr are both a terminal: a redrawn bar, else a line per 10%
    std::istream* in = nullptr;
    std::ostream* err = nullptr;
};

/// The process's own terminal.
DownloadPrompt terminalPrompt();

/// A check before the run failed; `kind` is the `-p` record's `error_kind` for it.
struct SetupError : std::runtime_error {
    SetupError(std::string kind, const std::string& what) : std::runtime_error(what), kind(std::move(kind)) {}
    std::string kind;
};

/// Before a run: the server answers as Lemonade does, and `model` is on disk.
/// A server that replies with an error or something else is reported as that
/// (its status, the key or address to fix), never as a server that is down. A
/// model that is not downloaded is downloaded only after a yes (`yes`, or the
/// question answered y); otherwise this throws and nothing is downloaded.
/// Endpoints that are not Lemonade, and cloud models, are left to the server.
/// Throws SetupError: "model_unreachable", "auth", "limit" (HTTP 429) or "model_missing".
void checkServerAndModel(LemonadeClient& client, const std::string& model, const ServerOrigin& origin,
                         bool yes, const DownloadPrompt& prompt);

/// `gaiacpp models pull`: the same question a run asks, with the size the catalog
/// gives, then the download with its progress. A model already on disk is not asked
/// about. Throws when nobody agreed, and nothing is downloaded.
void pullModelAsked(LemonadeClient& client, const std::string& model, const std::string& checkpoint,
                    const std::string& recipe, bool yes, const DownloadPrompt& prompt);

/// Minimum Lemonade Server version required by GAIA (pinned from src/gaia/version.py).
const char* minLemonadeVersion();

/// Parse a dotted release or CalVer string (e.g. "2026.50.3", "2026.44.1~12.abc",
/// "v11.9.0") into up to 3 integer components, matching gaia.version.parse_version().
std::optional<std::vector<int>> parseLemonadeVersion(const std::string& version);

/// True when `found` >= `minimum`, false when older, std::nullopt when either
/// version is missing or unparseable (indeterminate, never a fake pass).
std::optional<bool> lemonadeVersionMeetsMin(const std::string& found, const std::string& minimum);

/// Read-only readiness probe result backing GET /v1/gaia/init.
struct InitProbeResult {
    bool ready = false;
    bool reachable = false;
    std::string baseUrl;
    std::optional<std::string> version;
    std::string minVersion;
    std::optional<bool> compatible;
    std::string modelId;
    bool modelPresent = false;
    std::optional<bool> modelLoadable;
    std::optional<int> ctxSize;
    std::optional<std::string> hint;
};

/// Read-only readiness check: verifies the server answers, its Lemonade version
/// clears `minVersion`, and `modelId` is present in its /models catalog.
InitProbeResult probeInitReadiness(LemonadeClient& client, const ServerOrigin& origin,
                                   const std::string& modelId,
                                   const std::string& minVersion = minLemonadeVersion());

}  // namespace gaia
