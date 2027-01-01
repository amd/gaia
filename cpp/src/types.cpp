// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/types.h"
#include "gaia/http_client.h"

#include "gaia/model_registry.h"
#include "gaia/json_utils.h"
#include "gaia/run_budget.h"
#include "text_util.h"
#include "settings.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <fstream>
#include <iterator>
#include <limits>
#include <stdexcept>

namespace gaia {

// ---- MIME Detection ----

std::string detectImageMimeType(const std::uint8_t* data, std::size_t size) {
    // Buffers < 12 bytes cannot be safely probed for WebP (offset 8–11).
    // Returning "image/png" for null/short buffers is the AC-15e contract:
    // test fixtures call this function directly with 1/5/11-byte header stubs
    // and assert the safe fallback. In practice, Image::fromBytes already rejects
    // empty byte vectors before calling this, and Image::fromFile reads the full
    // file first — so neither factory can produce a mislabeled Image via this
    // path. Full-sized buffers (>= 12 bytes) with unrecognized magic return ""
    // so callers throw with a clear message.
    if (data == nullptr || size < 12) {
        return "image/png";
    }
    // PNG: 89 50 4E 47 0D 0A 1A 0A
    if (data[0] == 0x89 && data[1] == 0x50 && data[2] == 0x4E && data[3] == 0x47 &&
        data[4] == 0x0D && data[5] == 0x0A && data[6] == 0x1A && data[7] == 0x0A) {
        return "image/png";
    }
    // JPEG: FF D8 FF
    if (data[0] == 0xFF && data[1] == 0xD8 && data[2] == 0xFF) {
        return "image/jpeg";
    }
    // GIF87a / GIF89a
    if (data[0] == 'G' && data[1] == 'I' && data[2] == 'F' && data[3] == '8' &&
        (data[4] == '7' || data[4] == '9') && data[5] == 'a') {
        return "image/gif";
    }
    // WebP: "RIFF" ???? "WEBP"
    if (data[0] == 'R' && data[1] == 'I' && data[2] == 'F' && data[3] == 'F' &&
        data[8] == 'W' && data[9] == 'E' && data[10] == 'B' && data[11] == 'P') {
        return "image/webp";
    }
    // BMP: "BM"
    // Note: "BM" is a 2-byte signature with false-positive potential (any data starting "BM...").
    // Acceptable here because Image::fromBytes enforces an explicit whitelist and callers supply real image files.
    if (data[0] == 'B' && data[1] == 'M') {
        return "image/bmp";
    }
    // Unrecognized magic bytes on a full-sized buffer — return empty string.
    // Callers must either supply an explicit mimeType or reject the input.
    return {};
}

// ---- ContentPart ----

json ContentPart::toJson() const {
    json j;
    if (kind == Kind::TEXT) {
        j["type"] = "text";
        j["text"] = text;
    } else {
        j["type"] = "image_url";
        j["image_url"] = {{"url", imageUrl}};
    }
    return j;
}

ContentPart ContentPart::makeText(std::string t) {
    ContentPart p;
    p.kind = Kind::TEXT;
    p.text = std::move(t);
    return p;
}

ContentPart ContentPart::makeImageUrl(std::string url) {
    ContentPart p;
    p.kind = Kind::IMAGE_URL;
    p.imageUrl = std::move(url);
    return p;
}

// ---- ToolCall ----

json ToolCall::parsedArgs() const {
    const auto firstNonWs = arguments.find_first_not_of(" \t\n\r");
    if (firstNonWs == std::string::npos) {
        return json::object(); // zero-argument function
    }
    json parsed;
    try {
        parsed = parseBoundedJson(arguments);
    } catch (const json::parse_error& e) {
        throw std::runtime_error(
            "Model returned tool call '" + name + "' (id " + id +
            ") with arguments that are not valid JSON: " + e.what() +
            "\n  Raw arguments: " + arguments.substr(0, 400) +
            "\n  Send the call again with the arguments as one complete JSON object.");
    }
    if (!parsed.is_object()) {
        throw std::runtime_error(
            "Model returned tool call '" + name + "' (id " + id +
            ") whose arguments decoded to a JSON " + std::string(parsed.type_name()) +
            ", not an object.\n  Raw arguments: " + arguments.substr(0, 400));
    }
    return parsed;
}

json ToolCall::toJson() const {
    return json{{"id", id},
                {"type", "function"},
                {"function", {{"name", name}, {"arguments", arguments}}}};
}

ToolCall ToolCall::fromJson(const json& j) {
    if (!j.is_object()) {
        throw std::runtime_error(
            "Malformed tool_calls entry: expected a JSON object, got " +
            std::string(j.type_name()) + ".");
    }
    ToolCall tc;
    if (j.contains("id") && j["id"].is_string()) {
        tc.id = j["id"].get<std::string>();
    }
    if (tc.id.empty()) {
        throw std::runtime_error(
            "Malformed tool_calls entry: missing a non-empty string 'id'. Without "
            "it the role=tool reply cannot be correlated back to the call.\n"
            "  Entry: " + j.dump().substr(0, 400));
    }
    if (!j.contains("function") || !j["function"].is_object()) {
        throw std::runtime_error(
            "Malformed tool_calls entry (id " + tc.id +
            "): missing the 'function' object.\n  Entry: " + j.dump().substr(0, 400));
    }
    const auto& fn = j["function"];
    if (fn.contains("name") && fn["name"].is_string()) {
        tc.name = fn["name"].get<std::string>();
    }
    if (tc.name.empty()) {
        throw std::runtime_error(
            "Malformed tool_calls entry (id " + tc.id +
            "): 'function.name' is missing or empty, so there is no tool to "
            "execute.\n  Entry: " + j.dump().substr(0, 400));
    }
    if (fn.contains("arguments") && fn["arguments"].is_string()) {
        tc.arguments = fn["arguments"].get<std::string>();
    } else if (fn.contains("arguments") && !fn["arguments"].is_null()) {
        // Some servers encode an empty argument map as []. Keep other types for parsedArgs() to refuse.
        const auto& args = fn["arguments"];
        tc.arguments = args.is_array() && args.empty() ? "{}" : args.dump();
    }
    return tc;
}

// ---- Message ----

json Message::toJson() const {
    json j;
    // A tool result with no call id answers a tool call the model wrote as
    // text. Strict servers reject role=tool without tool_call_id.
    if (role == MessageRole::TOOL && !toolCallId.has_value()) {
        j["role"] = "user";
        j["content"] = "[Result from " + name.value_or("tool") + "]: " + content;
        return j;
    }
    j["role"] = roleToString(role);
    if (parts.has_value()) {
        json arr = json::array();
        for (const auto& p : *parts) {
            arr.push_back(p.toJson());
        }
        j["content"] = arr;
    } else if (role == MessageRole::ASSISTANT && !toolCalls.empty() && content.empty()) {
        // OpenAI assistant turns carrying only tool_calls send content as null.
        j["content"] = nullptr;
    } else {
        j["content"] = content;
    }
    if (name.has_value()) j["name"] = name.value();
    if (toolCallId.has_value()) j["tool_call_id"] = toolCallId.value();
    if (role == MessageRole::ASSISTANT && reasoning.has_value() && !reasoning->empty()) {
        j[reasoningField.empty() ? std::string("reasoning_content") : reasoningField] = *reasoning;
    }
    // tool_calls belong to assistant turns only — emitting them on a tool or
    // user message produces a body OpenAI-compatible servers reject.
    if (role == MessageRole::ASSISTANT && !toolCalls.empty()) {
        json arr = json::array();
        for (const auto& tc : toolCalls) {
            arr.push_back(tc.toJson());
        }
        j["tool_calls"] = arr;
    }
    return j;
}

Message Message::fromUser(const std::string& text, const std::vector<Image>& images) {
    Message m;
    m.role = MessageRole::USER;
    if (images.empty()) {
        m.content = text;
        return m;
    }
    std::vector<ContentPart> ps;
    ps.reserve(images.size() + (text.empty() ? 0 : 1));
    if (!text.empty()) {
        ps.push_back(ContentPart::makeText(text));
    }
    for (const auto& img : images) {
        ps.push_back(img.toContentPart());
    }
    m.content = text; // retained for callers that read .content; JSON uses parts
    m.parts = std::move(ps);
    return m;
}

// ---- Response / tool-call protocol selection ----

ResponseMode responseModeFromString(const std::string& s) {
    if (s == "planning")       return ResponseMode::Planning;
    if (s == "conversational") return ResponseMode::Conversational;
    throw std::invalid_argument(
        "responseMode must be \"planning\" or \"conversational\", got \"" + s + "\"");
}

NativeToolCalls nativeToolCallsFromString(const std::string& s) {
    if (s == "auto")   return NativeToolCalls::Auto;
    if (s == "always") return NativeToolCalls::Always;
    if (s == "never")  return NativeToolCalls::Never;
    throw std::invalid_argument(
        "nativeToolCalls must be \"auto\", \"always\" or \"never\", got \"" + s + "\"");
}

bool AgentConfig::useNativeToolCalls() const {
    switch (nativeToolCalls) {
        case NativeToolCalls::Always: return true;
        case NativeToolCalls::Never:  return false;
        case NativeToolCalls::Auto:   return isToolCallingModel(modelId);
    }
    return false;
}

bool AgentConfig::compactFeatures() const {
    if (featureTier == "compact") return true;
    if (featureTier == "full") return false;
    return isCompactModel(modelId);
}

int localMaxOutputTokens(int contextSize) {
    const int window = std::max(contextSize, 0);
    return std::max(std::min(8192, window / 2), std::min(32768, window / 4));
}

int AgentConfig::budgetWindow() const {
    // A window below reloadBelowWindow is reloaded at contextSize before the first request.
    return usersServer && loadedContextSize > 0 && loadedContextSize >= reloadBelowWindow ? loadedContextSize : contextSize;
}

int AgentConfig::servedWindow() const {
    return usersServer ? budgetWindow() : std::max(contextSize, loadedContextSize);
}

bool AgentConfig::shortPrompt() const {
    return promptSize == "short" || (promptSize == "auto" && (compactFeatures() || budgetWindow() < kFullPromptWindow));
}

int AgentConfig::replyTokenLimit() const {
    // A compact model's real replies stay under ~2K tokens; a longer one is a runaway
    // repetition that would otherwise run for many minutes.
    constexpr int kCompactReplyTokens = 4096;
    const int limit = std::min(maxTokens, servedWindow() / 2);
    return std::max(1, compactFeatures() ? std::min(limit, kCompactReplyTokens) : limit);
}

int AgentConfig::toolResultCharLimit() const {
    // About 3 characters a token: one output may take a sixth of the window.
    return std::max(1000, std::min(maxToolResultChars, budgetWindow() / 2));
}

bool validReasoningEffort(const std::string& effort) {
    if (effort.empty()) return true;
    if (effort.size() > 32 || !std::islower(static_cast<unsigned char>(effort[0]))) return false;
    for (const char ch : effort) {
        const unsigned char c = static_cast<unsigned char>(ch);
        if (!std::islower(c) && !std::isdigit(c) && c != '-' && c != '_') return false;
    }
    return true;
}

void AgentConfig::validate() const {
    if (featureTier != "auto" && featureTier != "full" && featureTier != "compact")
        throw std::invalid_argument("featureTier must be \"auto\", \"full\" or \"compact\", got \"" +
                                    featureTier + "\"");
    if (promptSize != "auto" && promptSize != "full" && promptSize != "short")
        throw std::invalid_argument("promptSize must be \"auto\", \"full\" or \"short\", got \"" + promptSize + "\"");
    if (baseUrl.empty())
        throw std::invalid_argument("baseUrl must not be empty");
    if (modelId.empty())
        throw std::invalid_argument("modelId must not be empty");
    if (maxSteps <= 0)
        throw std::invalid_argument("maxSteps must be > 0");
    if (maxTokens <= 0)
        throw std::invalid_argument("maxTokens must be > 0");
    if (contextSize <= 0)
        throw std::invalid_argument("contextSize must be > 0");
    if (maxPlanIterations <= 0)
        throw std::invalid_argument("maxPlanIterations must be > 0");
    if (maxConsecutiveRepeats < 2)
        throw std::invalid_argument("maxConsecutiveRepeats must be >= 2");
    if (maxHistoryMessages < 0)
        throw std::invalid_argument("maxHistoryMessages must be >= 0 (0 = unlimited)");
    if (topP && !(*topP >= 0.0 && *topP <= 1.0))
        throw std::invalid_argument("topP must be in [0.0, 1.0]");
    if (temperature < 0.0 || temperature > 2.0)
        throw std::invalid_argument("temperature must be in [0.0, 2.0]");
    // "none" is deliberately rejected: it would declare tools, forbid their use,
    // AND suppress the prompt-JSON template, leaving the agent no way to call
    // anything. Set nativeToolCalls = "never" to turn native tool calling off.
    if (resendReasoningAcrossRequests && !resendReasoning)
        throw std::invalid_argument("Resending reasoning across requests requires within-turn reasoning");
    if (reasoningBudget < 0)
        throw std::invalid_argument("reasoningBudget must be >= 0 (0 = no budget)");
    if (timeLimitSec < 0)
        throw std::invalid_argument("timeLimitSec must be >= 0 (0 = no limit)");
    if (!validReasoningEffort(reasoningEffort))
        throw std::invalid_argument("reasoningEffort must be a word such as low or high, got \"" +
                                    reasoningEffort + "\"");
    if (llmRetries < 0)
        throw std::invalid_argument("llmRetries must be >= 0");
    if (maxToolResultChars < 1000)
        throw std::invalid_argument("maxToolResultChars must be >= 1000");
    RunBudget::validate(maxTurnTokens, maxTurnSeconds);
    if (!apiKeyHeader.empty()) (void)apiKeyHeaderFor("", apiKeyHeader);
    if (toolChoice != "auto" && toolChoice != "required")
        throw std::invalid_argument(
            "toolChoice must be \"auto\" or \"required\", got \"" + toolChoice +
            "\" (to disable native tool calling set nativeToolCalls = \"never\")");
}

// http(s)://localhost, 127.x.x.x or [::1] — where a local Lemonade listens.
bool isLoopbackUrl(const std::string& url) {
    // Match the HTTP transport's scheme and authority boundaries. Do not
    // accept an ambiguous authority or a prefix of a bracketed host.
    if (url.rfind("http://", 0) != 0 && url.rfind("https://", 0) != 0) return false;
    const size_t begin = url.find("://") + 3;
    const auto authority = url.substr(begin, url.find('/', begin) - begin);
    if (authority.empty() || authority.find_first_of("@?#") != std::string::npos) return false;
    const auto bracket = authority.find(']');
    const auto colon = authority.find(':', bracket == std::string::npos ? 0 : bracket + 1);
    if (colon != std::string::npos) {
        const auto port = authority.substr(colon + 1);
        if (port.empty() || port.size() > 5 || port.find_first_not_of("0123456789") != std::string::npos)
            return false;
        const int number = std::stoi(port);
        if (number == 0 || number > 65535) return false;
    }
    const auto host = authority.substr(0, colon);
    if (host == "[::1]" || host == "localhost") return true;
    if (host.empty() || host.back() == '.') return false;
    int octets = 0, first = -1;
    size_t i = 0;
    while (i < host.size()) {
        size_t digits = 0;
        int value = 0;
        while (i < host.size() && std::isdigit(static_cast<unsigned char>(host[i])) && digits < 3) {
            value = value * 10 + (host[i++] - '0');
            ++digits;
        }
        if (digits == 0 || value > 255 || (digits > 1 && host[i - digits] == '0')) return false;
        if (++octets == 1) first = value;
        if (i == host.size()) break;
        if (host[i++] != '.') return false;
    }
    return octets == 4 && first == 127;
}

namespace {
// "scheme://host:port" of an http(s) URL, case folded and the default port filled in;
// "" for anything else, and for a user@ part that would hide the real host.
std::string serverOf(std::string url) {
    const auto blank = [](unsigned char c) { return std::isspace(c) != 0; };
    url.erase(url.begin(), std::find_if_not(url.begin(), url.end(), blank));
    url.erase(std::find_if_not(url.rbegin(), url.rend(), blank).base(), url.end());
    const size_t sep = url.find("://");
    if (sep == std::string::npos) return "";
    std::string scheme = url.substr(0, sep);
    scheme = detail::lowerAscii(std::move(scheme));
    if (scheme != "http" && scheme != "https") return "";
    std::string authority = url.substr(sep + 3);
    authority = authority.substr(0, authority.find_first_of("/?#"));
    if (authority.empty() || authority.find('@') != std::string::npos) return "";
    std::string host, port;
    if (authority[0] == '[') {
        const size_t close = authority.find(']');
        if (close == std::string::npos) return "";
        host = authority.substr(0, close + 1);
        const std::string rest = authority.substr(close + 1);
        if (!rest.empty() && rest[0] != ':') return "";
        if (!rest.empty()) port = rest.substr(1);
    } else {
        const size_t colon = authority.find(':');
        host = authority.substr(0, colon);
        if (colon != std::string::npos) port = authority.substr(colon + 1);
    }
    if (host.empty() || host == "[]") return "";
    host = detail::lowerAscii(std::move(host));
    if (port.empty()) port = scheme == "https" ? "443" : "80";
    if (port.size() > 5 || !std::all_of(port.begin(), port.end(), [](unsigned char c) { return std::isdigit(c); }))
        return "";
    port = std::to_string(std::stoi(port));
    return scheme + "://" + host + ":" + port;
}
}  // namespace

bool lemonadeKeyGoesTo(const std::string& url) {
    if (isLoopbackUrl(url)) return true;
    const std::string named = serverOf(gaia::setting(gaia::Setting::LemonadeBaseUrl));
    return !named.empty() && named == serverOf(url);
}

std::string resolveApiKey(const AgentConfig& config) {
    if (!config.apiKey.empty()) return config.apiKey;
    if (!config.apiKeyEnv.empty()) {
        std::string key = getEnvVar(config.apiKeyEnv.c_str());
        if (key.empty()) {
            throw std::invalid_argument(
                "API key variable " + config.apiKeyEnv +
                " is not set. Export it with the key for " + redactUrlCredentials(config.baseUrl) +
                ", or remove apiKeyEnv for a server without a key.");
        }
        return key;
    }
    std::string key = gaia::setting(gaia::Setting::ApiKey);
    if (key.empty() && lemonadeKeyGoesTo(config.baseUrl)) key = gaia::setting(gaia::Setting::LemonadeApiKey);
    return key;
}

namespace {
std::string wrongType(const json& j, const char* key, const char* expected) {
    return std::string("config \"") + key + "\" must be " + expected + ", got " +
           j.at(key).dump(-1, ' ', false, json::error_handler_t::replace).substr(0, 200);
}

// A whole number that fits an int: 2.5, true and "3" would otherwise be converted or refused unnamed.
void requireInt(const json& j, const char* key) {
    if (!j.contains(key)) return;
    const json& v = j.at(key);
    const bool fits = v.is_number_unsigned()
                          ? v.get<unsigned long long>() <= static_cast<unsigned long long>((std::numeric_limits<int>::max)())
                          : v.is_number_integer() && v.get<long long>() >= (std::numeric_limits<int>::min)() &&
                                v.get<long long>() <= (std::numeric_limits<int>::max)();
    if (!fits) throw std::invalid_argument(wrongType(j, key, "a whole number"));
}
}  // namespace
bool validApiKeyHeader(const std::string& name) {
    if (name.empty()) return false;
    static const std::string kSymbols = "!#$%&'*+-.^_`|~";
    std::string lower;
    for (const unsigned char ch : name) {
        if (!std::isalnum(ch) && kSymbols.find(static_cast<char>(ch)) == std::string::npos) return false;
        lower.push_back(static_cast<char>(std::tolower(ch)));
    }
    for (const char* framing : {"content-type", "content-length", "content-encoding", "transfer-encoding",
                                "host", "connection", "accept", "accept-encoding", "te", "upgrade"}) {
        if (lower == framing) return false;
    }
    return true;
}

std::pair<std::string, std::string> apiKeyHeaderFor(const std::string& key, const std::string& headerName) {
    if (headerName.empty()) return {"Authorization", "Bearer " + key};
    if (!validApiKeyHeader(headerName)) {
        throw std::invalid_argument("apiKeyHeader must be an HTTP header name such as api-key, got \"" +
                                    headerName + "\"");
    }
    return {headerName, key};
}

AgentConfig AgentConfig::fromJson(const json& j) {
    for (const char* key : {"llmRetries", "maxToolResultChars", "maxPlanIterations", "maxConsecutiveRepeats",
                            "maxHistoryMessages", "maxSteps", "contextSize", "maxTokens"}) {
        requireInt(j, key);
    }
    for (const char* key : {"cardSampling", "stepBudgetNotices", "debug", "showPrompts", "streaming", "silentMode",
                            "structuredEvents"}) {
        if (j.contains(key) && !j.at(key).is_boolean()) throw std::invalid_argument(wrongType(j, key, "true or false"));
    }
    for (const char* key : {"baseUrl", "modelId", "reasoningEffort", "apiKeyEnv", "featureTier", "responseMode",
                            "nativeToolCalls"}) {
        if (j.contains(key) && !j.at(key).is_string()) throw std::invalid_argument(wrongType(j, key, "a string"));
    }
    if (j.contains("temperature") && !j.at("temperature").is_number()) {
        throw std::invalid_argument(wrongType(j, "temperature", "a number"));
    }
    if (j.contains("promptSize") && !j.at("promptSize").is_string()) {
        throw std::invalid_argument(wrongType(j, "promptSize", "\"auto\", \"full\" or \"short\""));
    }
    if (j.contains("toolChoice") && !j.at("toolChoice").is_string()) {
        throw std::invalid_argument(wrongType(j, "toolChoice", "\"auto\" or \"required\""));
    }
    AgentConfig c;
    if (j.contains("topP")) {
        if (!j.at("topP").is_number()) throw std::invalid_argument(wrongType(j, "topP", "a number"));
        c.topP = j.at("topP").get<double>();
    }
    c.baseUrl               = j.value("baseUrl",               c.baseUrl);
    c.modelId               = j.value("modelId",               c.modelId);
    c.maxSteps              = j.value("maxSteps",              c.maxSteps);
    c.maxPlanIterations     = j.value("maxPlanIterations",     c.maxPlanIterations);
    c.maxConsecutiveRepeats = j.value("maxConsecutiveRepeats", c.maxConsecutiveRepeats);
    c.maxHistoryMessages    = j.value("maxHistoryMessages",    c.maxHistoryMessages);
    c.contextSize           = j.value("contextSize",           c.contextSize);
    c.maxTokens             = j.value("maxTokens",             c.maxTokens);
    c.debug                 = j.value("debug",                 c.debug);
    c.showPrompts           = j.value("showPrompts",           c.showPrompts);
    c.streaming             = j.value("streaming",             c.streaming);
    c.silentMode            = j.value("silentMode",            c.silentMode);
    c.structuredEvents      = j.value("structuredEvents",      c.structuredEvents);
    c.temperature           = j.value("temperature",           c.temperature);
    c.cardSampling          = j.value("cardSampling",          c.cardSampling);
    c.reasoningBudget       = j.value("reasoningBudget",       c.reasoningBudget);
    c.timeLimitSec          = j.value("timeLimitSec",          c.timeLimitSec);
    c.finalCheck            = j.value("finalCheck",            c.finalCheck);
    c.resendReasoning       = j.value("resendReasoning",       c.resendReasoning);
    c.headless              = j.value("headless",              c.headless);
    c.reasoningEffort       = j.value("reasoningEffort",       c.reasoningEffort);
    c.toolChoice            = j.value("toolChoice",            c.toolChoice);
    for (const auto& [key, field] : {std::pair<const char*, std::string*>{"skillSet", &c.skillSet},
                                     {"skillManifest", &c.skillManifest}}) {
        if (!j.contains(key)) continue;
        if (!j.at(key).is_string()) throw std::invalid_argument(wrongType(j, key, "a string"));
        *field = j.at(key).get<std::string>();
    }
    for (const auto& [key, field] :
         {std::pair<const char*, std::vector<std::string>*>{"disallowedTools", &c.disallowedTools},
          {"allowedTools", &c.allowedTools}}) {
        if (!j.contains(key)) continue;
        const json& tools = j.at(key);
        const bool ok = tools.is_array() && std::all_of(tools.begin(), tools.end(), [](const json& t) {
            return t.is_string() && t.get<std::string>().find_first_not_of(" \t\r\n") != std::string::npos;
        });
        if (!ok) {
            throw std::invalid_argument(
                std::string("config \"") + key + "\" must be a list of tool names or globs, such as "
                "[\"web_*\", \"bash_execute\"], got " +
                tools.dump(-1, ' ', false, json::error_handler_t::replace).substr(0, 200));
        }
        *field = tools.get<std::vector<std::string>>();
    }
    c.apiKeyEnv             = j.value("apiKeyEnv",             c.apiKeyEnv);
    c.apiKeyHeader          = j.value("apiKeyHeader",          c.apiKeyHeader);
    c.llmRetries            = j.value("llmRetries",            c.llmRetries);
    c.maxToolResultChars    = j.value("maxToolResultChars",    c.maxToolResultChars);
    c.stepBudgetNotices     = j.value("stepBudgetNotices",     c.stepBudgetNotices);
    c.featureTier           = j.value("featureTier",           c.featureTier);
    c.promptSize            = j.value("promptSize",            c.promptSize);
    if (j.contains("maxTurnTokens")) {
        const json& v = j.at("maxTurnTokens");
        // A whole number only: 0.9 would read as 0, which means no limit.
        const bool tooBig = v.is_number_unsigned() &&
                            v.get<unsigned long long>() >
                                static_cast<unsigned long long>((std::numeric_limits<long long>::max)());
        if (!v.is_number_integer() || tooBig) {
            throw std::invalid_argument(wrongType(j, "maxTurnTokens", "a whole number of tokens (0 = no limit)"));
        }
        c.maxTurnTokens = v.get<long long>();
    }
    if (j.contains("maxTurnSeconds")) {
        const json& v = j.at("maxTurnSeconds");
        if (!v.is_number()) {
            throw std::invalid_argument(wrongType(j, "maxTurnSeconds", "a number of seconds (0 = no limit)"));
        }
        c.maxTurnSeconds = v.get<double>();
    }
    if (j.contains("apiKey")) {
        throw std::invalid_argument(
            "config must not carry an API key: name its environment variable in "
            "\"apiKeyEnv\" instead, so the secret never lands in a config file");
    }
    if (j.contains("responseMode")) {
        c.responseMode = responseModeFromString(j.at("responseMode").get<std::string>());
    }
    if (j.contains("nativeToolCalls")) {
        c.nativeToolCalls =
            nativeToolCallsFromString(j.at("nativeToolCalls").get<std::string>());
    }
    c.validate();
    return c;
}

AgentConfig AgentConfig::fromJsonFile(const std::string& path) {
    std::ifstream file(path);
    if (!file.is_open()) {
        throw std::runtime_error("Cannot open config file: " + path);
    }
    json j;
    try {
        j = parseConfigJson(std::string((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>()));
    } catch (const std::runtime_error& e) {
        throw std::runtime_error(
            std::string("Failed to parse config file '") + path + "': " + e.what());
    }
    return fromJson(j);
}

json AgentConfig::toJson() const {
    json out = {
        {"baseUrl",               baseUrl},
        {"modelId",               modelId},
        {"maxSteps",              maxSteps},
        {"maxPlanIterations",     maxPlanIterations},
        {"maxConsecutiveRepeats", maxConsecutiveRepeats},
        {"maxHistoryMessages",    maxHistoryMessages},
        {"contextSize",           contextSize},
        {"maxTokens",             maxTokens},
        {"debug",                 debug},
        {"showPrompts",           showPrompts},
        {"streaming",             streaming},
        {"silentMode",            silentMode},
        {"structuredEvents",      structuredEvents},
        {"temperature",           temperature},
        {"cardSampling",          cardSampling},
        {"reasoningBudget",       reasoningBudget},
        {"timeLimitSec",          timeLimitSec},
        {"finalCheck",            finalCheck},
        {"resendReasoning",       resendReasoning},
        {"headless",              headless},
        {"reasoningEffort",       reasoningEffort},
        {"responseMode",          responseModeToString(responseMode)},
        {"nativeToolCalls",       nativeToolCallsToString(nativeToolCalls)},
        {"toolChoice",            toolChoice},
        {"skillSet",              skillSet},
        {"skillManifest",         skillManifest},
        {"disallowedTools",       disallowedTools},
        {"allowedTools",          allowedTools},
        {"apiKeyEnv",             apiKeyEnv},
        {"apiKeyHeader",          apiKeyHeader},
        {"llmRetries",            llmRetries},
        {"maxToolResultChars",    maxToolResultChars},
        {"stepBudgetNotices",     stepBudgetNotices},
        {"featureTier",           featureTier},
        {"promptSize",            promptSize},
        {"maxTurnTokens",         maxTurnTokens},
        {"maxTurnSeconds",        maxTurnSeconds}
    };
    if (topP) out["topP"] = *topP;
    return out;
}

} // namespace gaia
