// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/lemonade_client.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <thread>

#include "gaia/local_only.h"
#include "gaia/claude_compat.h"
#include "gaia/sse_parser.h"
#include "gaia/types.h" // getEnvVar
#include "gpu_linux.h"
#include "hardware_facts.h"
#include "lemonade_error.h"
#include "path_utils.h"
#include "server_url.h"
#include "settings.h"
#include "text_util.h"

namespace gaia {

namespace {

// A load goes ahead without the hardware facts after this long, when none are kept.
constexpr double kLoadHardwareWaitSec = 4.0;

// Proxies can send a sign-in page with HTTP 200 and even the original content type.
bool startsWithHtml(const std::string& body, bool labeledHtml = false) {
    const size_t start = body.find_first_not_of(" \t\r\n", body.rfind("\xEF\xBB\xBF", 0) == 0 ? 3 : 0);
    if (start == std::string::npos || body[start] != '<') return false;
    // Some relays use text/html even for valid JSON or streamed events.
    if (labeledHtml) return true;
    const auto prefix = detail::lowerAscii(body.substr(start, 16));
    return prefix.rfind("<!doctype html", 0) == 0 || prefix.rfind("<html", 0) == 0 ||
           prefix.rfind("<head", 0) == 0 || prefix.rfind("<body", 0) == 0;
}

void rejectWebPage(const HttpResponse& response, const std::string& body, const std::string& url) {
    const auto type = response.header("Content-Type");
    if (startsWithHtml(body, detail::lowerAscii(detail::trim(type.substr(0, type.find(';')))) == "text/html")) {
        throw HttpError("The model server at " + url + " returned a web page instead of a model reply. "
                        "Check the model server's base URL and whether a proxy requires sign-in.",
                        url, response.status);
    }
}

const json* findObject(const json& parent, const char* key) {
    if (!parent.is_object()) return nullptr;
    const auto it = parent.find(key);
    return (it != parent.end() && it->is_object()) ? &*it : nullptr;
}

// Smallest power of two strictly above both the prompt and the current
// window; 0 when the server reported neither, so no number is suggested.
long long suggestedContextWindow(int promptTokens, int nCtx) {
    const long long floor = std::max(promptTokens, nCtx);
    if (floor <= 0) return 0;
    long long window = 1;
    while (window <= floor) window <<= 1;
    return window;
}

// One decoder for every error shape: Lemonade's nested llama-server error,
// the OpenAI {"error":{"message":..}} object, and a bare {"error":"..."}.
std::string describeServerError(const json& body) {
    const auto it = body.find("error");
    if (it == body.end()) return "LLM server error";
    const json& err = *it;
    if (err.is_string()) {
        const std::string msg = err.get<std::string>();
        return msg.empty() ? "LLM server error" : msg;
    }

    const json* inner = &err;
    if (const json* details = findObject(err, "details")) {
        if (const json* response = findObject(*details, "response")) {
            if (const json* nested = findObject(*response, "error")) inner = nested;
        }
    }

    auto stringField = [](const json& obj, const char* key) -> std::string {
        if (!obj.is_object()) return "";
        const auto f = obj.find(key);
        return (f != obj.end() && f->is_string()) ? f->get<std::string>() : "";
    };
    auto intField = [](const json& obj, const char* key) -> int {
        const auto f = obj.find(key);
        return (f != obj.end() && f->is_number_integer()) ? f->get<int>() : 0;
    };

    std::string msg = stringField(*inner, "message");
    if (msg.empty()) msg = stringField(err, "message");

    if (msg.find("exceeds the available context size") != std::string::npos) {
        const int promptTokens = intField(*inner, "n_prompt_tokens");
        const int nCtx = intField(*inner, "n_ctx");
        const long long window = suggestedContextWindow(promptTokens, nCtx);
        const std::string target =
            window > 0 ? "a window of at least " + std::to_string(window) : "a larger window";
        return "Server context window too small: prompt is " + std::to_string(promptTokens) +
               " tokens but server n_ctx=" + std::to_string(nCtx) +
               ".\n"
               "  Reload the model with " + target + ": set the GAIA_CONTEXT_SIZE\n"
               "  environment variable (or AgentConfig::contextSize) and restart the agent;\n"
               "  it reloads its model at that window. If the model can't go that large,\n"
               "  shorten the prompt.";
    }
    return msg.empty() ? "LLM server error" : msg;
}

// Lemonade can report an unsuccessful restart without mentioning the watchdog in the message.
bool backendLossEvent(const json& body) {
    const auto* error = findObject(body, "error");
    if (!error || !error->contains("type") || error->at("type") != "backend_error") return false;
    if (error->contains("status_code") && error->at("status_code") != 500) return false;
    const auto* details = findObject(*error, "details");
    if (!details || !details->contains("code")) return false;
    const auto retry = details->find("retryable");
    if (retry == details->end() || !retry->is_boolean() || !retry->get<bool>()) return false;
    const auto& code = details->at("code");
    return code == "backend_unavailable" || code == "backend_watchdog_reset";
}

UsageStats errorUsage(const json& body) {
    detail::ReplyUsage usage;
    if (body.contains("usage")) usage.observe(body.at("usage"));
    return usage.counts();
}

struct ReportedChatError : std::runtime_error {
    ReportedChatError(const std::string& message, const UsageStats& counts)
        : std::runtime_error(message), usage(counts) {}
    UsageStats usage;
};

struct BackendLoss : ReportedChatError {
    using ReportedChatError::ReportedChatError;
};

[[noreturn]] void throwServerError(const json& body, bool chat) {
    if (chat && backendLossEvent(body)) throw BackendLoss(describeServerError(body), errorUsage(body));
    if (chat && body.contains("usage")) throw ReportedChatError(describeServerError(body), errorUsage(body));
    throw std::runtime_error(describeServerError(body));
}

// Loom uses the same code for a bad request and for invalid model output.
// Only the latter can be corrected by asking the model for a new tool call.
bool generatedToolError(const json& body) {
    const auto* error = findObject(body, "error");
    if (!error || !error->contains("type") || error->at("type") != "loom_output_error" ||
        !error->contains("code") || error->at("code") != "INVALID_ARGUMENT" ||
        (error->contains("status_code") && error->at("status_code") != 500)) return false;
    const auto message = error->find("message");
    if (message == error->end() || !message->is_string()) return false;
    const auto& text = message->get_ref<const std::string&>();
    return detail::startsWith(text, "tool call ") && text.find(": generated tool call ") != std::string::npos;
}

struct RejectedToolCall : ReportedChatError {
    explicit RejectedToolCall(const UsageStats& counts)
        : ReportedChatError("The server could not parse a tool call generated by the model.", counts) {}
};

void checkGeneratedToolCall(const json& body, const SseParser* stream = nullptr) {
    if (!generatedToolError(body)) return;
    auto usage = stream ? stream->reportedUsage() : errorUsage(body);
    // [DONE] after an error does not make an earlier running count final.
    if (stream && errorUsage(body).incomplete) usage.markIncomplete();
    throw RejectedToolCall(usage);
}

// Lemonade answers some failures with HTTP 200 and an {"error":..} body.
void throwIfErrorBody(const std::string& body, bool chat = false) {
    json parsed;
    try {
        parsed = parseBoundedJson(body);
    } catch (const json::parse_error&) {
        return; // not a JSON body -- the caller handles the raw text
    }
    if (parsed.is_object() && parsed.contains("error") && !parsed["error"].is_null()) {
        if (chat) checkGeneratedToolCall(parsed);
        throwServerError(parsed, chat);
    }
}

// A count in a /pull event; 0 when it is absent, null or not a positive number.
uint64_t pullCount(const json& event, const char* key) {
    const auto it = event.find(key);
    if (it == event.end() || !it->is_number() || it->get<double>() <= 0) return 0;
    return it->is_number_float() ? static_cast<uint64_t>(it->get<double>()) : it->get<uint64_t>();
}

PullProgress pullProgress(const json& event) {
    PullProgress p;
    const auto file = event.find("file");
    if (file != event.end() && file->is_string()) p.file = file->get<std::string>();
    p.fileIndex = static_cast<int>(pullCount(event, "file_index"));
    p.totalFiles = static_cast<int>(pullCount(event, "total_files"));
    p.bytesDownloaded = pullCount(event, "bytes_downloaded");
    p.bytesTotal = pullCount(event, "bytes_total");
    p.totalDownloadSize = pullCount(event, "total_download_size");
    return p;
}

// The read timeout a request gets: HttpClient takes 0 or less as its own default.
int effectiveTimeout(int timeoutSec) {
    return timeoutSec > 0 ? timeoutSec : HttpClientConfig{}.timeoutSec;
}

// Mirrors Python _model_ids_match(): trim, lowercase, strip a leading "user.".
std::string normalizeModelId(const std::string& raw) {
    std::string id = detail::lowerAscii(detail::trim(raw));
    if (id.rfind("user.", 0) == 0) id.erase(0, 5);
    return id;
}

std::string collapseWhitespace(const std::string& s) {
    std::istringstream in(s);
    std::string out, word;
    while (in >> word) {
        if (!out.empty()) out += ' ';
        out += word;
    }
    return out;
}

std::string withGpuTokenEmbd(const std::string& args) {
    std::istringstream in(args);
    for (std::string flag; in >> flag;) {
        if (flag == "--override-tensor" || flag == "-ot") return args;
    }
    return args.empty() ? std::string(LEMONADE_GPU_TOKEN_EMBD_ARGS)
                        : args + " " + LEMONADE_GPU_TOKEN_EMBD_ARGS;
}

bool isEmbedderModel(const std::string& modelName) {
    const std::string id = normalizeModelId(modelName);
    return id == "embeddinggemma-300m-gguf" || id == "embed-gemma-300m-flm";
}

// Models whose per-layer token table exceeds one Vulkan buffer (Qwen4's is 11.5 GB).
bool isCpuTokenEmbdModel(const std::string& modelName) {
    return normalizeModelId(modelName) == "qwen4-35b-a3b-gguf";
}

// Mirrors saved_llamacpp_backend() in src/gaia/llm/lemonade_client.py:
// returns the backend saved for a model in Lemonade's recipe_options, or "".
std::string savedLlamacppBackend(const json* catalogEntry) {
    if (!catalogEntry || !catalogEntry->is_object()) return {};
    const auto opts = catalogEntry->find("recipe_options");
    if (opts == catalogEntry->end() || !opts->is_object()) return {};
    const auto raw = opts->find("llamacpp_backend");
    if (raw == opts->end() || !raw->is_string()) return {};
    return detail::lowerAscii(detail::trim(raw->get<std::string>()));
}

// The llama.cpp backend a /system-info reply says Lemonade uses when a load names none, or "".
std::string defaultLlamacppBackend(const json& info) {
    const json* recipes = findObject(info, "recipes");
    const json* llamacpp = recipes ? findObject(*recipes, "llamacpp") : nullptr;
    if (!llamacpp) return {};
    const auto name = llamacpp->find("default_backend");
    if (name == llamacpp->end() || !name->is_string()) return {};
    return detail::lowerAscii(detail::trim(name->get<std::string>()));
}

// Mirrors _GAIA_SAVED_CHAT_ARGS + users_llamacpp_args() in src/gaia/llm/lemonade_client.py:
// returns the user's saved custom args, or "" when none are saved or they are GAIA's own flags.
std::string usersLlamacppArgs(const json* catalogEntry) {
    if (!catalogEntry || !catalogEntry->is_object()) return {};
    const auto opts = catalogEntry->find("recipe_options");
    if (opts == catalogEntry->end() || !opts->is_object()) return {};
    const auto raw = opts->find("llamacpp_args");
    if (raw == opts->end() || !raw->is_string()) return {};
    const std::string cleaned = collapseWhitespace(raw->get<std::string>());
    if (cleaned.empty()) return {};

    static const std::set<std::string> kGaiaSavedChatArgs = {
        LEMONADE_CHAT_LLAMACPP_ARGS,
        LEMONADE_COMPACT_LLAMACPP_ARGS,
        withGpuTokenEmbd(LEMONADE_CHAT_LLAMACPP_ARGS),
        withGpuTokenEmbd(LEMONADE_COMPACT_LLAMACPP_ARGS),
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 --ctx-checkpoints 16",
        withGpuTokenEmbd(
            "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 --ctx-checkpoints 16"),
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5",
        "--parallel 2 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5",
        "--parallel 1",
    };
    if (kGaiaSavedChatArgs.count(cleaned) > 0) return {};
    return detail::trim(raw->get<std::string>());
}

std::string preferredLlamacppBackend(const json& cfg) {
    const auto it = cfg.find("llamacpp_backend");
    if (it == cfg.end() || it->is_null() || !it->is_string()) return {};
    const std::string word = detail::lowerAscii(detail::trim(it->get<std::string>()));
    if (word.empty() || word == "auto") return {};
    return word;
}

std::atomic<bool> g_fullModelServerOff{false};

// harness_modes.json: only the full mode runs the full model server.
bool fullModelServerOn(const json& cfg) {
    if (g_fullModelServerOff) return false;
    if (const auto parts = cfg.find("harness_parts"); parts != cfg.end() && parts->is_object()) {
        if (const auto fms = parts->find("full_model_server"); fms != parts->end() && fms->is_boolean()) {
            return fms->get<bool>();
        }
    }
    if (const auto mode = cfg.find("harness_mode"); mode != cfg.end() && mode->is_string()) {
        const std::string word = detail::lowerAscii(detail::trim(mode->get<std::string>()));
        if (word == "light" || word == "balanced") return false;
    }
    return true;
}

bool isUsersServerUrl(const std::string& baseUrl, const json& cfg) {
    const auto mode = cfg.find("lemonade_mode");
    if (mode == cfg.end() || !mode->is_string() || detail::lowerAscii(detail::trim(mode->get<std::string>())) != "external") {
        return false;
    }
    // LEMONADE_BASE_URL overrides external mode unless it is GAIA's own export or ignored.
    const std::string embedded = detail::trim(setting(Setting::LemonadeEmbedded));
    const std::string envUrl = embedded == "1" ? "" : detail::trim(setting(Setting::LemonadeBaseUrl));
    if (!envUrl.empty()) {
        std::string ignored;
        if (const auto ig = cfg.find("lemonade_env_url_ignored"); ig != cfg.end() && ig->is_string()) {
            ignored = detail::trim(ig->get<std::string>());
        }
        const auto a = parseServerIdentity(envUrl);
        const auto b = parseServerIdentity(ignored);
        const bool sameIgnored = a.valid && b.valid && a.scheme == b.scheme && a.host == b.host && a.port == b.port;
        if (!sameIgnored) return false;
    }
    const auto savedIt = cfg.find("lemonade_base_url");
    if (savedIt == cfg.end() || !savedIt->is_string()) return false;
    const ServerIdentity mine = parseServerIdentity(savedIt->get<std::string>());
    const ServerIdentity theirs = parseServerIdentity(baseUrl);
    if (!mine.valid || !theirs.valid) return false;
    if (mine.scheme != theirs.scheme || mine.host != theirs.host || mine.port != theirs.port) return false;
    return theirs.path == mine.path ||
           (mine.path.empty() ? true : theirs.path.rfind(mine.path + "/", 0) == 0);
}

// Mirrors model_fit.gpu_count(): available GPU entries; one with no "available" flag counts.
int gpuCountInDevices(const json& devices) {
    if (!devices.is_object()) return 0;
    auto availableEntry = [](const json& entry) {
        if (!entry.is_object()) return false;
        const auto av = entry.find("available");
        return av == entry.end() || (av->is_boolean() && av->get<bool>());
    };
    int count = 0;
    for (const char* key : {"amd_gpu", "amd_igpu", "amd_dgpu", "nvidia_gpu", "metal"}) {
        const auto it = devices.find(key);
        if (it == devices.end() || it->is_null()) continue;
        if (it->is_array()) {
            for (const auto& entry : *it) count += availableEntry(entry) ? 1 : 0;
        } else if (availableEntry(*it)) {
            ++count;
        }
    }
    return count;
}

const json* findCatalogEntry(const json& catalog, const std::string& modelName) {
    if (!catalog.is_object()) return nullptr;
    const auto data = catalog.find("data");
    if (data == catalog.end() || !data->is_array()) return nullptr;
    for (const auto& entry : *data) {
        if (entry.is_object() && modelIdsMatch(entry.value("id", ""), modelName)) {
            return &entry;
        }
    }
    return nullptr;
}

} // namespace

std::optional<UsageStats> detail::chatErrorUsage(const std::exception& failure) {
    if (const auto* reported = dynamic_cast<const ReportedChatError*>(&failure)) return reported->usage;
    const auto* http = dynamic_cast<const HttpError*>(&failure);
    if (http && http->status() >= 400 && detail::endsWith(http->url(), "/chat/completions")) {
        const auto body = parseBoundedJsonOrDiscarded(http->body());
        if (body.contains("error") && body.contains("usage")) return errorUsage(body);
    }
    return std::nullopt;
}

bool detail::retryableBackendLoss(const std::exception& failure) {
    if (dynamic_cast<const BackendLoss*>(&failure)) return true;
    // Non-streaming chat returns the same error as an HTTP 500. Keep its original status and body.
    const auto* http = dynamic_cast<const HttpError*>(&failure);
    return http && http->status() == 500 && detail::endsWith(http->url(), "/chat/completions") &&
           backendLossEvent(parseBoundedJsonOrDiscarded(http->body()));
}

std::optional<UsageStats> detail::rejectedToolCall(const std::exception& failure) {
    if (const auto* rejected = dynamic_cast<const RejectedToolCall*>(&failure)) return rejected->usage;
    const auto* http = dynamic_cast<const HttpError*>(&failure);
    if (http && http->status() == 500 && detail::endsWith(http->url(), "/chat/completions")) {
        const auto body = parseBoundedJsonOrDiscarded(http->body());
        if (generatedToolError(body)) return errorUsage(body);
    }
    return std::nullopt;
}

void setFullModelServerOff(bool off) { g_fullModelServerOff = off; }

// ---------------------------------------------------------------------------
// URL normalization
// ---------------------------------------------------------------------------

/*static*/ std::string LemonadeClient::normalizeUrl(const std::string& url) {
    // Strip trailing slashes
    std::string result = url;
    while (!result.empty() && result.back() == '/') {
        result.pop_back();
    }

    // Preserve OpenAI-compatible /v1 endpoints and Lemonade /api/v1 endpoints.
    const std::string lemonadeSuffix = "/api/v1";
    const std::string openaiSuffix = "/v1";
    const bool hasLemonadeSuffix =
        result.size() >= lemonadeSuffix.size() &&
        result.substr(result.size() - lemonadeSuffix.size()) == lemonadeSuffix;
    const bool hasOpenAiSuffix =
        result.size() >= openaiSuffix.size() &&
        result.substr(result.size() - openaiSuffix.size()) == openaiSuffix;

    if (!hasLemonadeSuffix && !hasOpenAiSuffix) {
        result += lemonadeSuffix;
    }

    return result;
}

// ---------------------------------------------------------------------------
// Constructors
// ---------------------------------------------------------------------------

LemonadeClient::LemonadeClient(const LemonadeClientConfig& config)
    : debug_(config.debug) {
    // Resolve base URL: config → env LEMONADE_BASE_URL → default
    std::string url = config.baseUrl;
    if (url.empty()) {
        url = setting(Setting::LemonadeBaseUrl);
    }
    if (url.empty()) {
        url = LEMONADE_DEFAULT_URL;
    }
    setBaseUrl(url);
    http_.setDebug(debug_);

    // Resolve model: config → env LEMONADE_MODEL → empty
    model_ = config.model;
    if (model_.empty()) {
        model_ = getEnvVar("LEMONADE_MODEL");
    }

    contextSize_ = config.contextSize;
}

// Legacy constructor — delegates to config-based constructor.
LemonadeClient::LemonadeClient(const std::string& baseUrl, bool debug)
    : LemonadeClient(LemonadeClientConfig{baseUrl, "", 0, debug}) {}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

void LemonadeClient::setBaseUrl(const std::string& url) {
    baseUrl_ = normalizeUrl(url);
    http_.setBaseUrl(baseUrl_);
}

void LemonadeClient::setApiKey(const std::string& key, const std::string& header) {
    if (!header.empty()) (void)apiKeyHeaderFor("", header);  // throws on a name a key can't travel in
    if (!apiKeyHeaderName_.empty()) http_.removeDefaultHeader(apiKeyHeaderName_);
    http_.removeDefaultHeader("Authorization");
    apiKeyHeaderName_.clear();
    apiKeyHeaderValue_.clear();
    hasApiKey_ = false;
    urlSignIn_ = key.empty() || header.empty();
    http_.setUrlSignIn(urlSignIn_);
    if (key.empty()) return;
    auto [name, value] = apiKeyHeaderFor(key, header);
    http_.setDefaultHeader(name, value);
    apiKeyHeaderName_ = name;
    apiKeyHeaderValue_ = value;
    hasApiKey_ = true;
}

// ---------------------------------------------------------------------------
// Low-level HTTP helpers — thin forwards to gaia::HttpClient
// ---------------------------------------------------------------------------

std::string LemonadeClient::httpGet(const std::string& path, int timeoutSec) {
    // Lemonade health probes must fail fast, so the connect timeout tracks the
    // read timeout rather than the client default.
    return http_.get(path, {}, timeoutSec, timeoutSec).body;
}

std::string LemonadeClient::httpPost(const std::string& path, const std::string& body,
                                     int timeoutSec) {
    return http_.post(path, body, {}, timeoutSec).body;
}

// ---------------------------------------------------------------------------
// Server status
// ---------------------------------------------------------------------------

bool LemonadeClient::isServerRunning() {
    try {
        httpGet("/health", 5);
        return true;
    } catch (...) {
        return false;
    }
}

bool LemonadeClient::ready() {
    try {
        std::string body = httpGet("/health", 5);
        json j = parseBoundedJson(body);
        return j.value("status", "") == "ok";
    } catch (...) {
        return false;
    }
}

namespace {
// The entry for `model` in a /health body's all_models_loaded, or null.
// Matches case-insensitively and tolerates a leading "user." prefix.
const json* loadedModel(const json& health, const std::string& model) {
    if (model.empty() || !health.is_object()) return nullptr;
    const auto loaded = health.find("all_models_loaded");
    if (loaded == health.end() || !loaded->is_array()) return nullptr;
    for (const auto& entry : *loaded) {
        if (!entry.is_object()) continue;
        if (modelIdsMatch(entry.value("model_name", ""), model) ||
            modelIdsMatch(entry.value("id", ""), model)) {
            return &entry;
        }
    }
    return nullptr;
}

}  // namespace

bool modelIdsMatch(const std::string& a, const std::string& b) {
    const std::string na = normalizeModelId(a);
    const std::string nb = normalizeModelId(b);
    return !na.empty() && na == nb;
}

int loadedContextSize(const json& entry) {
    if (!entry.is_object()) return 0;
    const auto positive = [](const json& v) { return v.is_number_integer() && v.get<long long>() > 0; };
    const auto options = entry.find("recipe_options");
    if (options != entry.end() && options->is_object()) {
        const auto ctx = options->find("ctx_size");
        if (ctx != options->end() && positive(*ctx)) return ctx->get<int>();
    }
    // Loom takes no ctx_size: its bundle fixes the window, reported here.
    const auto window = entry.find("max_context_window");
    if (entry.value("recipe", "") == "loom" && window != entry.end() && positive(*window)) {
        return window->get<int>();
    }
    return 0;
}

int catalogContextWindow(const json& entry) {
    if (!entry.is_object()) return 0;
    const auto field = [&](const char* key) {
        const auto it = entry.find(key);
        if (it == entry.end() || !it->is_number_integer()) return 0;
        const long long v = it->get<long long>();
        return v > 0 && v <= (std::numeric_limits<int>::max)() ? static_cast<int>(v) : 0;
    };
    const auto text = [&](const char* key) {
        const auto it = entry.find(key);
        return it != entry.end() && it->is_string() ? it->get<std::string>() : std::string();
    };
    const bool cloud = text("recipe") == "cloud" || !text("cloud_provider").empty();
    return field(cloud ? "max_context_window" : "context_length");
}

int savedContextCap() {
    const json cfg = readGaiaConfig();
    const auto it = cfg.find("max_context_tokens");
    if (it == cfg.end() || it->is_null()) return 0;
    constexpr long long kMin = 8192, kMax = 16777216;
    const long long v = it->is_number_integer() ? it->get<long long>() : -1;
    if (v == 0) return 0;
    if (v < kMin || v > kMax) {
        throw std::runtime_error("max_context_tokens in " + paths::configFile().u8string() +
                                 " must be 0 (no cap) or a whole number of tokens from 8,192 to 16,777,216, "
                                 "but it is " + it->dump() +
                                 ". Run `gaia config set max_context_tokens 0` to use each model's full window.");
    }
    return static_cast<int>(v);
}

int hostedWindowFor(int listed, int cap) {
    const int window = listed > 0 ? listed : kHostedDefaultWindow;
    return cap > 0 ? (std::min)(window, cap) : window;
}

std::optional<json> catalogEntry(LemonadeClient& client, const std::string& modelId, const std::string& logTag) {
    // One model's entry first: the server builds the whole catalog one request at a time,
    // which many agents starting together would queue on.
    try {
        const json model = client.getModelDetails(modelId);
        if (model.is_object() && model.value("id", "") == modelId) return model;
    } catch (const std::exception& e) {
        // No such route on this server, or an id it cannot take in a path: the catalog answers instead.
        if (client.debug()) {
            std::cerr << logTag << " no model details at " << client.displayUrl() << ": " << e.what() << "\n";
        }
    }
    try {
        const json catalog = client.listModels(true);
        if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) return std::nullopt;
        for (const auto& model : catalog["data"]) {
            if (model.is_object() && model.value("id", "") == modelId) return model;
        }
        return json();
    } catch (const std::exception& e) {
        if (client.debug()) {
            std::cerr << logTag << " no model catalog at " << client.displayUrl() << ": " << e.what() << "\n";
        }
    }
    return std::nullopt;
}

int hostedContextWindow(LemonadeClient& client, const std::string& modelId) {
    const std::optional<json> entry = catalogEntry(client, modelId);
    return hostedWindowFor(entry ? catalogContextWindow(*entry) : 0, savedContextCap());
}

LemonadeHealth LemonadeClient::healthCheck() {
    LemonadeHealth h;
    try {
        std::string body = httpGet("/health", 10);
        h.raw = parseBoundedJson(body);
        h.running = true;

        // Extract loaded model id and context size from health response.
        // Lemonade health format:
        //   {"all_models_loaded": [{"model_name": "...", "recipe_options": {"ctx_size": N}}]}
        // A server holds a speech, a transcription and an embedding model beside
        // the chat model, in any order: report this client's model when it is
        // loaded, else the server's current chat model.
        const json* entry = loadedModel(h.raw, model_);
        const bool requested = entry != nullptr;
        // Null until the server's first load.
        if (!entry && h.raw.contains("model_loaded") && h.raw["model_loaded"].is_string()) {
            entry = loadedModel(h.raw, h.raw["model_loaded"].get<std::string>());
        }
        if (!entry && h.raw.contains("all_models_loaded") && h.raw["all_models_loaded"].is_array() &&
            !h.raw["all_models_loaded"].empty()) {
            entry = &h.raw["all_models_loaded"][0];
        }
        if (entry && entry->is_object()) {
            h.modelId = entry->value("model_name", "");
            // loadedModel also accepts an id. Keep the identifier that matched the
            // request so the caller can associate this window with the right model.
            if (requested && !modelIdsMatch(h.modelId, model_)) {
                h.modelId = entry->at("id").get<std::string>();
            }
            h.contextSize = loadedContextSize(*entry);
        }
    } catch (const json::exception&) {
        h.running = false;
    } catch (const HttpError& e) {
        h.running = false;
        h.error = e.what();
        h.errorStatus = e.status();
        h.errorBody = e.body();
    } catch (const std::exception& e) {
        h.running = false;
        h.error = e.what();
    }
    return h;
}

int LemonadeClient::slotsInFlags(const std::vector<std::string>& flags) {
    auto whole = [](const std::string& v) {
        if (v.empty() || v.size() > 4 || v.find_first_not_of("0123456789") != std::string::npos) return 0;
        return std::stoi(v);
    };
    for (size_t i = 0; i < flags.size(); ++i) {
        const std::string& f = flags[i];
        for (const char* name : {"--parallel", "-np"}) {
            const std::string flag = name;
            if (f == flag && i + 1 < flags.size()) return whole(flags[i + 1]);
            if (f.rfind(flag + "=", 0) == 0) return whole(f.substr(flag.size() + 1));
        }
    }
    return 0;
}

json LemonadeClient::serverProps() {
    if (baseUrl_.size() >= 7 && baseUrl_.substr(baseUrl_.size() - 7) == "/api/v1") return json();
    std::string root = baseUrl_;
    if (root.size() >= 3 && root.substr(root.size() - 3) == "/v1") root.resize(root.size() - 3);
    return parseBoundedJson(http_.get(root + "/props", {}, 10, 10).body);
}

ModelCapacity LemonadeClient::modelCapacity(const std::string& modelId) {
    ModelCapacity cap;
    const bool lemonade = baseUrl_.size() >= 7 && baseUrl_.substr(baseUrl_.size() - 7) == "/api/v1";
    try {
        if (!lemonade) {
            // A bare llama.cpp server answers /props beside /v1.
            std::string root = baseUrl_;
            if (root.size() >= 3 && root.substr(root.size() - 3) == "/v1") root.resize(root.size() - 3);
            const json props = parseBoundedJson(http_.get(root + "/props", {}, 10, 10).body);
            cap.slots = props.value("total_slots", 0);
            if (cap.slots <= 0) cap.unknown = redactUrlCredentials(root) + "/props names no total_slots";
            return cap;
        }
        const json health = parseBoundedJson(httpGet("/health", 10));
        const json* entry = loadedModel(health, modelId);
        if (!entry) {
            cap.unknown = modelId + " is not among the models " + displayUrl() + "/health reports loaded";
            return cap;
        }
        cap.recipe = entry->value("recipe", "");
        std::vector<std::string> launch;
        if (const auto cmd = entry->find("launch_command"); cmd != entry->end() && cmd->is_array()) {
            for (const auto& part : *cmd) {
                if (part.is_string()) launch.push_back(part.get<std::string>());
            }
        }
        std::vector<std::string> args;
        if (const auto options = entry->find("recipe_options"); options != entry->end() && options->is_object()) {
            std::istringstream in(options->value("llamacpp_args", ""));
            for (std::string word; in >> word;) args.push_back(word);
        }
        cap.slots = slotsInFlags(launch);
        if (cap.slots <= 0) cap.slots = slotsInFlags(args);
        cap.contextSize = loadedContextSize(*entry);
        for (const auto* flags : {&launch, &args}) {
            for (const auto& flag : *flags) {
                if (flag == "--kv-unified" || flag == "-kvu") cap.sharedWindow = true;
            }
        }
        cap.slotsStated = cap.slots > 0;
        // llama.cpp serves one request at a time unless told otherwise.
        if (cap.slots <= 0 && cap.recipe == "llamacpp") cap.slots = 1;
        if (cap.slots <= 0) cap.unknown = "the server reports no slot count for " + modelId;
    } catch (const std::exception& e) {
        cap.slots = 0;
        cap.unknown = std::string("the model server did not say: ") + e.what();
    }
    return cap;
}

int LemonadeClient::conversationSlot(const std::string& modelId) {
    if (modelId.empty() || baseUrl_.size() < 7 || baseUrl_.substr(baseUrl_.size() - 7) != "/api/v1") return -1;
    if (slotModel_ == modelId) return slotForModel_;
    const ModelCapacity cap = modelCapacity(modelId);
    // The server did not say: ask again next turn rather than leave the whole chat unpinned.
    if (cap.recipe.empty()) return -1;
    slotModel_ = modelId;
    slotForModel_ = cap.recipe == "llamacpp" && cap.slots > 1 ? kConversationSlot : -1;
    return slotForModel_;
}

int LemonadeClient::sideSlot(const std::string& modelId) {
    if (conversationSlot(modelId) != kConversationSlot) return -1;
    // Read fresh: llama.cpp holds a request pinned to a slot it lacks forever, and a reload can drop it.
    const ModelCapacity cap = modelCapacity(modelId);
    if (cap.recipe == "llamacpp" && cap.slots > kSideSlot) return kSideSlot;
    slotModel_.clear();
    return -1;
}

bool LemonadeClient::hasOneSlot(const std::string& modelId) {
    if (modelId.empty() || baseUrl_.size() < 7 || baseUrl_.substr(baseUrl_.size() - 7) != "/api/v1") return false;
    const ModelCapacity cap = modelCapacity(modelId);
    return cap.recipe == "llamacpp" && cap.slotsStated && cap.slots == 1;
}

LemonadeStatus LemonadeClient::getStatus() {
    LemonadeStatus status;
    status.url = displayUrl();

    try {
        LemonadeHealth health = healthCheck();
        status.running     = health.running;

        if (health.running) {
            status.contextSize = health.contextSize;

            // What is in memory comes from /health; /models lists what is downloaded.
            const auto loaded = health.raw.find("all_models_loaded");
            if (loaded != health.raw.end() && loaded->is_array()) {
                for (const auto& entry : *loaded) {
                    if (!entry.is_object()) continue;
                    json model = entry;
                    const auto text = [&entry](const char* key) {
                        const auto f = entry.find(key);
                        return f != entry.end() && f->is_string() ? f->get<std::string>() : std::string();
                    };
                    const std::string name = text("model_name");
                    model["id"] = name.empty() ? text("checkpoint") : name;
                    status.loadedModels.push_back(std::move(model));
                }
            }
        } else {
            status.error = health.error;
        }
    } catch (const std::exception& e) {
        status.running = false;
        status.error   = e.what();
    }

    return status;
}

// ---------------------------------------------------------------------------
// Model management
// ---------------------------------------------------------------------------

json LemonadeClient::listModels(bool showAll) {
    std::string path = "/models";
    if (showAll) path += "?show_all=true";
    std::string body = httpGet(path, 10);
    return parseBoundedJson(body);
}

json LemonadeClient::getModelDetails(const std::string& modelId) {
    std::string body = httpGet("/models/" + modelId, 10);
    return parseBoundedJson(body);
}

std::string LemonadeClient::recipeOf(const std::string& modelId) const {
    return modelIdsMatch(modelId, recipeModel_) ? loadedRecipe_ : std::string();
}

void LemonadeClient::unloadModel(const std::string& modelName, bool ignoreIfNotLoaded) {
    const std::string payload =
        modelName.empty() ? std::string("{}") : json{{"model_name", modelName}}.dump();
    try {
        const std::string body = httpPost("/unload", payload, 30);
        throwIfErrorBody(body);
    } catch (const HttpError& e) {
        const std::string lowerBody = detail::lowerAscii(e.body());
        const std::string lowerMsg = detail::lowerAscii(e.what());
        if (ignoreIfNotLoaded && !modelName.empty() && e.status() == 404 &&
            (lowerBody.find("not loaded") != std::string::npos ||
             lowerMsg.find("not loaded") != std::string::npos)) {
            return;
        }
        throw;
    }
    if (modelName.empty() || modelIdsMatch(model_, modelName)) {
        model_.clear();
    }
}

void LemonadeClient::waitUntilModelUnloaded(const std::string& modelName) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(unloadSettleTimeoutMs_);
    while (true) {
        if (abortCheck_ && abortCheck_()) {
            throw std::runtime_error("Model reload cancelled while waiting for '" + modelName +
                                     "' to unload.");
        }
        const LemonadeHealth h = healthCheck();
        // A failed probe is unknown, not confirmed absent.
        if (h.running && loadedModel(h.raw, modelName) == nullptr) {
            return;
        }
        if (std::chrono::steady_clock::now() >= deadline) {
            throw std::runtime_error("Timed out waiting for model '" + modelName +
                                     "' to unload on " + displayUrl() +
                                     " before reloading at a larger context window.");
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(unloadSettlePollMs_));
    }
}

bool LemonadeClient::checkModelLoaded(const std::string& modelId) {
    const std::string what = "Could not check whether " + modelId + " is loaded: the model server at " +
                             displayUrl();
    json health;
    try {
        health = parseBoundedJson(httpGet("/health", 10));
    } catch (const HttpError& e) {
        throw HttpError(what + " did not answer its health check: " + e.what(), e.url(), e.status(), e.body(),
                        e.certificateRejected());
    } catch (const json::exception& e) {
        throw std::runtime_error(what + " answered its health check with something that is not JSON (" +
                                 e.what() + "). Check that the URL points at a Lemonade server.");
    }
    if (!health.is_object()) {
        throw std::runtime_error(what + " answered its health check with JSON that is not an object. "
                                        "Check that the URL points at a Lemonade server.");
    }
    const auto loaded = health.find("all_models_loaded");
    if (loaded == health.end() || !loaded->is_array()) return false;
    for (const auto& entry : *loaded) {
        const auto name = entry.is_object() ? entry.find("model_name") : entry.end();
        if (name != entry.end() && name->is_string() && modelIdsMatch(name->get<std::string>(), modelId)) return true;
    }
    return false;
}

json LemonadeClient::getSystemInfo(bool verbose) {
    std::string path = "/system-info";
    if (verbose) path += "?verbose=true";
    std::string body = httpGet(path, 10);
    return parseBoundedJson(body);
}

json LemonadeClient::getHardwareInfo(std::optional<double> firstWaitSec) {
    // The request can outlive this client, so it gets an HTTP client of its own.
    HttpClientConfig config;
    config.baseUrl = baseUrl_;
    config.connectTimeoutSec = 4;
    config.urlSignIn = urlSignIn_;
    config.debug = debug_;
    if (!apiKeyHeaderName_.empty()) config.defaultHeaders[apiKeyHeaderName_] = apiKeyHeaderValue_;
    const hardware_facts::Fetch fetch = [config](int timeoutSec) {
        HttpClient http(config);
        return parseBoundedJson(http.get("/system-info", {}, timeoutSec).body);
    };
    return hardware_facts::read(baseUrl_, fetch, firstWaitSec).info;
}

json LemonadeClient::pullModel(const std::string& modelName, const std::string& checkpoint,
                               const std::string& recipe, const PullProgressCallback& onProgress,
                               int timeoutSec) {
    if (modelName.empty()) throw std::invalid_argument("pullModel: no model named");
    const bool registers = !checkpoint.empty() || !recipe.empty();
    if (registers && modelName.rfind("user.", 0) != 0) {
        throw std::invalid_argument(
            "A checkpoint or recipe registers a new model, so its name must start with 'user.' "
            "(got '" + modelName + "'). To download a built-in model, pass its name alone.");
    }
    json body = {{"model_name", modelName}, {"stream", true}};
    if (!checkpoint.empty()) body["checkpoint"] = checkpoint;
    if (!recipe.empty()) body["recipe"] = recipe;

    // Each event is an `event: <kind>` line, then a `data: <json>` line.
    constexpr size_t kMaxLine = 1u << 20;
    std::string line, kind, notEvents, failure;
    json complete;
    bool completed = false, stopped = false;
    const auto onLine = [&]() -> bool {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) {
            kind.clear();
            return true;
        }
        if (line.rfind("event:", 0) == 0) {
            kind = detail::trim(line.substr(6));
            return true;
        }
        if (line.rfind("data:", 0) != 0) {
            if (line[0] != ':' && notEvents.size() < 4096) notEvents += line + "\n";
            return true;
        }
        json data = parseBoundedJsonOrDiscarded(line.substr(5));
        if (!data.is_object()) {
            failure = "it sent an event that is not a JSON object: " + line.substr(0, 200);
            return false;
        }
        if (kind == "error") {
            failure = data.contains("error") ? describeServerError(data) : data.dump();
            return false;
        }
        if (kind == "complete") {
            complete = std::move(data);
            completed = true;
        } else if ((kind.empty() || kind == "progress") && onProgress) {
            onProgress(pullProgress(data));
        }
        return true;
    };
    const auto receive = [&](const char* data, size_t len) -> bool {
        if (abortCheck_ && abortCheck_()) {
            stopped = true;
            return false;
        }
        for (size_t i = 0; i < len; ++i) {
            if (data[i] != '\n') {
                line += data[i];
                if (line.size() <= kMaxLine) continue;
                failure = "it sent a line longer than " + std::to_string(kMaxLine) + " bytes";
                return false;
            }
            const bool more = onLine();
            line.clear();
            if (!more) return false;
        }
        return true;
    };

    const std::string url = displayUrl() + "/pull";
    const std::string again = " Run the same command again to continue it.";
    try {
        http_.postStreaming("/pull", body.dump(), receive, {}, timeoutSec);
    } catch (const HttpError&) {
        if (abortCheck_ && abortCheck_()) stopped = true;
        else throw;
    }
    if (stopped) throw std::runtime_error("The download of " + modelName + " was stopped." + again);
    if (failure.empty() && !line.empty()) onLine();
    if (failure.empty() && !completed) {
        // Lemonade refuses some pulls with HTTP 200 and an {"error":..} body instead of a stream.
        const json answered = parseBoundedJsonOrDiscarded(notEvents);
        if (answered.is_object() && answered.contains("error") && !answered["error"].is_null()) {
            failure = describeServerError(answered);
        }
    }
    if (!failure.empty()) {
        if (failure.back() == '.') failure.pop_back();
        throw std::runtime_error("Downloading " + modelName + " through " + url + " failed: " + failure + ".");
    }
    if (!completed) {
        throw std::runtime_error(
            "The model server at " + url + " ended the download of " + modelName +
            " without saying it was complete, so it may not be fully downloaded." + again +
            (notEvents.empty() ? "" : " It answered: " + notEvents.substr(0, 300)));
    }
    return complete;
}

std::vector<std::vector<float>> LemonadeClient::embeddings(const std::string& model,
                                                           const std::vector<std::string>& inputs,
                                                           size_t batchSize) {
    if (model.empty()) throw std::invalid_argument("embeddings: no embedding model named");
    if (batchSize == 0) batchSize = 1;
    std::vector<std::vector<float>> out;
    out.reserve(inputs.size());
    for (size_t start = 0; start < inputs.size(); start += batchSize) {
        const size_t end = std::min(inputs.size(), start + batchSize);
        json body = {{"model", model},
                     {"input", std::vector<std::string>(inputs.begin() + start, inputs.begin() + end)}};
        const std::string raw = httpPost("/embeddings", body.dump(-1, ' ', false,
                                                                  json::error_handler_t::replace), 120);
        throwIfErrorBody(raw);
        const json resp = parseBoundedJson(raw);
        if (!resp.contains("data") || !resp["data"].is_array() ||
            resp["data"].size() != end - start) {
            throw std::runtime_error("Embeddings from " + displayUrl() + " with model " + model +
                                     " returned " +
                                     (resp.contains("data") ? std::to_string(resp["data"].size())
                                                            : std::string("no")) +
                                     " vectors for " + std::to_string(end - start) +
                                     " inputs. Check that the model is an embedding model.");
        }
        std::vector<std::vector<float>> batch(end - start);
        std::vector<bool> filled(batch.size(), false);
        long long position = 0;
        for (const auto& item : resp["data"]) {
            const bool indexed = item.is_object() && item.contains("index") && item["index"].is_number_integer();
            const long long idx = indexed ? item["index"].get<long long>() : position;
            ++position;
            const bool inRange = idx >= 0 && static_cast<size_t>(idx) < batch.size();
            if (!inRange || filled[static_cast<size_t>(idx)]) {
                throw std::runtime_error(
                    "Embeddings from " + displayUrl() + " with model " + model + " returned index " +
                    std::to_string(idx) + (inRange ? " twice" : ", outside the batch") + " for " +
                    std::to_string(batch.size()) + " inputs, so the vectors cannot be matched to their "
                    "inputs. Check that the server follows the OpenAI embeddings format.");
            }
            filled[static_cast<size_t>(idx)] = true;
            batch[static_cast<size_t>(idx)] = item.at("embedding").get<std::vector<float>>();
        }
        for (auto& v : batch) out.push_back(std::move(v));
    }
    return out;
}

json LemonadeClient::loadModel(const std::string& modelName, int ctxSize, int timeoutSec) {
    return loadWithPolicy(modelName, ctxSize, timeoutSec, WindowPolicy::Configured);
}

json LemonadeClient::loadWithPolicy(const std::string& modelName, int ctxSize, int timeoutSec, WindowPolicy policy) {
    json payload = {{"model_name", modelName}};

    const json gaiaCfg = readGaiaConfig();
    const bool embedder = isEmbedderModel(modelName);
    const std::string chosenBackend = embedder ? std::string() : preferredLlamacppBackend(gaiaCfg);

    std::string recipe;
    std::string savedUserArgs;
    std::string savedBackend;
    std::string llamacppArgs;
    bool gaiaChatArgs = false;

    // Inspect the model catalog when chat flags or a user-chosen backend may apply.
    if (!embedder && (ctxSize > 0 || !chosenBackend.empty())) {
        json catalog;
        bool haveCatalog = false;
        try {
            catalog = listModels(/*showAll=*/true);
            haveCatalog = true;
        } catch (const HttpError& e) {
            if (e.status() == 401 || e.status() == 403) throw;
            if (!chosenBackend.empty()) {
                throw std::runtime_error("Could not read the model catalog at " + displayUrl() +
                                         "/models to check whether " + modelName +
                                         " runs on llama.cpp, so GAIA cannot apply your llama.cpp "
                                         "backend choice (" +
                                         chosenBackend + "): " + e.what());
            }
            if (debug_) {
                std::cerr << "[Lemonade] Could not read /models catalog for " << modelName << ": "
                          << e.what() << std::endl;
            }
        } catch (const std::exception& e) {
            if (!chosenBackend.empty()) {
                throw std::runtime_error("Could not read the model catalog at " + displayUrl() +
                                         "/models to check whether " + modelName +
                                         " runs on llama.cpp, so GAIA cannot apply your llama.cpp "
                                         "backend choice (" +
                                         chosenBackend + "): " + e.what());
            }
            if (debug_) {
                std::cerr << "[Lemonade] Could not read /models catalog for " << modelName << ": "
                          << e.what() << std::endl;
            }
        }

        if (haveCatalog) {
            if (const json* entry = findCatalogEntry(catalog, modelName)) {
                recipe = entry->value("recipe", "");
                if (recipe == "llamacpp") {
                    savedUserArgs = usersLlamacppArgs(entry);
                    savedBackend = savedLlamacppBackend(entry);
                    if (savedUserArgs.empty() && ctxSize > 0) {
                        llamacppArgs = fullModelServerOn(gaiaCfg)
                                           ? LEMONADE_CHAT_LLAMACPP_ARGS
                                           : LEMONADE_COMPACT_LLAMACPP_ARGS;
                        gaiaChatArgs = true;
                    }
                    if (!chosenBackend.empty()) {
                        payload["llamacpp_backend"] = chosenBackend;
                    }
                }
            }
        }
    }

    // Place token-embedding tables on Vulkan GPU only when Vulkan + GPU are active
    // and the model is not in CPU_TOKEN_EMBD_MODELS (matches Python _token_tables_go_on_gpu).
    // Vulkan0 must name the one GPU there is, on a server GAIA runs here, or llama-server won't start.
    const std::string configuredBackend = !chosenBackend.empty() ? chosenBackend : savedBackend;
    if (gaiaChatArgs && savedUserArgs.empty() &&
        (configuredBackend.empty() || configuredBackend == "vulkan") &&
        // With the GPU blocked, a model whose tables stay in RAM is checked too, for the warning below.
        (!isCpuTokenEmbdModel(modelName) || gpu_linux::blockedGpu()) &&
        !usersServer_ && !isUsersServerUrl(baseUrl_, gaiaCfg) && isLocalServerUrl(baseUrl_)) {
        try {
            // Offline, Lemonade takes a minute to answer; the model loads fine without the facts.
            const json info = getHardwareInfo(kLoadHardwareWaitSec);
            std::string effectiveBackend = configuredBackend;
            if (effectiveBackend.empty()) effectiveBackend = defaultLlamacppBackend(info);
            if (effectiveBackend == "vulkan") {
                const json* devices = findObject(info, "devices");
                if (devices && gpuCountInDevices(*devices) == 1) {
                    // Lemonade lists a GPU this account can't open; llama.cpp then has no Vulkan0.
                    const std::string blocked = gpu_linux::accessProblem();
                    if (blocked.empty()) {
                        llamacppArgs = withGpuTokenEmbd(llamacppArgs);
                    } else {
                        std::cerr << "[Lemonade] " << modelName << " will run on the CPU, slowly. " << blocked
                                  << std::endl;
                    }
                }
            }
        } catch (const HttpError& e) {
            if (e.status() == 401 || e.status() == 403) throw;
            std::cerr << "[Lemonade] Loading without the token tables on the GPU: could not read /system-info: "
                      << e.what() << std::endl;
        } catch (const std::exception& e) {
            std::cerr << "[Lemonade] Loading without the token tables on the GPU: could not read /system-info: "
                      << e.what() << std::endl;
        }
    }

    if (!llamacppArgs.empty()) {
        payload["llamacpp_args"] = llamacppArgs;
    }
    if (ctxSize > 0) {
        payload["ctx_size"] = ctxSize;
    }
    const bool saveOptions =
        policy == WindowPolicy::Configured && ctxSize > 0 && savedUserArgs.empty() && recipe != "cloud" &&
        !usersServer_ && !isUsersServerUrl(baseUrl_, gaiaCfg);
    if (saveOptions) {
        payload["save_options"] = true;
    }

    if (debug_) {
        std::cerr << "[Lemonade] Loading model: " << modelName
                  << " ctx_size=" << ctxSize << std::endl;
    }

    std::string body = httpPost("/load", payload.dump(), timeoutSec);
    throwIfErrorBody(body);
    json result = parseBoundedJson(body);
    model_ = modelName; // store on success
    return result;
}

std::optional<CpuOnlyNotice> LemonadeClient::cpuOnlyNotice(const std::string& modelId) {
    if (baseUrl_.size() < 7 || baseUrl_.substr(baseUrl_.size() - 7) != "/api/v1") return std::nullopt;
    const auto gpu = gpu_linux::blockedGpu();
    // Another server's account, or another PC's, may open what this one can't.
    if (!gpu || usersServer_ || !isLocalServerUrl(baseUrl_) || isUsersServerUrl(baseUrl_, readGaiaConfig())) {
        return std::nullopt;
    }
    const LemonadeHealth h = healthCheck();
    const json* entry = loadedModel(h.raw, modelId);
    if (!entry || entry->value("recipe", "") != "llamacpp") return std::nullopt;
    if (const auto pid = entry->find("pid"); pid != entry->end() && pid->is_number_integer() &&
                                             gpu_linux::ownedByAnotherAccount(pid->get<long long>())) {
        return std::nullopt;
    }
    std::string backend = savedLlamacppBackend(entry);
    if (backend.empty()) {
        try {
            backend = defaultLlamacppBackend(getHardwareInfo(kLoadHardwareWaitSec));
        } catch (const std::exception& e) {
            std::cerr << "[Lemonade] Could not tell whether " << modelId
                      << " runs on the CPU: could not read /system-info: " << e.what() << std::endl;
            return std::nullopt;
        }
    }
    // On the CPU by choice, there is nothing to fix.
    if (backend != "vulkan") return std::nullopt;

    CpuOnlyNotice notice;
    notice.message = modelId + " is running on the CPU, so replies are slow. " + gpu_linux::describe(*gpu);
    notice.params = {{"model", modelId}, {"device", gpu->device}};
    if (gpu->missing) {
        notice.key = "chat.gpuBlocked.missing";
    } else if (gpu->group.empty()) {
        notice.key = "chat.gpuBlocked.access";
    } else {
        notice.key = "chat.gpuBlocked.group";
        notice.params["group"] = gpu->group;
    }
    return notice;
}

bool LemonadeClient::wouldReload(int loadedCtx, int ctxSize) const {
    // Only Lemonade's own API can load a model.
    if (baseUrl_.size() < 7 || baseUrl_.substr(baseUrl_.size() - 7) != "/api/v1") return false;
    // A larger loaded window serves the request; reloading would evict another client's model.
    if (ctxSize == 0 || loadedCtx >= ctxSize) return false;
    // The user's own server keeps whatever window its owner loaded the model at.
    return !usersServer_ || (loadedCtx > 0 && loadedCtx < reloadBelowWindow_);
}

void LemonadeClient::ensureModelLoaded(const std::string& modelName, int ctxSize) {
    ensureWithPolicy(modelName, ctxSize, WindowPolicy::Configured);
}

void LemonadeClient::keepModelWindow(const std::string& modelName, int lastWorkingSize) {
    if (modelName.empty() || lastWorkingSize <= 0) throw std::invalid_argument("Expected a model and its window size");
    ensureWithPolicy(modelName, lastWorkingSize, WindowPolicy::Temporary);
}

void LemonadeClient::ensureWithPolicy(const std::string& modelName, int ctxSize, WindowPolicy policy) {
    std::string effectiveModel = modelName.empty() ? model_ : modelName;
    int effectiveCtx = (ctxSize < 0) ? contextSize_ : ctxSize;

    if (effectiveModel.empty()) {
        if (debug_) {
            std::cerr << "[Lemonade] ensureModelLoaded: no model specified, skipping" << std::endl;
        }
        return;
    }

    // Non-Lemonade OpenAI-compatible servers such as Ollama do not expose
    // Lemonade's /health and /load endpoints. In that case, skip model
    // management and let the server handle model selection from the request.
    if (baseUrl_.size() < 7 || baseUrl_.substr(baseUrl_.size() - 7) != "/api/v1") {
        if (debug_) {
            std::cerr << "[Lemonade] ensureModelLoaded: non-Lemonade endpoint detected, skipping" << std::endl;
        }
        return;
    }

    LemonadeHealth h = healthCheck();
    // A server busy with another load can miss one health check.
    for (int attempt = 1; attempt < 3 && !h.error.empty(); ++attempt) h = healthCheck();
    // A load request waits minutes for a model; a server that cannot answer /health gets none.
    if (!h.error.empty()) {
        throw std::runtime_error("Could not load model " + effectiveModel + ": the model server at " +
                                 displayUrl() + " did not answer its health check: " + h.error);
    }

    std::string unloadBeforeReload;
    if (const json* entry = h.running ? loadedModel(h.raw, effectiveModel) : nullptr) {
        // A cloud model has no local window to size, so its ctx_size never matches.
        loadedRecipe_ = entry->value("recipe", "");
        recipeModel_ = effectiveModel;
        const bool cloud = loadedRecipe_ == "cloud";
        const int loadedCtx = loadedContextSize(*entry);
        if (cloud || policy == WindowPolicy::Temporary || !wouldReload(loadedCtx, effectiveCtx)) {
            if (debug_) {
                std::cerr << "[Lemonade] Model already loaded: " << effectiveModel
                          << " ctx=" << loadedCtx << std::endl;
            }
            return;
        }
        // Lemonade's /load can no-op on an already-loaded model, leaving the stale ctx_size.
        // Unload this model and wait for /health to settle before reloading at effectiveCtx.
        unloadBeforeReload = entry->value("model_name", "");
        if (unloadBeforeReload.empty()) unloadBeforeReload = effectiveModel;
    }

    if (!unloadBeforeReload.empty()) {
        unloadModel(unloadBeforeReload, /*ignoreIfNotLoaded=*/true);
        waitUntilModelUnloaded(effectiveModel);
    }

    loadWithPolicy(effectiveModel, effectiveCtx, LEMONADE_MODEL_LOAD_TIMEOUT, policy);
}

std::pair<bool, std::string> LemonadeClient::validateContextSize(int tokens) {
    try {
        LemonadeHealth h = healthCheck();
        if (!h.running) {
            return {true, "Server not running — cannot validate"};
        }
        if (h.contextSize > 0 && tokens > h.contextSize) {
            return {false, "Token count " + std::to_string(tokens) +
                               " exceeds server context size " + std::to_string(h.contextSize)};
        }
        return {true, ""};
    } catch (const std::exception& e) {
        return {true, std::string("Validation skipped: ") + e.what()};
    }
}

// ---------------------------------------------------------------------------
// Inference
// ---------------------------------------------------------------------------

void LemonadeClient::refuseCloudUnderLocalOnly(const json& requestBody) {
    if (!localOnly()) return;
    const auto named = requestBody.find("model");
    const std::string model = named != requestBody.end() && named->is_string() ? named->get<std::string>() : model_;
    const std::string why = localOnlyRefusal(model, baseUrl_, [this](const std::string& m) {
        return recipesInCatalog(m, httpGet("/models?show_all=true", 10));
    });
    if (!why.empty()) throw CloudDisabledError(why);
}

std::string LemonadeClient::chatCompletions(const json& requestBody, int timeoutSec) {
    refuseCloudUnderLocalOnly(requestBody);
    // Text from a tool or a file may hold invalid UTF-8, which a strict dump throws on.
    // The read timeout restarts with every byte, so the whole reply gets the limit too.
    HttpReplyLimits limits;
    limits.totalTimeoutSec = effectiveTimeout(timeoutSec);
    limits.maxBytes = maxReplyBytes_;
    const auto encode = [](const json& body) {
        return body.dump(-1, ' ', false, json::error_handler_t::replace);
    };
    const auto payload = baseUrl_ == kClaudeEndpoint ? encode(claudeRequest(requestBody)) : encode(requestBody);
    auto response = http_.postWithLimits("/chat/completions", payload, limits, {}, timeoutSec);
    rejectWebPage(response, response.body, displayUrl() + "/chat/completions");

    // Lemonade returns HTTP 200 even for server-side errors -- check the body
    // before returning so all callers get a proper exception instead of a
    // malformed response.
    throwIfErrorBody(response.body, /*chat=*/true);

    return std::move(response.body);
}

// ---------------------------------------------------------------------------
// Streaming inference
// ---------------------------------------------------------------------------

std::string LemonadeClient::chatCompletionsStreaming(const json& requestBody,
                                                      StreamCallback onToken,
                                                      int timeoutSec) {
    std::vector<ToolCall> ignored;
    return chatCompletionsStreaming(requestBody, std::move(onToken), ignored, timeoutSec);
}

std::string LemonadeClient::chatCompletionsStreaming(const json& requestBody,
                                                      StreamCallback onToken,
                                                      std::vector<ToolCall>& outToolCalls,
                                                      int timeoutSec, int silenceSec) {
    bool invalidToolList = false;
    auto raw = chatCompletionsStreaming(requestBody, std::move(onToken), outToolCalls, timeoutSec, silenceSec,
                                        invalidToolList);
    if (invalidToolList) throw std::runtime_error("The model returned an invalid list of tool calls.");
    return raw;
}

std::string LemonadeClient::chatCompletionsStreaming(const json& requestBody, StreamCallback onToken,
                                                      std::vector<ToolCall>& outToolCalls, int timeoutSec,
                                                      int silenceSec, bool& invalidToolList) {
    invalidToolList = false;
    outToolCalls.clear();
    refuseCloudUnderLocalOnly(requestBody);

    json body = baseUrl_ == kClaudeEndpoint ? claudeRequest(requestBody) : requestBody;
    body["stream"] = true;
    // Without this a streamed reply carries no token counts at all.
    if (!body.contains("stream_options")) body["stream_options"] = {{"include_usage", true}};

    SseParser parser(std::move(onToken));
    parser.setStopOnMalformed(true);
    if (reasoningCallback_) parser.setReasoningCallback(reasoningCallback_);
    if (toolCallCallback_) parser.setToolCallCallback(toolCallCallback_);
    std::string rawBytes;

    // The read timeout restarts with every byte, keep-alive lines included, so the wait
    // for new output is timed here.
    const auto patience = std::chrono::seconds(effectiveTimeout(timeoutSec));
    auto lastOutput = std::chrono::steady_clock::now();
    size_t outputSeen = 0;
    bool stalled = false;
    bool tooLarge = false;
    bool flooded = false;

    const auto receive =
        [&](const char* data, size_t len) -> bool {
            if (abortCheck_ && abortCheck_()) return false;
            if (len > maxReplyBytes_ - rawBytes.size()) {
                tooLarge = true;
                return false;
            }
            rawBytes.append(data, len);
            if (rawBytes.size() - len < 64 && startsWithHtml(rawBytes)) return false;
            const bool more = parser.feed(data, len);
            if (maxToolCalls_ > 0 && parser.toolCallCount() > maxToolCalls_) {
                flooded = true;
                return false;
            }
            const auto now = std::chrono::steady_clock::now();
            if (parser.progressCount() != outputSeen) {
                outputSeen = parser.progressCount();
                lastOutput = now;
            } else if (more && now - lastOutput >= patience) {
                stalled = true;
                return false;
            }
            return more;
        };
    const std::string url = displayUrl() + "/chat/completions";
    const auto cancelled = [&](const std::string& message) {
        auto usage = parser.reportedUsage();
        // A later event could have raised the count. Keep only the known minimum.
        if (!parser.done()) usage.markIncomplete();
        return CancelledChatStream(message, url, usage);
    };
    HttpResponse response;
    try {
        response = http_.postStreaming(
            "/chat/completions", body.dump(-1, ' ', false, json::error_handler_t::replace),
            receive, {}, silenceSec > 0 ? (std::min)(silenceSec, effectiveTimeout(timeoutSec)) : timeoutSec);
    } catch (const HttpCancelledBeforeSend&) {
        throw;
    } catch (const HttpCancelledError& e) {
        throw cancelled(e.what());
    }
    if (abortCheck_ && abortCheck_() && !parser.done()) {
        throw cancelled("Stream stopped: the request was cancelled.");
    }
    rejectWebPage(response, rawBytes, url);
    if (stalled) {
        throw HttpError("POST " + url + " streaming failed: the model server sent no new output for " +
                            std::to_string(patience.count()) +
                            "s (only keep-alive lines or empty events), so the reply was given up "
                            "on. Check that the model server is still running and not stuck, then "
                            "send the message again.",
                        url, 0, "", false, "", TransportFailure::Timeout);
    }
    if (flooded) {
        throw ToolCallFlood("POST " + url + " streaming stopped: the reply began more than " +
                                std::to_string(maxToolCalls_) +
                                " tool calls, so the rest was not read and none of them ran. The model "
                                "is repeating itself; the same request is sent again with that said.",
                            maxToolCalls_);
    }
    if (tooLarge) {
        throw HttpError("POST " + url + " streaming stopped: the reply is larger than the " +
                            std::to_string(maxReplyBytes_) +
                            "-byte limit for one reply, so the rest was not read. Check that the "
                            "model server is not repeating itself; if replies this large are "
                            "expected, raise the limit with LemonadeClient::setMaxReplyBytes.",
                        url);
    }
    parser.finish();

    if (parser.hasError()) {
        const json& event = parser.errorEvent();
        // A provider's refusal comes as HTTP 200 with its status inside the event: keep it.
        if (const json* err = findObject(event, "error")) {
            const auto field = err->find("status_code");
            const long long status = field != err->end() && field->is_number_integer() ? field->get<long long>() : 0;
            if (status >= 400 && status < 500) {
                throw HttpError(describeServerError(event), url, static_cast<int>(status), event.dump());
            }
        }
        checkGeneratedToolCall(event, &parser);
        throwServerError(event, /*chat=*/true);
    }
    const auto incomplete = [&](const std::string& problem) {
        auto usage = parser.reportedUsage();
        // A running count may precede more output. A finish reason can
        // establish the final count even if the [DONE] marker was lost.
        if (!parser.finished()) usage.markIncomplete();
        return IncompleteChatStream("POST " + url + " streaming failed: " + problem, url, usage);
    };
    if (parser.malformedEventCount() > 0) {
        throw incomplete(std::to_string(parser.malformedEventCount()) +
                         " streamed event(s) were not valid chat-completion JSON, so some content was lost. "
                         "Check that the server speaks the OpenAI streaming format.");
    }

    // A server that ignored "stream": true may answer with a plain JSON body.
    if (!parser.hasTokens() && !parser.hasToolCalls() && !rawBytes.empty()) {
        throwIfErrorBody(rawBytes, /*chat=*/true);
    }

    // Only a completed stream yields complete argument strings. A connection
    // dropped mid-tool_call can leave arguments that still parse (a balanced
    // brace lands by luck) but mean something else entirely — executing that
    // is worse than failing. Deliberately fires for the tool-less overload
    // too: a truncated stream is a failed request whoever asked for it.
    if (parser.hasToolCalls() && !parser.done()) {
        throw incomplete("the stream ended before [DONE] while assembling "
                         "tool_calls. No calls were run. Check the server connection and retry.");
    }
    // A proxy whose upstream died can still end the response cleanly.
    if ((parser.hasTokens() || parser.hasReasoning()) && !parser.finished()) {
        throw incomplete("the reply ended with no finish_reason and no [DONE], "
                         "so the rest of it never arrived. Check the log of the model server, or of any "
                         "proxy in front of it, then send the message again.");
    }
    invalidToolList = parser.invalidToolList();
    outToolCalls = parser.toolCalls();
    return rawBytes;
}

} // namespace gaia
