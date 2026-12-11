// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/lemonade_client.h"
#include "gaia/json_utils.h"

#include <algorithm>
#include <chrono>
#include <iostream>
#include <sstream>
#include <stdexcept>

#include "gaia/local_only.h"
#include "gaia/sse_parser.h"
#include "gaia/types.h" // getEnvVar
#include "text_util.h"

namespace gaia {

namespace {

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

// Lemonade answers some failures with HTTP 200 and an {"error":..} body.
void throwIfErrorBody(const std::string& body) {
    json parsed;
    try {
        parsed = parseBoundedJson(body);
    } catch (const json::parse_error&) {
        return; // not a JSON body -- the caller handles the raw text
    }
    if (parsed.is_object() && parsed.contains("error") && !parsed["error"].is_null()) {
        throw std::runtime_error(describeServerError(parsed));
    }
}

// The read timeout a request gets: HttpClient takes 0 or less as its own default.
int effectiveTimeout(int timeoutSec) {
    return timeoutSec > 0 ? timeoutSec : HttpClientConfig{}.timeoutSec;
}

} // namespace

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
        url = getEnvVar("LEMONADE_BASE_URL");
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
    hasApiKey_ = false;
    http_.setUrlSignIn(key.empty() || header.empty());
    if (key.empty()) return;
    auto [name, value] = apiKeyHeaderFor(key, header);
    http_.setDefaultHeader(name, value);
    apiKeyHeaderName_ = name;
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
const json* loadedModel(const json& health, const std::string& model) {
    if (model.empty() || !health.is_object()) return nullptr;
    const auto loaded = health.find("all_models_loaded");
    if (loaded == health.end() || !loaded->is_array()) return nullptr;
    for (const auto& entry : *loaded) {
        if (entry.is_object() && entry.value("model_name", "") == model) return &entry;
    }
    return nullptr;
}

// A model name as Python's _model_ids_match compares it: trimmed, lower case, and
// without the "user." prefix /load accepts but /models leaves out.
std::string sameModelKey(const std::string& name) {
    std::string key = detail::lowerAscii(detail::trimAllSpace(name));
    if (detail::startsWith(key, "user.")) key.erase(0, 5);
    return key;
}

}  // namespace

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
        // llama.cpp serves one request at a time unless told otherwise.
        if (cap.slots <= 0 && cap.recipe == "llamacpp") cap.slots = 1;
        if (cap.slots <= 0) cap.unknown = "the server reports no slot count for " + modelId;
    } catch (const std::exception& e) {
        cap.slots = 0;
        cap.unknown = std::string("the model server did not say: ") + e.what();
    }
    return cap;
}

LemonadeStatus LemonadeClient::getStatus() {
    LemonadeStatus status;
    status.url = displayUrl();

    try {
        LemonadeHealth health = healthCheck();
        status.running     = health.running;
        status.healthData  = health.raw;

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

void LemonadeClient::unloadModel() {
    httpPost("/unload", "{}", 30);
    model_.clear();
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
    const std::string wanted = sameModelKey(modelId);
    for (const auto& entry : *loaded) {
        const auto name = entry.is_object() ? entry.find("model_name") : entry.end();
        if (name != entry.end() && name->is_string() && sameModelKey(name->get<std::string>()) == wanted) return true;
    }
    return false;
}

json LemonadeClient::getStats() {
    std::string body = httpGet("/stats", 10);
    return parseBoundedJson(body);
}

json LemonadeClient::getSystemInfo(bool verbose) {
    std::string path = "/system-info";
    if (verbose) path += "?verbose=true";
    std::string body = httpGet(path, 10);
    return parseBoundedJson(body);
}

json LemonadeClient::setParams(const json& params) {
    std::string body = httpPost("/params", params.dump(), 30);
    return parseBoundedJson(body);
}

json LemonadeClient::pullModel(const std::string& modelName, const std::string& checkpoint,
                               const std::string& recipe, int timeoutSec) {
    if (modelName.empty()) throw std::invalid_argument("pullModel: no model named");
    const bool registers = !checkpoint.empty() || !recipe.empty();
    if (registers && modelName.rfind("user.", 0) != 0) {
        throw std::invalid_argument(
            "A checkpoint or recipe registers a new model, so its name must start with 'user.' "
            "(got '" + modelName + "'). To download a built-in model, pass its name alone.");
    }
    json body = {{"model_name", modelName}};
    if (!checkpoint.empty()) body["checkpoint"] = checkpoint;
    if (!recipe.empty()) body["recipe"] = recipe;
    const std::string raw = httpPost("/pull", body.dump(), timeoutSec);
    throwIfErrorBody(raw);
    try {
        return parseBoundedJson(raw);
    } catch (const json::parse_error&) {
        return json{{"status", "success"}, {"raw", raw}};
    }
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
    json payload = {{"model_name", modelName}};
    if (ctxSize > 0) {
        payload["ctx_size"] = ctxSize;
    }

    if (debug_) {
        std::cerr << "[Lemonade] Loading model: " << modelName
                  << " ctx_size=" << ctxSize << std::endl;
    }

    std::string body = httpPost("/load", payload.dump(), timeoutSec);
    json result = parseBoundedJson(body);
    model_ = modelName; // store on success
    return result;
}

void LemonadeClient::ensureModelLoaded(const std::string& modelName, int ctxSize) {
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

    if (const json* entry = h.running ? loadedModel(h.raw, effectiveModel) : nullptr) {
        // A cloud model has no local window to size, so its ctx_size never matches.
        loadedRecipe_ = entry->value("recipe", "");
        recipeModel_ = effectiveModel;
        const bool cloud = loadedRecipe_ == "cloud";
        const int loadedCtx = loadedContextSize(*entry);
        // A larger loaded window serves the request; reloading would evict another client's model.
        // The user's own server keeps whatever window its owner loaded the model at.
        if (cloud || effectiveCtx == 0 || loadedCtx >= effectiveCtx || usersServer_) {
            if (debug_) {
                std::cerr << "[Lemonade] Model already loaded: " << effectiveModel
                          << " ctx=" << loadedCtx << std::endl;
            }
            return;
        }
    }

    loadModel(effectiveModel, effectiveCtx);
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
    std::string responseBody =
        http_.postWithLimits("/chat/completions",
                             requestBody.dump(-1, ' ', false, json::error_handler_t::replace), limits, {},
                             timeoutSec)
            .body;

    // Lemonade returns HTTP 200 even for server-side errors -- check the body
    // before returning so all callers get a proper exception instead of a
    // malformed response.
    throwIfErrorBody(responseBody);

    return responseBody;
}

// ---------------------------------------------------------------------------
// Streaming inference
// ---------------------------------------------------------------------------

void LemonadeClient::httpPostStreaming(const std::string& path, const std::string& body,
                                       std::function<bool(const char*, size_t)> receiver,
                                       int timeoutSec) {
    http_.postStreaming(
        path, body,
        [&receiver](const char* data, size_t len) { return receiver(data, len); },
        {}, timeoutSec);
}

std::string LemonadeClient::chatCompletionsStreaming(const json& requestBody,
                                                      StreamCallback onToken,
                                                      int timeoutSec) {
    std::vector<ToolCall> ignored;
    return chatCompletionsStreaming(requestBody, std::move(onToken), ignored, timeoutSec);
}

std::string LemonadeClient::chatCompletionsStreaming(const json& requestBody,
                                                      StreamCallback onToken,
                                                      std::vector<ToolCall>& outToolCalls,
                                                      int timeoutSec) {
    outToolCalls.clear();
    refuseCloudUnderLocalOnly(requestBody);

    json body = requestBody;
    body["stream"] = true;
    // Without this a streamed reply carries no token counts at all.
    if (!body.contains("stream_options")) body["stream_options"] = {{"include_usage", true}};

    SseParser parser(onToken);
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

    httpPostStreaming(
        "/chat/completions",
        body.dump(-1, ' ', false, json::error_handler_t::replace),
        [&](const char* data, size_t len) -> bool {
            if (abortCheck_ && abortCheck_()) return false;
            if (len > maxReplyBytes_ - rawBytes.size()) {
                tooLarge = true;
                return false;
            }
            rawBytes.append(data, len);
            const bool more = parser.feed(data, len);
            const auto now = std::chrono::steady_clock::now();
            if (parser.progressCount() != outputSeen) {
                outputSeen = parser.progressCount();
                lastOutput = now;
            } else if (more && now - lastOutput >= patience) {
                stalled = true;
                return false;
            }
            return more;
        },
        timeoutSec
    );

    if (abortCheck_ && abortCheck_() && !parser.done()) {
        throw std::runtime_error("Stream stopped: the request was cancelled.");
    }
    const std::string url = displayUrl() + "/chat/completions";
    if (stalled) {
        throw HttpError("POST " + url + " streaming failed: the model server sent no new output for " +
                            std::to_string(patience.count()) +
                            "s (only keep-alive lines or empty events), so the reply was given up "
                            "on. Check that the model server is still running and not stuck, then "
                            "send the message again.",
                        url);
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
        throw std::runtime_error(describeServerError(parser.errorEvent()));
    }
    if (parser.malformedEventCount() > 0) {
        throw std::runtime_error(
            std::to_string(parser.malformedEventCount()) +
            " streamed event(s) from " + displayUrl() +
            "/chat/completions were not valid chat-completion JSON, so part of the "
            "response was lost. First bad event: " + parser.firstMalformedEvent() +
            "\n  Check that the server speaks the OpenAI streaming format, or "
            "disable streaming (AgentConfig::streaming = false).");
    }

    // A server that ignored "stream": true may answer with a plain JSON body.
    if (!parser.hasTokens() && !parser.hasToolCalls() && !rawBytes.empty()) {
        throwIfErrorBody(rawBytes);
    }

    // Only a completed stream yields complete argument strings. A connection
    // dropped mid-tool_call can leave arguments that still parse (a balanced
    // brace lands by luck) but mean something else entirely — executing that
    // is worse than failing. Deliberately fires for the tool-less overload
    // too: a truncated stream is a failed request whoever asked for it.
    if (parser.hasToolCalls() && !parser.done()) {
        throw std::runtime_error(
            "Stream ended before [DONE] while assembling tool_calls — the "
            "arguments are incomplete and must not be executed. Check the "
            "server connection and retry.");
    }
    outToolCalls = parser.toolCalls();
    return rawBytes;
}

} // namespace gaia
