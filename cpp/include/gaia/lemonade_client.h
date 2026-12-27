// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// HTTP client for the Lemonade inference server.
// Mirrors Python: src/gaia/llm/lemonade_client.py
//
// Key responsibility: context size is set at MODEL LOAD TIME via POST /load,
// not per-request. This class handles load, health check, and chat completions.

#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"
#include "gaia/http_client.h"
#include "gaia/types.h"

namespace gaia {

using json = nlohmann::json;

// ---- Constants (mirrors Python LemonadeClient defaults) ----

inline constexpr const char* LEMONADE_DEFAULT_URL        = "http://localhost:13305/api/v1";
inline constexpr int         LEMONADE_REQUEST_TIMEOUT    = 900;   // 15 min  (matches Python)
inline constexpr int         LEMONADE_MODEL_LOAD_TIMEOUT = 12000; // ~200 min (matches Python)
inline constexpr size_t      LEMONADE_MAX_REPLY_BYTES    = 64u << 20; // one chat reply, as received
inline constexpr const char* LEMONADE_CHAT_LLAMACPP_ARGS =
    "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
    "--ctx-checkpoints 16 --no-warmup --cache-type-k q8_0 --cache-type-v q8_0";
inline constexpr const char* LEMONADE_COMPACT_LLAMACPP_ARGS =
    "--parallel 2 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
    "--ctx-checkpoints 2 "
    "-ub 256 -b 256 -fa on -ctk q8_0 -ctv q8_0";
inline constexpr const char* LEMONADE_GPU_TOKEN_EMBD_ARGS =
    "--override-tensor token_embd=Vulkan0";

/// Load chat models on the compact model server for the rest of the
/// process, whatever the GAIA config says. gaiacpp --no-full-model-server does so.
GAIA_API void setFullModelServerOff(bool off);

// ---- Config ----

/// Configuration for LemonadeClient.
/// Empty strings trigger environment variable lookup, then fall back to defaults.
struct GAIA_API LemonadeClientConfig {
    std::string baseUrl;       // empty → env LEMONADE_BASE_URL → LEMONADE_DEFAULT_URL
    std::string model;         // empty → env LEMONADE_MODEL → ""
    int         contextSize = 0; // 0 → server default
    bool        debug = false;
};

// ---- Health status ----

/// Parsed result from GET /health.
struct GAIA_API LemonadeHealth {
    bool running = false;
    std::string modelId;   // currently loaded model (empty if none)
    int contextSize = 0;   // active n_ctx (0 if unknown)
    json raw;              // full health response JSON
    std::string error;     // why the server could not be reached (empty when it answered)
    int errorStatus = 0;   // HTTP status of an error reply; 0 when nothing answered
    std::string errorBody; // that reply's body
};

/// How many requests a loaded model serves at once.
struct GAIA_API ModelCapacity {
    int slots = 0;        // llama.cpp slots; 0 when the server did not say
    int contextSize = 0;  // the window the model was loaded with; 0 when not reported
    bool sharedWindow = false;  // --kv-unified: every slot draws on the one window
    std::string recipe;   // "llamacpp", "flm", "cloud"; empty when not reported
    std::string unknown;  // why slots is 0 (empty when it is known)
    bool slotsStated = false;  // its launch flags name the count
};

// ---- Composite status ----

/// The server's status, read from /health.
/// Mirrors Python LemonadeStatus dataclass.
struct GAIA_API LemonadeStatus {
    bool running = false;
    std::string url;
    int contextSize = 0;
    /// The models in memory: /health's all_models_loaded entries, each with its
    /// model_name (else its checkpoint) repeated as "id". Downloaded models are listModels().
    std::vector<json> loadedModels;
    std::string error;  // why the server could not be reached (empty when it answered)
};

// ---- Model download ----

/// One `progress` event of a streamed POST /pull. Lemonade counts bytes per file.
struct GAIA_API PullProgress {
    std::string file;
    int fileIndex = 0;               // 1-based
    int totalFiles = 0;
    uint64_t bytesDownloaded = 0;    // of this file
    uint64_t bytesTotal = 0;         // of this file; 0 until the server knows
    uint64_t totalDownloadSize = 0;  // of the whole model when the server says, else 0
};

using PullProgressCallback = std::function<void(const PullProgress&)>;

// ---- Client ----

/// The window a loaded /health entry runs at, or 0 when it reports none:
/// recipe_options.ctx_size, or for a recipe whose bundle fixes the window
/// (Loom) the entry's max_context_window. Mirrors Python entry_ctx_size.
GAIA_API int loadedContextSize(const json& entry);

/// The window a hosted model gets when its catalogue entry lists none. Mirrors Python CLOUD_DEFAULT_CTX.
inline constexpr int kHostedDefaultWindow = 131072;

/// The window one /models catalogue entry is shown with, or 0 when it lists none: a cloud
/// entry's max_context_window (its context_length is the window Lemonade last "loaded" it
/// at), else its context_length. Only a positive whole number counts. Mirrors Python
/// catalog_context_window.
GAIA_API int catalogContextWindow(const json& entry);

/// The user's max_context_tokens from GAIA's config.json, or 0 when windows are not capped.
/// @throws std::runtime_error when it is neither 0 nor a whole number from 8,192 to 16,777,216
GAIA_API int savedContextCap();

/// A hosted model's window from what its catalogue lists (`listed`, 0 = none, then
/// kHostedDefaultWindow), limited to `cap` when above 0.
GAIA_API int hostedWindowFor(int listed, int cap);

/// True when two Lemonade model ids name the same model: case, surrounding
/// spaces and a leading "user." are ignored, and an empty id matches nothing.
/// Mirrors Python _model_ids_match.
GAIA_API bool modelIdsMatch(const std::string& a, const std::string& b);

/// A streamed reply began more tool calls than maxToolCallsPerReply() allows, so the rest of
/// it was not read. Nothing from it may run: the calls past the limit are cut off part-way.
struct GAIA_API ToolCallFlood : std::runtime_error {
    ToolCallFlood(const std::string& what, size_t limit) : std::runtime_error(what), limit(limit) {}
    size_t limit;  // the cap that was passed
};

/// A chat or side request timed out waiting for room in a shared window. It was never sent.
class GAIA_API WindowBusy : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

namespace detail {
class WindowShare;
}

/// HTTP client for the Lemonade inference server.
///
/// Mirrors the subset of Python LemonadeClient used by the C++ Agent:
///   - isServerRunning()        → quick reachability check
///   - ready()                  → server running with status "ok"
///   - healthCheck()            → full status including loaded model + ctx size
///   - getStatus()              → health plus the models in memory
///   - listModels()             → GET /models
///   - getModelDetails()        → GET /models/{id}
///   - unloadModel()            → POST /unload
///   - checkModelLoaded()       → whether /health lists the model as in memory
///   - getSystemInfo()          → GET /system-info
///   - getHardwareInfo()        → /system-info, or the hardware it reported last
///   - loadModel()              → POST /load {"model_name":…, "ctx_size":…}
///   - ensureModelLoaded()      → load only when necessary
///   - chatCompletions()        → POST /chat/completions, returns raw response body
///   - validateContextSize()    → compare token count against server ctx window
class GAIA_API LemonadeClient {
public:
    /// Config-based constructor (preferred).
    /// Resolves env vars and normalizes URL automatically.
    explicit LemonadeClient(const LemonadeClientConfig& config = {});

    /// Legacy constructor for backward compatibility.
    /// Delegates to the config-based constructor.
    ///
    /// @param baseUrl  Server root, e.g. "http://localhost:13305"
    /// @param debug    Emit extra diagnostics to stderr when true
    LemonadeClient(const std::string& baseUrl, bool debug = false);

    // Non-copyable (owns an HttpClient; keeps consistency with Agent)
    LemonadeClient(const LemonadeClient&) = delete;
    LemonadeClient& operator=(const LemonadeClient&) = delete;

    // Movable
    LemonadeClient(LemonadeClient&&) = default;
    LemonadeClient& operator=(LemonadeClient&&) = default;

    // ---- Server status ----

    /// Return true if the server responds to GET /health.
    bool isServerRunning();

    /// Return true if the server is running and health status is "ok".
    /// Mirrors Python ready().
    bool ready();

    /// Fetch full health status (model id, context size, …).
    LemonadeHealth healthCheck();

    /// Whether the server answers and which models it holds in memory, from /health.
    /// Never throws: a server that cannot be reached is `running == false`, with
    /// `error` saying why.
    /// Mirrors Python get_status().
    LemonadeStatus getStatus();

    /// The slot count modelId was loaded with: `--parallel` in Lemonade's /health, or
    /// `total_slots` in /props on a bare llama.cpp server. Mirrors Python slot_count().
    ModelCapacity modelCapacity(const std::string& modelId);

    /// Slots requests are pinned to, as Python's CONVERSATION_SLOT and SIDE_SLOT.
    static constexpr int kConversationSlot = 0;
    static constexpr int kSideSlot = 1;

    /// The llama.cpp slot a chat's turns are pinned to (`id_slot`), so title, memory and summary
    /// calls on kSideSlot never overwrite its prompt cache: kConversationSlot for a llama.cpp model
    /// Lemonade loaded with more than one slot, else -1 (send none). A reload can add slots.
    int conversationSlot(const std::string& modelId);

    /// kSideSlot when modelId's turns are pinned and /health says it is loaded with more than one
    /// slot right now, else -1 (send none). Read on every call, as Python does: a reload can drop
    /// to one slot, and llama.cpp holds a request pinned to a missing slot indefinitely.
    int sideSlot(const std::string& modelId);

    /// True when modelId's engine reuses a chat only as an exact continuation of what it last read and
    /// wrote, reasoning included (Loom), so a reply sent back without its reasoning is read from scratch.
    bool needsExactHistory(const std::string& modelId);

    /// True when modelId runs on llama.cpp with a single slot, so any other request between two of
    /// the chat's messages makes the next one read the whole chat again.
    bool hasOneSlot(const std::string& modelId);

    /// GET /props beside /v1 on a bare llama.cpp server. Null for a Lemonade URL, which has no /props.
    /// @throws HttpError or json::parse_error when the server cannot answer.
    json serverProps();

    /// The `--parallel N` / `-np N` value in a llama.cpp argument list; 0 when absent.
    static int slotsInFlags(const std::vector<std::string>& flags);

    // ---- Model management ----

    /// List the models on the server: the downloaded ones, in memory or not.
    /// @param showAll  Also include the catalog models that are not downloaded
    /// Mirrors Python list_models().
    json listModels(bool showAll = false);

    /// Get details for a specific model by ID (GET /models/{id}).
    json getModelDetails(const std::string& modelId);

    /// Unload a specific model (when modelName is non-empty) or all loaded models.
    /// When ignoreIfNotLoaded is true and modelName is set, a 404 "not loaded"
    /// response is treated as a no-op. Clears stored model_ when it was unloaded.
    /// Mirrors Python unload_model().
    void unloadModel(const std::string& modelName = "", bool ignoreIfNotLoaded = false);

    /// True when /health lists the model as in memory, not merely downloaded. Names
    /// are compared without case and without a leading "user.".
    /// @throws HttpError when the server cannot be reached or answers with an error,
    ///         std::runtime_error when its answer is not a JSON object.
    /// Mirrors Python check_model_loaded().
    bool checkModelLoaded(const std::string& modelId);

    /// Get system hardware information.
    /// @param verbose  Include detailed hardware info
    /// Mirrors Python get_system_info().
    json getSystemInfo(bool verbose = false);

    /// This PC's devices, memory and default llama.cpp backend, within seconds.
    /// Like getSystemInfo(), but when Lemonade does not answer (it can take a
    /// minute with no internet) this returns the hardware it last reported, kept
    /// while the PC's memory and GPUs are unchanged. Use it for anything a chat
    /// waits on; use getSystemInfo() for install, disk or cloud state.
    /// @param firstWaitSec  Caps the wait when nothing was reported before.
    /// @throws HttpError as getSystemInfo() does, except for a server that took the
    ///         request and has not answered; then, with nothing kept, std::runtime_error.
    /// Mirrors Python get_hardware_info().
    json getHardwareInfo(std::optional<double> firstWaitSec = std::nullopt);

    /// Download a model with a streamed POST /pull, calling `onProgress` for each
    /// progress event. A built-in model is pulled by name alone; `checkpoint` /
    /// `recipe` register a new one and are only valid for a `user.` model
    /// (Lemonade rejects them for built-ins). Returns the `complete` event's data.
    /// Ending the stream (the abort check, or the process exiting) cancels the pull.
    /// @param timeoutSec  Max seconds to wait for the next byte of the stream.
    /// @throws std::invalid_argument on that misuse; HttpError on a server refusal;
    ///         std::runtime_error on an `error` event, a stream that ends without
    ///         `complete`, or a stop through the abort check.
    json pullModel(const std::string& modelName, const std::string& checkpoint = "",
                   const std::string& recipe = "", const PullProgressCallback& onProgress = {},
                   int timeoutSec = 3600);

    /// Embed `inputs` with `model` via POST /embeddings (OpenAI shape), in
    /// batches. One vector per input, in order. Throws on any failure or a
    /// response that doesn't hold exactly one vector per input.
    std::vector<std::vector<float>> embeddings(const std::string& model,
                                               const std::vector<std::string>& inputs,
                                               size_t batchSize = 32);

    /// Load (or reload) a model on the server.
    ///
    /// Mirrors Python LemonadeClient.load_model():
    ///   POST /load {"model_name": modelName, "ctx_size": ctxSize}
    ///
    /// Stores modelName in model_ on success.
    ///
    /// @param modelName  Lemonade model identifier
    /// @param ctxSize    Context window tokens (0 → server default)
    /// @param timeoutSec Maximum seconds to wait for the server to finish loading
    /// @return           Raw JSON response body
    /// @throws std::runtime_error on HTTP or parse error
    json loadModel(const std::string& modelName, int ctxSize = 0,
                   int timeoutSec = LEMONADE_MODEL_LOAD_TIMEOUT);

    /// Load model only when not already loaded with the requested context size.
    ///
    /// Mirrors Python Agent._ensure_model_loaded():
    ///   1. healthCheck()
    ///   2. If modelId is loaded AND (ctxSize == 0 OR its window is at least ctxSize
    ///      OR the server is the user's own) → skip
    ///   3. Otherwise call loadModel()
    ///
    /// When called with no args, falls back to stored model_ / contextSize_.
    ///
    /// @param modelName  Override model (empty → use stored model_)
    /// @param ctxSize    Override ctx (-1 → use stored contextSize_; 0 → server default)
    /// @throws std::runtime_error if load fails
    void ensureModelLoaded(const std::string& modelName = "", int ctxSize = -1);

    /// Keep the model's running window. If absent, load it at its last working size without saving options.
    void keepModelWindow(const std::string& modelName, int lastWorkingSize);

    /// Whether ensureModelLoaded() would reload a local model loaded at `loadedCtx` to serve `ctxSize`.
    bool wouldReload(int loadedCtx, int ctxSize) const;

    /// Validate that the server context window is large enough for the given token count.
    /// Returns {true, ""} on success or when server is unreachable (non-blocking).
    /// Mirrors Python validate_context_size().
    std::pair<bool, std::string> validateContextSize(int tokens);

    // ---- Inference ----

    /// POST /chat/completions and return the raw response body string.
    /// @param requestBody  OpenAI-compatible request JSON
    /// @param timeoutSec   Max seconds for the whole reply to arrive, and to wait for any
    ///                     one read (default: LEMONADE_REQUEST_TIMEOUT). A reply still
    ///                     arriving after that is given up on.
    /// @throws std::runtime_error on HTTP or connection error, or a reply over maxReplyBytes()
    /// @throws CloudDisabledError while Local only is on and the model may run in the cloud
    std::string chatCompletions(const json& requestBody,
                                int timeoutSec = LEMONADE_REQUEST_TIMEOUT);

    /// POST /chat/completions with "stream": true and invoke onToken for each
    /// delta token as it arrives. Returns the raw HTTP response bytes for
    /// fallback non-streaming parsing (e.g. when the server ignores "stream").
    ///
    /// @param requestBody  OpenAI-compatible request JSON (stream field added automatically)
    /// @param onToken      Callback invoked for each content token
    /// @param timeoutSec   Max seconds to wait for new output: the first piece, and each
    ///                     one after it (default: LEMONADE_REQUEST_TIMEOUT). Output is
    ///                     answer or reasoning text, a piece of a tool call, or token
    ///                     counts; keep-alive lines and empty events are not. A reply
    ///                     that keeps producing runs as long as it needs.
    /// @throws std::runtime_error on HTTP or connection error, a reply that stops
    ///         producing, one that ends with neither a finish_reason nor [DONE],
    ///         or one over maxReplyBytes()
    std::string chatCompletionsStreaming(const json& requestBody,
                                         StreamCallback onToken,
                                         int timeoutSec = LEMONADE_REQUEST_TIMEOUT);

    /// Same as above, additionally reporting native ``tool_calls`` reassembled
    /// from the stream. A tool-calling model answers with tool_calls deltas and
    /// no content tokens at all, so callers that support native tool calling
    /// must use this overload or they will see an apparently empty stream.
    /// @param outToolCalls  Filled with the accumulated calls (cleared first);
    ///                      empty when the model replied with prose only.
    /// @param silenceSec    Max seconds in which no byte at all arrives, keep-alives
    ///                      included (0: timeoutSec). For a hosted model, which has no
    ///                      long local prompt read to wait out.
    std::string chatCompletionsStreaming(const json& requestBody,
                                         StreamCallback onToken,
                                         std::vector<ToolCall>& outToolCalls,
                                         int timeoutSec = LEMONADE_REQUEST_TIMEOUT,
                                         int silenceSec = 0);

    // ---- Configuration ----

    const std::string& baseUrl() const { return baseUrl_; }
    /// baseUrl() without its `user:password@` part, for anything shown or logged.
    std::string displayUrl() const { return redactUrlCredentials(baseUrl_); }
    /// Normalize and store the URL (preserves /v1 or /api/v1, otherwise appends /api/v1).
    void setBaseUrl(const std::string& url);

    const std::string& model() const { return model_; }
    void setModel(const std::string& m) { model_ = m; }

    int contextSize() const { return contextSize_; }
    /// modelId's recipe as the server last reported it ("flm", "llamacpp"), or "" if not yet seen.
    std::string recipeOf(const std::string& modelId) const;
    void setContextSize(int ctx) { contextSize_ = ctx; }

    /// Bounds how long ensureModelLoaded() waits for /health to confirm an
    /// unloaded model disappeared before reloading it at a larger ctx_size.
    void setUnloadSettleTimeoutMs(int timeoutMs, int pollIntervalMs = 50) {
        if (timeoutMs > 0) unloadSettleTimeoutMs_ = timeoutMs;
        if (pollIntervalMs > 0) unloadSettlePollMs_ = pollIntervalMs;
    }
    /// The server is the user's own (GAIA's saved `external` choice): a model loaded there
    /// keeps the window its owner gave it and is never reloaded, unless that window is known and
    /// below `reloadBelow`.
    bool usersServer() const { return usersServer_; }
    void setUsersServer(bool users, int reloadBelow = 0) {
        usersServer_ = users;
        reloadBelowWindow_ = reloadBelow;
    }

    bool debug() const { return debug_; }
    void setDebug(bool d) { debug_ = d; http_.setDebug(d); }

    /// Sends `Authorization: Bearer <key>` on every request, or `<header>: <key>`
    /// when @p header names one; an empty key removes it.
    void setApiKey(const std::string& key, const std::string& header = "");
    bool hasApiKey() const { return hasApiKey_; }

    /// Called with each piece of reasoning a streamed reply carries; empty stops that.
    void setReasoningCallback(StreamCallback cb) { reasoningCallback_ = std::move(cb); }

    /// Called as a streamed reply grows a tool call, with the call written so far; empty stops that.
    void setToolCallCallback(std::function<void(const ToolCall&)> cb) { toolCallCallback_ = std::move(cb); }

    /// Largest chat reply kept, in bytes as received (default LEMONADE_MAX_REPLY_BYTES).
    /// A larger reply is an error, streamed or not.
    /// @throws std::invalid_argument for 0
    void setMaxReplyBytes(size_t bytes) {
        if (bytes == 0) throw std::invalid_argument("LemonadeClient::setMaxReplyBytes: the limit must be > 0 bytes");
        maxReplyBytes_ = bytes;
    }
    size_t maxReplyBytes() const { return maxReplyBytes_; }

    /// Most tool calls one streamed reply may begin; 0 (the default) means no cap. A reply that
    /// starts one more is cut off at once and chatCompletionsStreaming throws ToolCallFlood,
    /// instead of reading a looping model to its token limit.
    void setMaxToolCallsPerReply(size_t calls) { maxToolCalls_ = calls; }
    size_t maxToolCallsPerReply() const { return maxToolCalls_; }

    /// Polled on every streamed chunk; returning true ends the stream early.
    void setAbortCheck(std::function<bool()> check) {
        abortCheck_ = check;
        http_.setCancelCheck(std::move(check));  // also ends a load, or the wait for a first token
    }

private:
    enum class WindowPolicy { Configured, Temporary };
    void ensureWithPolicy(const std::string& modelName, int ctxSize, WindowPolicy policy);
    json loadWithPolicy(const std::string& modelName, int ctxSize, int timeoutSec, WindowPolicy policy);

    /// Throws CloudDisabledError when Local only is on and the chat could reach a cloud model.
    void refuseCloudUnderLocalOnly(const json& requestBody);

    /// Normalize URL: strip trailing slashes, preserve /v1 or /api/v1, append /api/v1 otherwise.
    static std::string normalizeUrl(const std::string& url);

    /// GET request; returns response body or throws HttpError.
    std::string httpGet(const std::string& path, int timeoutSec = 10);

    /// POST request; returns response body or throws HttpError.
    std::string httpPost(const std::string& path, const std::string& body,
                         int timeoutSec = 30);

    /// Streaming POST request. Calls receiver for each response body chunk;
    /// receiver returning false ends the stream normally (i.e. SseParser got
    /// [DONE]) rather than raising.
    /// @throws HttpError on connection error or non-2xx status
    void httpPostStreaming(const std::string& path, const std::string& body,
                           std::function<bool(const char*, size_t)> receiver,
                           int timeoutSec);

    /// Current slot settings for a model on Lemonade. Do not probe other servers.
    ModelCapacity slotCapacity(const std::string& modelId, int timeoutSec = 10);
    ModelCapacity readModelCapacity(const std::string& modelId, int timeoutSec);

    /// This request's place in a window the model's slots share: null when they share none.
    /// Every completion goes through it, so a side request never makes a chat outgrow the window.
    /// @throws WindowBusy on timeoutSec, or the shorter side request limit
    std::unique_ptr<detail::WindowShare> shareWindow(json& body, int timeoutSec);
    /// Remember what the server counted for a chat's prompt, so its next one is sized by what was added.
    void notePromptTokens(const json& body, long long promptTokens);

    /// Poll /health until modelName is no longer listed in all_models_loaded.
    void waitUntilModelUnloaded(const std::string& modelName);

    std::string baseUrl_;
    std::string model_;
    int contextSize_ = 0;
    bool usersServer_ = false;
    int reloadBelowWindow_ = 0;
    std::string loadedRecipe_;
    std::string recipeModel_;
    std::string exactHistoryModel_;  // the model needsExactHistory() has an answer for
    bool exactHistory_ = false;
    std::string countedModel_;     // the model that counted countedPrompt_, a chat's last prompt,
    std::string countedPrompt_;    // as countedTokens_ tokens
    long long countedTokens_ = 0;
    int unloadSettleTimeoutMs_ = 120000;
    int unloadSettlePollMs_ = 200;
    bool debug_ = false;
    bool hasApiKey_ = false;
    std::string apiKeyHeaderName_;  // the header setApiKey last set, removed on the next call
    std::string apiKeyHeaderValue_;
    bool urlSignIn_ = true;
    size_t maxReplyBytes_ = LEMONADE_MAX_REPLY_BYTES;
    size_t maxToolCalls_ = 0;
    std::function<bool()> abortCheck_;
    StreamCallback reasoningCallback_;
    std::function<void(const ToolCall&)> toolCallCallback_;
    HttpClient http_;
};

/// modelId's entry in `client`'s catalogue: GET /models/{id}, else the whole catalogue. A json
/// null when the server answered without one, nullopt when neither request was answered.
/// With client.debug(), each failed request is printed to stderr after `logTag`.
GAIA_API std::optional<json> catalogEntry(LemonadeClient& client, const std::string& modelId,
                                          const std::string& logTag = "[Lemonade]");

/// The window modelId gets when a hosted provider serves it and nobody chose one:
/// hostedWindowFor(its catalogue window, savedContextCap()). Asks the server on every call;
/// Agent::hostedContextWindow asks once per model.
GAIA_API int hostedContextWindow(LemonadeClient& client, const std::string& modelId);

} // namespace gaia
