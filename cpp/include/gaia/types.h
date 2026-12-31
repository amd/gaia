// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Common types for the GAIA C++ agent framework.
// Ported from Python: src/gaia/agents/base/agent.py, tools.py

#pragma once

#include <algorithm>
#include <limits>
#include <cstdint>
#include <cstdlib>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <variant>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

using json = nlohmann::json;

// ---- VLM / Image Content Support ----
//
// Mirrors OpenAI's vision chat completion schema:
//   {"type":"text","text":"..."}
//   {"type":"image_url","image_url":{"url":"data:<mime>;base64,<b64>"}}

/// Maximum image size accepted by Image::fromFile (default 20 MiB).
/// Override by defining GAIA_MAX_IMAGE_BYTES at compile time.
#ifndef GAIA_MAX_IMAGE_BYTES
#define GAIA_MAX_IMAGE_BYTES (20u * 1024u * 1024u)
#endif

/// Detect image MIME type from magic bytes.
/// Supported formats: PNG, JPEG, GIF (87a/89a), WebP (RIFF+WEBP at offset 8), BMP.
/// Returns "image/png" for null pointers or buffers shorter than 12 bytes
/// (safe fallback against OOB access on header stubs — AC-15e).
/// Returns "" (empty string) for full-sized (>= 12 byte) buffers with
/// unrecognized magic. Callers must handle empty by throwing or requiring
/// the caller to supply an explicit mimeType.
GAIA_API std::string detectImageMimeType(const std::uint8_t* data, std::size_t size);

/// Why a FastFlowLM (NPU) model can't be sent an image of this MIME type, or "".
/// FastFlowLM 1.0.15 takes PNG, JPEG and WebP only.
GAIA_API std::string npuImageRefusal(const std::string& modelId, const std::string& mimeType);

/// A single piece of message content — either text or a base64 data-URI image.
struct ContentPart {
    enum class Kind { TEXT, IMAGE_URL };

    Kind kind = Kind::TEXT;
    std::string text;        // populated when kind == TEXT
    std::string imageUrl;    // populated when kind == IMAGE_URL ("data:...;base64,...")

    GAIA_API json toJson() const;

    GAIA_API static ContentPart makeText(std::string t);
    GAIA_API static ContentPart makeImageUrl(std::string url);
};

/// Image bytes plus a MIME type, carrying everything needed to compose a
/// vision content part. Store is the raw bytes (not base64) — base64 encoding
/// happens lazily in toContentPart().
class Image {
public:
    /// Construct from raw image bytes. MIME type is auto-detected from magic
    /// bytes unless explicitly provided.
    /// Throws std::invalid_argument if bytes are empty, or if an explicit
    /// MIME type is outside the whitelist (image/{png,jpeg,gif,webp,bmp}).
    GAIA_API static Image fromBytes(std::vector<std::uint8_t> bytes,
                                    const std::string& mimeType = "");

    /// Load an image from a regular file on disk.
    /// Throws std::runtime_error if the path can't be opened.
    /// Throws std::invalid_argument for: non-regular files (directory/symlink/
    /// FIFO/device), zero-byte files, or files exceeding GAIA_MAX_IMAGE_BYTES.
    GAIA_API static Image fromFile(const std::string& path);

    const std::vector<std::uint8_t>& bytes() const { return bytes_; }
    const std::string& mimeType() const { return mimeType_; }
    std::size_t size() const { return bytes_.size(); }

    /// Produce a ContentPart{IMAGE_URL} with a data:<mime>;base64,<...> URI.
    GAIA_API ContentPart toContentPart() const;

    /// Produce the raw data URI string (same value as toContentPart().imageUrl).
    GAIA_API std::string toDataUri() const;

    /// The most pixels a picture is sent to a model with. A 1400x900 screenshot
    /// crashes Qwen4 on Loom, and past this size every model only gets slower.
    static constexpr std::size_t kMaxModelPixels = 1000000;

    /// This image with at most maxPixels pixels, proportions kept, re-encoded
    /// as PNG (transparency flattened onto white). An image already within the
    /// limit, or a WebP (not decodable here), comes back unchanged.
    /// Throws std::invalid_argument when the bytes don't decode as an image.
    GAIA_API Image fitWithin(std::size_t maxPixels = kMaxModelPixels) const;

private:
    Image() = default;
    std::vector<std::uint8_t> bytes_;
    std::string mimeType_;
};

/// RFC 4648 standard-alphabet base64 encoder (with '=' padding).
GAIA_API std::string base64Encode(const std::uint8_t* data, std::size_t size);
inline std::string base64Encode(const std::vector<std::uint8_t>& v) {
    return base64Encode(v.data(), v.size());
}

// ---- Agent States ----
// Mirrors Python Agent.STATE_* constants

enum class AgentState {
    PLANNING,
    EXECUTING_PLAN,
    DIRECT_EXECUTION,
    ERROR_RECOVERY,
    COMPLETION
};

inline std::string agentStateToString(AgentState s) {
    switch (s) {
        case AgentState::PLANNING:         return "PLANNING";
        case AgentState::EXECUTING_PLAN:   return "EXECUTING_PLAN";
        case AgentState::DIRECT_EXECUTION: return "DIRECT_EXECUTION";
        case AgentState::ERROR_RECOVERY:   return "ERROR_RECOVERY";
        case AgentState::COMPLETION:       return "COMPLETION";
    }
    return "UNKNOWN";
}

// ---- Message Types ----

enum class MessageRole {
    SYSTEM,
    USER,
    ASSISTANT,
    TOOL
};

inline std::string roleToString(MessageRole r) {
    switch (r) {
        case MessageRole::SYSTEM:    return "system";
        case MessageRole::USER:      return "user";
        case MessageRole::ASSISTANT: return "assistant";
        case MessageRole::TOOL:      return "tool";
    }
    return "unknown";
}

/// One entry of an OpenAI ``tool_calls`` array.
///
/// ``arguments`` is kept as the raw JSON *string* the model emitted, exactly as
/// the wire format carries it. Decoding is explicit via parsedArgs() so a
/// malformed payload surfaces as a thrown error at the point of use rather than
/// as a silently-empty argument object.
struct ToolCall {
    std::string id;        // e.g. "call_abc123" — correlates the role=tool reply
    std::string name;      // function.name
    std::string arguments; // function.arguments — a JSON object encoded as a string

    /// Decode ``arguments`` into a JSON object.
    /// An empty/whitespace-only string decodes to ``{}`` (what servers emit for
    /// a zero-argument function). Anything that is not a JSON object throws
    /// std::runtime_error naming the tool, the id, and the offending payload.
    GAIA_API json parsedArgs() const;

    /// Serialize to the OpenAI ``tool_calls`` element shape.
    GAIA_API json toJson() const;

    /// Parse one ``tool_calls`` element. Throws std::runtime_error with an
    /// actionable message when ``id`` or ``function.name`` is missing or blank.
    GAIA_API static ToolCall fromJson(const json& j);
};

namespace detail {
struct ToolFileStamp;
}

struct Message {
    MessageRole role;
    std::string content;
    std::optional<std::string> name;       // Tool name (for role=TOOL)
    std::optional<std::string> toolCallId; // Tool call ID (for role=TOOL)

    /// Native OpenAI tool calls carried by an ASSISTANT message. When non-empty,
    /// toJson() emits a spec-correct ``tool_calls`` array and sends ``content``
    /// as JSON null if it is empty (matching Python's assistant-turn shape).
    std::vector<ToolCall> toolCalls;

    /// When present, `parts` supersedes `content` on serialization:
    /// toJson() emits content as a JSON array of ContentPart. `content` is
    /// left untouched but ignored. This is additive/source-compatible —
    /// existing aggregate initialization continues to work.
    std::optional<std::vector<ContentPart>> parts;

    /// An ASSISTANT message's reasoning, as the server returned it (reasoning_content), sent back
    /// as reasoning_content within the turn: a model that thinks before tool calls (DeepSeek) is
    /// meant to see its earlier steps' reasoning, or it works the whole derivation out again.
    std::optional<std::string> reasoning;
    /// The field the server sent `reasoning` in ("reasoning_content" or "reasoning"), echoed back.
    std::string reasoningField = "reasoning_content";

    /// Local provenance for a saved tool result. Never sent to the model.
    std::shared_ptr<const detail::ToolFileStamp> toolSource;

    /// Serialize to OpenAI-compatible chat message JSON.
    /// Defined out-of-line in types.cpp to avoid ODR hazards for consumers
    /// linked against a prebuilt gaia_core.
    GAIA_API json toJson() const;

    /// Factory: build a user message with optional images. Text is placed
    /// first, followed by image parts in the order supplied. When `text`
    /// is empty and images are provided, the content array contains only
    /// image parts (no empty-text stub). When both are empty, the message
    /// has empty string content.
    GAIA_API static Message fromUser(const std::string& text,
                                     const std::vector<Image>& images = {});
};

// ---- Tool Types ----

enum class ToolParamType {
    STRING,
    INTEGER,
    NUMBER,
    BOOLEAN,
    ARRAY,
    OBJECT,
    UNKNOWN
};

inline std::string paramTypeToString(ToolParamType t) {
    switch (t) {
        case ToolParamType::STRING:  return "string";
        case ToolParamType::INTEGER: return "integer";
        case ToolParamType::NUMBER:  return "number";
        case ToolParamType::BOOLEAN: return "boolean";
        case ToolParamType::ARRAY:   return "array";
        case ToolParamType::OBJECT:  return "object";
        case ToolParamType::UNKNOWN: return "unknown";
    }
    return "unknown";
}

/// Read an environment variable as UTF-8. Returns false when it is unset, so a
/// caller can tell unset from set-but-empty. On Windows the value is read wide
/// and converted, since the narrow CRT environment is in the ANSI code page;
/// unpaired UTF-16 surrogates become U+FFFD.
GAIA_API bool readEnvVar(const char* name, std::string& value);

/// The variable as UTF-8, or @p defaultValue when it is unset.
inline std::string getEnvVar(const char* name, const std::string& defaultValue = "") {
    std::string value;
    return readEnvVar(name, value) ? value : defaultValue;
}

struct ToolParameter {
    std::string name;
    ToolParamType type = ToolParamType::UNKNOWN;
    bool required = true;
    std::string description;
    /// The JSON schema sent for this parameter in place of the bare type, for a parameter
    /// whose shape the model must be told. Null = type and description only.
    json schema = nullptr;
};

// Callback type for tool functions.
// Takes JSON arguments, returns JSON result.
using ToolCallback = std::function<json(const json&)>;

// Callback invoked for each token as it arrives during streaming inference.
using StreamCallback = std::function<void(const std::string& token)>;

// ---- Security Types ----

// Declared in order of increasing severity — stricterPolicy() relies on it.
enum class ToolPolicy { ALLOW, CONFIRM, DENY };

/// Return the stricter of two policies. Used where a gate must never be
/// weakened by a laxer default (e.g. MCP tool registration).
constexpr ToolPolicy stricterPolicy(ToolPolicy a, ToolPolicy b) {
    static_assert(ToolPolicy::ALLOW < ToolPolicy::CONFIRM && ToolPolicy::CONFIRM < ToolPolicy::DENY,
                  "ToolPolicy must stay ordered by severity");
    return a < b ? b : a;
}

// DENY is a person's no. UNATTENDED means nobody could be asked or nobody
// answered: the call is not run, and it is not remembered as declined.
enum class ToolConfirmResult { ALLOW_ONCE, ALWAYS_ALLOW, DENY, UNATTENDED };

// Returns sanitized args or throws std::invalid_argument to reject the call.
using ToolValidateCallback = std::function<json(const std::string& toolName, const json& args)>;

/// Tools whose `command` argument is a shell command line, so every check on one covers both.
inline bool isShellTool(const std::string& name) { return name == "bash_execute" || name == "wait_for_condition"; }

// Returns ALLOW_ONCE, ALWAYS_ALLOW, DENY, or UNATTENDED.
using ToolConfirmCallback = std::function<ToolConfirmResult(const std::string& toolName, const json& args)>;


/// What a tool found when it checked a call before anyone was asked about it.
struct ToolPreview {
    /// Set: the call can't run. Returned to the model, and no card is shown.
    std::optional<json> refused;
    /// False: this call runs without a card, as a read does.
    bool asks = true;
    /// Merged into the arguments the card gets. The tool runs with its own arguments.
    json shown = json::object();
    /// Kept until the call has run or was refused; dropping it forgets what was prepared.
    std::shared_ptr<void> held;
};

struct ToolInfo {
    std::string name;
    std::string description;
    std::vector<ToolParameter> parameters;
    ToolCallback callback;
    bool atomic = false;
    ToolPolicy policy = ToolPolicy::ALLOW;                // default = backwards-compatible
    bool enabled = true;                                  // false = hidden from prompt + rejected on execute
    // A held-back tool stays out of the sent list. A turn can name it beside
    // the request or find it by search. The same permission checks apply.
    bool listed = true;
    std::optional<ToolValidateCallback> validateArgs;     // per-tool argument validator

    // MCP metadata (populated when tool comes from MCP server)
    std::optional<std::string> mcpServer;
    std::optional<std::string> mcpToolName;

    /// What an "always allow" answer covers for one call. Unset = the whole
    /// tool. A shell tool returns the program ("pytest"), so one approval never
    /// becomes permission to run anything.
    /// "" means nothing is narrow enough to grant: the call is asked about every time.
    std::function<std::string(const json& args)> grantScope;

    /// Tools with the same family share their grants (a write's "always" covers an
    /// edit there). Unset = the tool's own name.
    std::string grantFamily;

    /// False for tools that require fresh one-time approval on every call and
    /// must never accept or save a standing "always allow" grant.
    bool allowAlways = true;

    /// For a CONFIRM tool: false lets this one call run without asking (a
    /// read-only shell command). Unset = every call asks.
    std::function<bool(const json& args)> needsConfirm;

    /// For a CONFIRM tool: checks the call before the card. Decides whether to ask, like
    /// needsConfirm, and what the card shows. A throw refuses the call.
    std::function<ToolPreview(const json& args)> preview;

    /// True when one result may take a quarter of the context window instead of the usual cap:
    /// for a tool whose result is already the short form of a lot of reading.
    bool wideResult = false;

    /// A text parameter a UI may show as a live draft while the model is still
    /// writing the call (a file's content). Empty = the tool has no draft.
    std::string draftArgument;

    /// The file a draft is for, from the string arguments written before it
    /// (absolute, UTF-8). "" or a throw leaves the draft unnamed. Needs draftArgument.
    std::function<std::string(const json& written)> draftTarget;

    /// False only when the tool never reads or changes the process's working folder
    /// (including relative paths), so a multi-chat host can run it without locking it.
    bool usesWorkingFolder = true;

    /// Arguments that only title the call for a person (a command's "description").
    /// The tool ignores them, and an approval or a no is remembered without them.
    std::vector<std::string> displayOnlyArgs;

    /// Optional wording for native tool calls with a short prompt. A full prompt
    /// or a client listing the tools always gets the original description.
    std::string shortDescription;
};

// ---- LLM Usage Statistics ----

struct UsageStats {
    int promptTokens = 0;
    int completionTokens = 0;
    int totalTokens = 0;
    /// Prompt tokens the provider served from its own cache (part of promptTokens).
    int cachedTokens = 0;
    /// Largest single call, prompt plus completion: how full the window got.
    int peakContextTokens = 0;
    /// Lemonade's own count of the latest call's whole prompt (x_lemonade_context); 0 when not sent.
    int serverPromptTokens = 0;
    /// The window one request gets on that server (capacity_tokens); 0 when not sent.
    int serverWindow = 0;
    /// GAIA's own guess for a stopped reply whose server sent no count.
    bool estimated = false;
    /// At least one provider request omitted a count needed to price this turn.
    bool incomplete = false;

    // Keep the measured part of a mixed total separate from the rough
    // numbers used for context and run budgets. A call without a complete
    // pair of provider counts cannot contribute to a spending minimum.
    struct Reported {
        int input = 0;
        int output = 0;
        int cached = 0;
    };
    std::optional<Reported> measuredPart;

    Reported reported() const {
        if (measuredPart) return *measuredPart;
        if (estimated || incomplete || promptTokens <= 0 || completionTokens < 0 ||
            cachedTokens < 0 || cachedTokens > promptTokens) return {};
        return {promptTokens, completionTokens, cachedTokens};
    }

    void markIncomplete() {
        measuredPart = reported();
        incomplete = true;
    }

    int promptAndCompletion() const {
        const auto count = static_cast<long long>(promptTokens) + completionTokens;
        return static_cast<int>((std::min)(count, static_cast<long long>((std::numeric_limits<int>::max)())));
    }

    void operator+=(const UsageStats& other) {
        // Provider counts are untrusted. Keep long-running totals monotonic.
        const auto add = [](int a, int b) {
            constexpr int high = (std::numeric_limits<int>::max)();
            return b <= 0 ? a : a > high - b ? high : a + b;
        };
        if (estimated || incomplete || other.estimated || other.incomplete) {
            const auto a = reported();
            const auto b = other.reported();
            measuredPart = Reported{add(a.input, b.input), add(a.output, b.output), add(a.cached, b.cached)};
        }
        promptTokens = add(promptTokens, other.promptTokens);
        completionTokens = add(completionTokens, other.completionTokens);
        totalTokens = add(totalTokens, other.totalTokens);
        cachedTokens = add(cachedTokens, other.cachedTokens);
        estimated |= other.estimated;
        incomplete |= other.incomplete;
        peakContextTokens = (std::max)(peakContextTokens, other.peakContextTokens);  // parenthesised: windows.h defines max()
        // A count describes one request, so the latest one stands.
        if (other.serverPromptTokens > 0) {
            serverPromptTokens = other.serverPromptTokens;
            serverWindow = other.serverWindow;
        }
    }

    json toJson() const {
        json j = {{"prompt_tokens", promptTokens},
                  {"completion_tokens", completionTokens},
                  {"total_tokens", totalTokens}};
        if (peakContextTokens > 0 || cachedTokens > 0) j["cached_tokens"] = cachedTokens;
        if (peakContextTokens > 0) j["peak_context_tokens"] = peakContextTokens;
        if (estimated || incomplete) {
            j["estimated"] = true;
            const auto known = reported();
            if (known.input > 0) {
                j["reported"] = {{"input_tokens", known.input}, {"output_tokens", known.output},
                                 {"cached_tokens", known.cached}};
            }
        }
        return j;
    }
};

// ---- Parsed LLM Response ----

struct ParsedResponse {
    std::string thought;
    std::string goal;

    // Exactly one of these should be set:
    std::optional<std::string> answer;        // Final answer text
    std::optional<std::string> toolName;      // Tool to call
    std::optional<json>        toolArgs;      // Arguments for tool
    std::optional<json>        plan;          // Multi-step plan (array)

    // A call written as <function=name><parameter=key>: every value is text,
    // to be typed against the tool's parameters.
    bool toolArgsAreText = false;
    // Tool-call tags that cannot be run as written (cut off, no name): neither
    // a call nor an answer. Holds what is wrong, for the model.
    std::optional<std::string> malformedToolCall;
    // Further tag-written calls in the same reply; only the first one is run.
    size_t droppedToolCalls = 0;
    // A call written in a text reply, as written: one copied out of a file read is a quote.
    std::string callText;
};

// ---- Agent Configuration ----

/// Return the default streaming setting, honoring the GAIA_STREAMING
/// environment variable if set (1 = enabled, anything else = disabled).
inline bool defaultStreaming() {
    return getEnvVar("GAIA_STREAMING") == "1";
}

/// Return the default LLM base URL, honoring the LEMONADE_BASE_URL
/// environment variable if set (matching the Python CLI behavior).
inline std::string defaultBaseUrl() {
    return getEnvVar("LEMONADE_BASE_URL", "http://localhost:13305/api/v1");
}

// ---- Decision Support ----

/// A user-facing choice presented after an LLM yes/no confirmation prompt.
struct Decision {
    std::string label;       // display text: "Yes", "No"
    std::string value;       // sent to LLM: "yes", "no"
    std::string description; // hint: "Confirm and proceed"
};

// ---- Response / tool-call protocol selection ----

/// Shape the agent asks the model to reply in when the prompt-JSON path is
/// active. Mirrors Python ``Agent.response_mode``.
///   Planning       — JSON-only replies with thought/goal/plan/tool structure.
///   Conversational — plain text, with a bare JSON object only for tool calls.
/// Ignored when native tool calling is active: the model then uses the OpenAI
/// function-calling protocol and no response-format template is sent at all.
enum class ResponseMode { Planning, Conversational };

/// Whether to drive tools with the native OpenAI ``tools`` / ``tool_calls``
/// protocol instead of the prompt-JSON envelope.
///   Auto   — decide per model via isToolCallingModel() (default).
///   Always — force native, whatever the model id says. Use for an
///            OpenAI-compatible server whose model ids this build cannot know.
///   Never  — force the prompt-JSON path.
enum class NativeToolCalls { Auto, Always, Never };

inline std::string responseModeToString(ResponseMode m) {
    return m == ResponseMode::Conversational ? "conversational" : "planning";
}

inline std::string nativeToolCallsToString(NativeToolCalls m) {
    switch (m) {
        case NativeToolCalls::Auto:   return "auto";
        case NativeToolCalls::Always: return "always";
        case NativeToolCalls::Never:  return "never";
    }
    return "auto";
}

/// Throws std::invalid_argument on an unrecognized value (no silent default).
GAIA_API ResponseMode responseModeFromString(const std::string& s);
GAIA_API NativeToolCalls nativeToolCallsFromString(const std::string& s);

/// The reply limit for a model loaded with a `contextSize`-token window, as the
/// Python agent sizes it: a quarter of the window up to 32768, never below the
/// 32K window's 8192, and never more than half a window under 16K.
GAIA_API int localMaxOutputTokens(int contextSize);

/// True for an empty effort (none sent) or one word up to 32 characters that starts
/// with a lowercase letter, then lowercase letters, digits, '-' or '_': low, high, xhigh, ...
/// Which words an endpoint accepts is its own business.
GAIA_API bool validReasoningEffort(const std::string& effort);

/// Per-turn chat choices, applied over the model card. Unset fields keep the
/// model defaults. Summaries and other internal calls use their own settings.
struct ChatSampling {
    std::optional<double> temperature;
    std::optional<double> topP;
    std::optional<int> topK;
    std::optional<double> minP;
    std::optional<double> repeatPenalty;
    std::optional<bool> enableThinking;
};

struct AgentConfig {
    std::string baseUrl = defaultBaseUrl();
    std::string modelId = "Qwen3-4B-GGUF";
    int maxSteps = 50;
    int maxPlanIterations = 3;
    int maxConsecutiveRepeats = 4;
    int maxHistoryMessages = 40; // Max messages kept between processQuery() calls (0 = unlimited)
    /// Once the history nears the window, fold its oldest turns into one summary
    /// (gaia/history_summary.h) instead of dropping them. Only for a caller that
    /// hands the agent the whole chat each turn, or keeps its history.
    bool historyCompaction = false;
    int contextSize = 16384;    // LLM context window size in tokens (n_ctx)
    /// Someone chose contextSize (a flag, setting or the turn), so a hosted model keeps it
    /// instead of the window its provider lists (Agent::hostedContextWindow).
    bool contextSizeChosen = false;
    int maxTokens = 4096;       // Max tokens in LLM response
    /// Size maxTokens each turn from the window the model is loaded with
    /// (localMaxOutputTokens) instead of using the fixed value.
    bool maxTokensFromWindow = false;
    /// The window the model is really loaded with, when larger than contextSize (or any
    /// size on the user's own server), limited to the user's context cap; 0 = unknown.
    int loadedContextSize = 0;
    /// Evict old tool results from the request once it passes half the loaded window:
    /// "off", "on", or "auto" (on for a local model; a hosted one whose cached input is too
    /// cheap for a cache break to pay waits until the window is full). GAIA_CONTEXT_EVICTION wins.
    std::string contextEviction = "auto";
    /// The latest step's results always stay whole; the ones before, back this many steps,
    /// while they fit a quarter of the window. GAIA_EVICT_KEEP wins.
    int evictKeepSteps = 3;
    /// Absolute overrides in tokens; 0 = half the window / 15% of it.
    /// GAIA_EVICT_THRESHOLD and GAIA_EVICT_MIN_BATCH win.
    long evictThresholdTokens = 0;
    long evictMinBatchTokens = 0;
    /// On a hosted model, a tool result over a quarter of the loaded window reaches the model as
    /// a summary plus its read_tool_output id; one over half of it, or over a quarter on a local
    /// model, is saved to the folder set with Agent::setToolResultFolder().
    /// GAIA_TOOL_RESULT_SUMMARIES=on|off wins. Not JSON.
    bool toolResultSummaries = true;
    /// The server is the user's own (GAIA's saved `external` choice): GAIA never reloads a
    /// model there, so the window it is loaded with is the budget. Set by the host, not JSON.
    bool usersServer = false;
    /// On the user's own server, a model loaded with a smaller window than this is still reloaded
    /// (0 = never). Its new window isn't saved there. Set by the host, not JSON.
    int reloadBelowWindow = 0;
    bool debug = false;
    bool showPrompts = false;
    bool streaming = defaultStreaming();  // also controlled by GAIA_STREAMING=1
    /// Stream only on a turn whose model calls tools natively: a prompt-JSON model writes its
    /// calls as text, which is not an answer. Set by the host, not JSON.
    bool streamNativeOnly = false;
    bool silentMode = false;
    bool structuredEvents = false;  // Always emit structured events (thought, goal, answer)
                                    // even during streaming. Used by JsonEventOutputHandler
                                    // so the TUI/WebUI gets both stream tokens AND agent events.
    double temperature = 0.7;  // LLM sampling temperature (0.0 = deterministic)
    std::optional<double> topP;  // explicit nucleus sampling override, after model-card defaults
    /// Stop a streamed reply whose reasoning passes about this many tokens before any answer
    /// text or tool call, and ask the model to act instead (0 = no budget). Only a streamed
    /// reply can be stopped part-way. Also set by GAIA_REASONING_BUDGET.
    int reasoningBudget = 0;
    /// Seconds the whole task may take, counted from the start of the turn (0 = no limit). The
    /// model is told; it hears at half and at 80% of the time; a tool's own timeout is cut to the
    /// time left; and shortly before the end the turn stops for a closing answer. Also set by
    /// GAIA_TIME_LIMIT.
    int timeLimitSec = 0;
    /// Unattended only. Check changes to task files once before giving the final answer.
    bool finalCheck = true;
    /// Send an assistant message's reasoning back with it for the rest of the turn, when the server
    /// returned one (never otherwise). Dropped by default after the turn, and oldest first when the
    /// context is full. Off by default: it costs prompt tokens on every later step and some servers
    /// refuse the field. gaiacpp -p turns it on.
    bool resendReasoning = false;
    /// Launch-only opt-in for an embedded conversation. Keep these fields in process memory
    /// for the same model on following turns. Never inherited from saved agent settings.
    bool resendReasoningAcrossRequests = false;

    /// A run nobody watches (gaiacpp -p): a reply that thought to a limit with no answer is asked
    /// again up to ten times instead of once, a streamed one included, and a stream that drops
    /// part-way is sent again like any failed request (no one saw the text that streamed).
    bool headless = false;

    /// Start with the model card's sampling (knownSampling) when available.
    /// Chat overrides replace individual fields after the card is selected.
    bool cardSampling = false;

    /// Sent as ``reasoning_effort`` on every chat completion request (low, high,
    /// ...: whichever levels the model takes). Empty sends nothing, and the
    /// server uses its own default. Also set by GAIA_REASONING_EFFORT.
    std::string reasoningEffort;
    /// reasoningEffort is a preference for every hosted model (GAIA's cloud_reasoning_effort): a
    /// model that refuses it is asked again without it, instead of ending the turn.
    bool reasoningEffortOptional = false;

    /// Reply shape requested on the prompt-JSON path. Ignored under native
    /// tool calling.
    ResponseMode responseMode = ResponseMode::Planning;

    /// Native OpenAI tool-calling policy. Auto consults isToolCallingModel().
    NativeToolCalls nativeToolCalls = NativeToolCalls::Auto;

    /// The skill set to activate for this launch — the `--skill-set` flag's
    /// home. Empty means "no explicit choice": the agent's selectSkillSet()
    /// hook decides, else the manifest's `default_skill_set`. A name the
    /// manifest does not declare throws; it is never downgraded to the default.
    ///
    /// Read by Agent::loadSkillSet(). An agent built on the library calls that
    /// itself once its skill loader is installed: the base Agent never does, so
    /// there this field alone loads nothing. gaiacpp calls it at start-up when
    /// this or skillManifest is set. See gaia/skill_sets.h.
    std::string skillSet;

    /// Path to the agent's gaia-agent.yaml, whose `skills:` / `skill_sets:` /
    /// `default_skill_set` blocks Agent::loadSkillSet() loads. Empty
    /// auto-detects one beside the running executable (then its parent
    /// directory), which is the layout a packaged agent ships.
    std::string skillManifest;

    /// Experimental. Tools this agent may not see or call: names or globs, as
    /// ToolRegistry::withholdTools() takes. The host applies it once every tool
    /// is registered (after MCP servers connect), because a pattern matching no
    /// tool is an error; the base Agent does not. gaiacpp applies it at
    /// start-up, joined with --disallowed-tools.
    std::vector<std::string> disallowedTools;

    /// Experimental. The only tools this agent may see or call: names or globs,
    /// as ToolRegistry::allowOnlyTools() takes. Empty: no allow-list. Fails
    /// closed: a tool registered later (an MCP server, a skill) that matches
    /// none is dropped too, and a tool disallowedTools also names stays
    /// withheld. Applied by the host as disallowedTools is; gaiacpp applies it
    /// at start-up, narrowed further by --allowed-tools.
    std::vector<std::string> allowedTools;

    /// Value sent as ``tool_choice`` when native tool calling is active.
    /// "auto" lets the model decide; "required" forces a call. To disable
    /// native tool calling entirely, set nativeToolCalls = NativeToolCalls::Never.
    std::string toolChoice = "auto";

    /// Bearer key for the LLM endpoint (Lemonade with an API key, Fireworks,
    /// any hosted OpenAI-compatible server). Held in memory only: toJson()
    /// never writes it. Empty resolves apiKeyEnv, then GAIA_API_KEY, then
    /// LEMONADE_API_KEY (loopback endpoints and the server LEMONADE_BASE_URL
    /// names only) at Agent construction.
    std::string apiKey;

    /// Header the key is sent in. Empty sends `Authorization: Bearer <key>`;
    /// a name such as `api-key` sends `<name>: <key>` with no prefix and no
    /// Authorization header, for gateways that check a named header.
    std::string apiKeyHeader;

    /// Name of an environment variable holding the key. A config file names
    /// the variable instead of carrying the secret; an unset variable that is
    /// named here is a startup error, never an anonymous request.
    std::string apiKeyEnv;

    /// Extra attempts for a model call that failed transiently (connection
    /// error, HTTP 408/409/425/429/5xx), with exponential backoff (2, 4, 8 s,
    /// capped at 30). Other failures are not retried.
    int llmRetries = 3;

    /// Tool output longer than this is clipped in the conversation; the full
    /// text stays readable through the read_tool_output tool.
    int maxToolResultChars = 16000;

    /// Tell the model how many steps remain as the budget runs low, and ask
    /// for a tool-free closing answer when it runs out. Also enable the coding
    /// plan and first-edit reminder on long coding assignments.
    bool stepBudgetNotices = true;

    /// Run budget for one processQuery() turn. Zero means unlimited. Tokens are input plus output,
    /// summed over the turn's model calls (helpers included) and checked before each model call.
    /// Ordinary replies that reach the limit still run their tool calls. A closing file batch
    /// requires budget remaining after its proposal. Seconds count from the turn's start and
    /// also end a model call or command in flight. A trip
    /// ends the turn with status "incomplete" and stop_reason "token_limit_reached" or
    /// "time_limit_reached"; each turn starts with the whole budget again.
    long long maxTurnTokens = 0;
    double maxTurnSeconds = 0;

    /// "auto" (by model: isCompactModel), "full" or "compact". A compact model
    /// is offered fewer tools and no prose copy of the tool list.
    std::string featureTier = "auto";

    /// "auto", "full" or "short". The short prompt keeps the safety rules and drops the long working
    /// and style guidance. "auto" is short for a compact model, and when the window can't hold the full prompt.
    std::string promptSize = "auto";
    /// A window under this can't hold the full prompt and its tools (about 11,500 tokens) and a chat too.
    static constexpr int kFullPromptWindow = 16384;
    GAIA_API bool shortPrompt() const;

    /// Resolve featureTier against ``modelId``.
    GAIA_API bool compactFeatures() const;

    /// What the user can do when a reply is cut off at the limit, where they are. Empty: the
    /// command line's "Raise the limit (--max-tokens; ...)". An app that sets the limit itself
    /// names something its user can do instead.
    std::string replyLimitRemedy;

    /// What the user can do when a model answers only in its reasoning. Empty: the command
    /// line's "--native-tools always". An app that picks the tool protocol itself names
    /// something its user can do instead.
    std::string nativeToolsRemedy;

    /// Applied to chat turns by the host, never serialized into the general agent settings.
    ChatSampling chatSampling;

    /// The window tool output and history are sized to: the loaded one on the user's own
    /// server when known and not about to be reloaded (reloadBelowWindow), else contextSize.
    GAIA_API int budgetWindow() const;

    /// The window the model serves: the loaded one on the user's own server when known,
    /// else the larger of contextSize and loadedContextSize.
    GAIA_API int servedWindow() const;

    /// The reply limit sent with a request: maxTokens, but never more than half
    /// the context window, so a long reasoning block cannot fill the window, and
    /// at most 4096 for a compact model, whose longer replies are runaway repetition.
    GAIA_API int replyTokenLimit() const;

    /// Tool output longer than this is clipped: maxToolResultChars, scaled down
    /// for a small context window so a few reads cannot fill it.
    GAIA_API int toolResultCharLimit() const;

    /// Resolve the Auto policy against ``modelId``.
    GAIA_API bool useNativeToolCalls() const;

    /// Validate config fields; throws std::invalid_argument on violation.
    GAIA_API void validate() const;

    /// Construct from a JSON object. Missing fields retain defaults.
    /// Throws std::invalid_argument if any field is out of range.
    GAIA_API static AgentConfig fromJson(const json& j);

    /// Load config from a JSON file. All fields are optional.
    /// Throws std::runtime_error on file/parse error, std::invalid_argument on invalid values.
    GAIA_API static AgentConfig fromJsonFile(const std::string& path);

    /// Serialize persistent settings to JSON (round-trips through fromJson).
    /// Excludes apiKey and per-turn chat choices.
    GAIA_API json toJson() const;
};

/// The key an agent sends: apiKey, else the variable apiKeyEnv names (unset or
/// empty throws), else GAIA_API_KEY, else LEMONADE_API_KEY when
/// lemonadeKeyGoesTo(baseUrl), else "".
GAIA_API std::string resolveApiKey(const AgentConfig& config);

/// The request header that carries @p key: {"Authorization", "Bearer <key>"}
/// when @p headerName is empty, else {headerName, key}. Throws
/// std::invalid_argument when @p headerName fails validApiKeyHeader().
GAIA_API std::pair<std::string, std::string> apiKeyHeaderFor(const std::string& key,
                                                             const std::string& headerName);

/// True when @p name is an HTTP header name (RFC 9110 token characters) a key
/// can travel in: not one that frames the request, such as Content-Type or Host.
GAIA_API bool validApiKeyHeader(const std::string& name);

/// True for http(s)://localhost, 127.x.x.x or [::1].
GAIA_API bool isLoopbackUrl(const std::string& url);

/// True when LEMONADE_API_KEY may go to @p url: a loopback address, or the
/// server LEMONADE_BASE_URL names (same scheme, host and port; path and host
/// case aside). Never any other host.
GAIA_API bool lemonadeKeyGoesTo(const std::string& url);

} // namespace gaia
