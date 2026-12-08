// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/claude_client.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <set>
#include <stdexcept>

#include "path_utils.h"

namespace gaia {

namespace {

constexpr const char* kAnthropicVersion = "2023-06-01";
constexpr const char* kOAuthBeta = "oauth-2025-04-20";
constexpr std::size_t kPolicyMaxBytes = 64 * 1024;  // Python's POLICY_MAX_BYTES

bool isClaudeModel(const std::string& id) { return id.rfind("claude-", 0) == 0; }

// Anthropic's tool-name contract is ^[a-zA-Z0-9_-]{1,128}$; a skill tool's "/" is refused.
std::string apiToolName(const std::string& name) {
    std::string out;
    out.reserve(std::min<std::size_t>(name.size(), 128));
    for (const char c : name) {
        if (out.size() == 128) break;
        const auto u = static_cast<unsigned char>(c);
        out.push_back(std::isalnum(u) || c == '-' || c == '_' ? c : '_');
    }
    return out;
}

json cacheMark() { return {{"type", "ephemeral"}}; }

bool canCarryBreakpoint(const json& block) {
    if (!block.is_object()) return false;
    const std::string type = block.value("type", "");
    if (type == "thinking" || type == "redacted_thinking") return false;
    // The API refuses cache_control on an empty text block.
    return !(type == "text" && block.value("text", "").empty());
}

// OpenAI content (a string or an array of parts) as Anthropic content blocks.
json toContentBlocks(const json& content) {
    if (content.is_string()) return content;
    json blocks = json::array();
    for (const auto& part : content) {
        const std::string type = part.value("type", "");
        if (type == "text") {
            if (!part.value("text", "").empty()) blocks.push_back({{"type", "text"}, {"text", part["text"]}});
            continue;
        }
        if (type != "image_url") {
            throw std::invalid_argument("A message part of type '" + type +
                                        "' can't be sent to Claude: only text and images are supported.");
        }
        const std::string url = part.contains("image_url") ? part["image_url"].value("url", "") : "";
        const std::string prefix = "data:";
        const std::size_t marker = url.find(";base64,");
        if (url.rfind(prefix, 0) == 0 && marker != std::string::npos) {
            blocks.push_back({{"type", "image"},
                              {"source",
                               {{"type", "base64"},
                                {"media_type", url.substr(prefix.size(), marker - prefix.size())},
                                {"data", url.substr(marker + 8)}}}});
        } else if (url.rfind("http://", 0) == 0 || url.rfind("https://", 0) == 0) {
            blocks.push_back({{"type", "image"}, {"source", {{"type", "url"}, {"url", url}}}});
        } else {
            throw std::invalid_argument("An image part has no data: or http(s) URL, so it can't be sent to Claude.");
        }
    }
    return blocks;
}

bool isEmptyContent(const json& content) {
    return content.is_null() || (content.is_string() && content.get_ref<const std::string&>().empty()) ||
           (content.is_array() && content.empty());
}

json toolUseBlocks(const json& message, const std::map<std::string, std::string>& outbound) {
    json blocks = json::array();
    const json& content = message.contains("content") ? message["content"] : json();
    if (!isEmptyContent(content)) {
        json converted = toContentBlocks(content);
        if (converted.is_string()) {
            blocks.push_back({{"type", "text"}, {"text", converted}});
        } else {
            for (auto& b : converted) blocks.push_back(std::move(b));
        }
    }
    for (const auto& call : message["tool_calls"]) {
        const std::string id = call.value("id", "");
        const json fn = call.value("function", json::object());
        const std::string name = fn.value("name", "");
        if (id.empty() || name.empty()) {
            throw std::invalid_argument("A tool call in the history has no id or no name, so it can't be sent to Claude.");
        }
        json input = json::object();
        const json args = fn.contains("arguments") ? fn["arguments"] : json("{}");
        if (args.is_string()) {
            const std::string& text = args.get_ref<const std::string&>();
            if (text.find_first_not_of(" \t\r\n") != std::string::npos) {
                input = json::parse(text, nullptr, false);
                if (input.is_discarded()) {
                    throw std::invalid_argument("Tool call " + id + " (" + name +
                                                ") has arguments that aren't valid JSON.");
                }
            }
        } else {
            input = args;
        }
        if (!input.is_object()) {
            throw std::invalid_argument("Tool call " + id + " (" + name + ") has arguments that aren't a JSON object.");
        }
        const auto mapped = outbound.find(name);
        blocks.push_back({{"type", "tool_use"},
                          {"id", id},
                          {"name", mapped != outbound.end() ? mapped->second : apiToolName(name)},
                          {"input", std::move(input)}});
    }
    return blocks;
}

json toolResultBlock(const json& message) {
    const std::string id = message.value("tool_call_id", "");
    json content = message.contains("content") ? message["content"] : json();
    if (isEmptyContent(content)) content = "[tool returned no output]";
    return {{"type", "tool_result"}, {"tool_use_id", id}, {"content", toContentBlocks(content)}};
}

std::string stringOr(const json& j, const char* key, const std::string& fallback) {
    const auto it = j.find(key);
    return it != j.end() && it->is_string() ? it->get<std::string>() : fallback;
}

int countField(const json& usage, const char* key) {
    const auto it = usage.find(key);
    return it != usage.end() && it->is_number_integer() ? std::max(0, it->get<int>()) : 0;
}

// Anthropic usage in OpenAI's shape. input_tokens is only the uncached rest of the prompt.
json openAiUsage(int input, int cacheRead, int cacheWrite, int output) {
    const int prompt = input + cacheRead + cacheWrite;
    return {{"prompt_tokens", prompt},
            {"completion_tokens", output},
            {"total_tokens", prompt + output},
            {"prompt_tokens_details", {{"cached_tokens", cacheRead}}}};
}

std::string finishReasonFor(const std::string& stopReason) {
    if (stopReason == "tool_use") return "tool_calls";
    if (stopReason == "end_turn" || stopReason == "stop_sequence") return "stop";
    if (stopReason == "max_tokens") return "length";
    return stopReason;
}

[[noreturn]] void throwRefusal() {
    throw std::runtime_error(
        "Claude declined this request (stop_reason=refusal). Rephrase the request, or check "
        "stop_details in the Anthropic console logs.");
}

// Python's _check_empty_reply: a max_tokens stop is left to the agent's cut-off handling.
void checkEmptyReply(const std::string& stopReason, const std::vector<std::string>& blockTypes) {
    if (stopReason == "max_tokens") return;
    const std::string reported = stopReason.empty() ? "not reported" : stopReason;
    std::string listed;
    bool thinkingOnly = !blockTypes.empty();
    for (const auto& t : blockTypes) {
        listed += (listed.empty() ? "" : ", ") + t;
        if (t != "thinking" && t != "redacted_thinking") thinkingOnly = false;
    }
    if (thinkingOnly) {
        throw std::runtime_error("Claude returned only thinking blocks (stop_reason=" + reported +
                                 ") and produced no answer text or tool call. Send the message again.");
    }
    throw std::runtime_error("Claude returned no answer text or tool call (stop_reason=" + reported +
                             "; blocks=" + (listed.empty() ? "none" : listed) + ").");
}

std::string restoreToolName(const std::map<std::string, std::string>& toolNames, const std::string& apiName) {
    const auto it = toolNames.find(apiName);
    if (it == toolNames.end()) {
        throw std::runtime_error("Claude returned tool '" + apiName +
                                 "', which was not in the tool set sent with this request.");
    }
    return it->second;
}

// The SSE stream from POST /messages, read line by line.
class MessagesStream {
public:
    MessagesStream(const std::map<std::string, std::string>& toolNames, const StreamCallback& onToken,
                   const StreamCallback& onReasoning, const std::function<void(const ToolCall&)>& onToolCall)
        : toolNames_(toolNames), onToken_(onToken), onReasoning_(onReasoning), onToolCall_(onToolCall) {}

    // False once the message has ended.
    bool feed(const char* data, std::size_t len) {
        pending_.append(data, len);
        std::size_t start = 0;
        for (std::size_t nl; (nl = pending_.find('\n', start)) != std::string::npos; start = nl + 1) {
            std::string line = pending_.substr(start, nl - start);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.rfind("data:", 0) == 0) onData(line.substr(5));
            if (stopped_) break;
        }
        pending_.erase(0, start);
        return !stopped_;
    }

    std::size_t progress() const { return progress_; }
    bool stopped() const { return stopped_; }
    bool sawText() const { return sawText_; }
    bool sawThinking() const { return sawThinking_; }
    const std::string& stopReason() const { return stopReason_; }
    const json& error() const { return error_; }
    const std::vector<std::string>& blockTypes() const { return blockTypes_; }

    std::vector<ToolCall> toolCalls() const {
        std::vector<ToolCall> calls;
        for (const auto& [index, call] : tools_) {
            ToolCall c = call;
            if (c.arguments.find_first_not_of(" \t\r\n") == std::string::npos) c.arguments = "{}";
            calls.push_back(std::move(c));
        }
        return calls;
    }

    json usage() const { return openAiUsage(input_, cacheRead_, cacheWrite_, output_); }

private:
    void absorbUsage(const json& u) {
        // A later event that omits a count must not erase one an earlier event gave.
        for (auto [key, field] : {std::pair<const char*, int*>{"input_tokens", &input_},
                                  {"cache_read_input_tokens", &cacheRead_},
                                  {"cache_creation_input_tokens", &cacheWrite_},
                                  {"output_tokens", &output_}}) {
            if (const int v = countField(u, key); v > 0) *field = v;
        }
    }

    void onData(const std::string& payload) {
        const json event = json::parse(payload, nullptr, false);
        if (!event.is_object()) {
            throw std::runtime_error("Claude's stream carried an event that isn't JSON: " + payload.substr(0, 200));
        }
        const std::string type = event.value("type", "");
        if (type == "message_start") {
            if (event.contains("message") && event["message"].contains("usage")) absorbUsage(event["message"]["usage"]);
        } else if (type == "content_block_start") {
            const int index = event.value("index", 0);
            const json& block = event["content_block"];
            const std::string blockType = block.value("type", "unknown");
            blockTypes_.push_back(blockType);
            ++progress_;
            if (blockType == "tool_use") {
                ToolCall call;
                call.id = block.value("id", "");
                call.name = restoreToolName(toolNames_, block.value("name", ""));
                tools_[index] = call;
                if (onToolCall_) onToolCall_(call);
            } else if (blockType == "thinking" || blockType == "redacted_thinking") {
                sawThinking_ = true;
            } else if (blockType == "text") {
                emitText(block.value("text", ""));
            }
        } else if (type == "content_block_delta") {
            const int index = event.value("index", 0);
            const json& delta = event["delta"];
            const std::string deltaType = delta.value("type", "");
            ++progress_;
            if (deltaType == "text_delta") {
                emitText(delta.value("text", ""));
            } else if (deltaType == "input_json_delta") {
                const auto it = tools_.find(index);
                if (it == tools_.end()) {
                    throw std::runtime_error("Claude's stream sent tool input for a block that is not a tool call.");
                }
                it->second.arguments += delta.value("partial_json", "");
                if (onToolCall_) onToolCall_(it->second);
            } else if (deltaType == "thinking_delta") {
                const std::string piece = delta.value("thinking", "");
                if (!piece.empty() && onReasoning_) onReasoning_(piece);
            }
        } else if (type == "message_delta") {
            if (event.contains("delta")) stopReason_ = stringOr(event["delta"], "stop_reason", stopReason_);
            if (event.contains("usage")) absorbUsage(event["usage"]);
            ++progress_;
        } else if (type == "message_stop") {
            stopped_ = true;
        } else if (type == "error") {
            error_ = event.value("error", json::object());
            stopped_ = true;
        }
        // ping and content_block_stop carry nothing the reply needs.
    }

    void emitText(const std::string& text) {
        if (text.empty()) return;
        sawText_ = true;
        if (onToken_) onToken_(text);
    }

    const std::map<std::string, std::string>& toolNames_;
    const StreamCallback& onToken_;
    const StreamCallback& onReasoning_;
    const std::function<void(const ToolCall&)>& onToolCall_;
    std::string pending_;
    std::map<int, ToolCall> tools_;
    std::vector<std::string> blockTypes_;
    std::string stopReason_;
    json error_;
    std::size_t progress_ = 0;
    bool stopped_ = false;
    bool sawText_ = false;
    bool sawThinking_ = false;
    int input_ = 0, cacheRead_ = 0, cacheWrite_ = 0, output_ = 0;
};

int statusForStreamError(const std::string& type) {
    if (type == "overloaded_error") return 529;
    if (type == "rate_limit_error") return 429;
    if (type == "api_error") return 500;
    if (type == "request_too_large") return 413;
    if (type == "invalid_request_error") return 400;
    return 0;
}

}  // namespace

bool cloudModelsAllowed(std::string* why) {
    auto blocked = [why](const std::string& reason) {
        if (why) {
            *why = reason +
                   " To allow cloud models again, run `gaia config set network_policy cloud_allowed`.";
        }
        return false;
    };
    const std::string home = paths::gaiaHome();
    if (home.empty()) return blocked("GAIA's home folder can't be found, so its network policy can't be read.");
    const std::filesystem::path file = std::filesystem::u8path(home) / "policy.json";
    std::error_code ec;
    if (!std::filesystem::exists(file, ec)) {
        if (ec) return blocked("GAIA's network policy (" + file.u8string() + ") can't be checked: " + ec.message() + ".");
        return true;  // cloud_allowed is the default
    }
    const auto size = std::filesystem::file_size(file, ec);
    if (ec || size > kPolicyMaxBytes) {
        return blocked("GAIA's network policy (" + file.u8string() + ") can't be read, so cloud models stay off.");
    }
    std::ifstream in(file, std::ios::binary);
    const std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    const json policy = json::parse(text, nullptr, false);
    if (!in.good() && !in.eof()) {
        return blocked("GAIA's network policy (" + file.u8string() + ") can't be read, so cloud models stay off.");
    }
    if (!policy.is_object()) {
        return blocked("GAIA's network policy (" + file.u8string() + ") isn't a JSON object, so cloud models stay off.");
    }
    const auto it = policy.find("network_policy");
    if (it == policy.end()) return true;
    if (!it->is_string()) {
        return blocked("GAIA's network policy (" + file.u8string() + ") has a network_policy that isn't text, so "
                       "cloud models stay off.");
    }
    std::string value = it->get<std::string>();
    const auto first = value.find_first_not_of(" \t\r\n");
    value = first == std::string::npos ? "" : value.substr(first, value.find_last_not_of(" \t\r\n") - first + 1);
    std::transform(value.begin(), value.end(), value.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    if (value == "cloud_allowed") return true;
    return blocked("Local only is on, so GAIA won't send requests to Anthropic Claude.");
}

ClaudeClient::ClaudeClient(const std::string& baseUrl, const std::string& apiKey, bool debug)
    : baseUrl_(baseUrl), debug_(debug), http_([&] {
          HttpClientConfig c;
          c.baseUrl = baseUrl;
          c.debug = debug;
          return c;
      }()) {
    while (!baseUrl_.empty() && baseUrl_.back() == '/') baseUrl_.pop_back();
    if (apiKey.empty()) {
        throw std::invalid_argument(
            "ANTHROPIC_API_KEY is not set. The Claude provider needs an Anthropic credential: run "
            "`claude setup-token` and export the token it prints as ANTHROPIC_API_KEY, or export an API "
            "key from https://console.anthropic.com as ANTHROPIC_API_KEY.");
    }
    http_.setDefaultHeader("anthropic-version", kAnthropicVersion);
    if (apiKey.rfind("sk-ant-oat", 0) == 0) {
        // An OAuth token from `claude setup-token` rides Authorization, not x-api-key.
        http_.setDefaultHeader("Authorization", "Bearer " + apiKey);
        http_.setDefaultHeader("anthropic-beta", kOAuthBeta);
    } else {
        http_.setDefaultHeader("x-api-key", apiKey);
    }
}

ClaudeRequest ClaudeClient::toMessagesRequest(const json& chatRequest) {
    ClaudeRequest out;
    const std::string model = chatRequest.value("model", "");
    if (!isClaudeModel(model)) {
        throw std::invalid_argument("'" + model + "' isn't a Claude model id. Pick one that starts with claude-, "
                                    "such as " + std::string(CLAUDE_DEFAULT_MODEL) + " (--claude-model).");
    }

    // Tools first: history tool_use names are sanitized through the same map.
    std::map<std::string, std::string> outbound;  // GAIA name -> API name
    json tools = json::array();
    if (chatRequest.contains("tools")) {
        for (const auto& tool : chatRequest["tools"]) {
            const json fn = tool.value("function", json::object());
            const std::string name = fn.value("name", "");
            if (name.empty()) throw std::invalid_argument("A tool definition has no name: " + tool.dump());
            const std::string apiName = apiToolName(name);
            if (const auto clash = out.toolNames.find(apiName); clash != out.toolNames.end()) {
                throw std::invalid_argument("Tool names '" + clash->second + "' and '" + name + "' both become '" +
                                            apiName + "' for the Anthropic API, so a call could not be routed back. "
                                            "Rename one.");
            }
            out.toolNames[apiName] = name;
            outbound[name] = apiName;
            json schema = fn.contains("parameters") && fn["parameters"].is_object()
                              ? fn["parameters"]
                              : json{{"type", "object"}, {"properties", json::object()}};
            tools.push_back({{"name", apiName}, {"description", fn.value("description", "")}, {"input_schema", schema}});
        }
    }

    std::string system;
    json messages = json::array();
    const json& history = chatRequest.at("messages");
    for (std::size_t i = 0; i < history.size();) {
        const json& msg = history[i];
        const std::string role = msg.value("role", "user");
        const json content = msg.contains("content") ? msg["content"] : json();
        if (role == "system") {
            if (!isEmptyContent(content)) {
                if (!content.is_string()) throw std::invalid_argument("A system message must be text for Claude.");
                system += (system.empty() ? "" : "\n\n") + content.get<std::string>();
            }
            ++i;
            continue;
        }
        if (role == "assistant" && msg.contains("tool_calls") && msg["tool_calls"].is_array() &&
            !msg["tool_calls"].empty()) {
            json blocks = toolUseBlocks(msg, outbound);
            std::set<std::string> expected;
            for (const auto& b : blocks) {
                if (b["type"] == "tool_use") expected.insert(b["id"].get<std::string>());
            }
            json results = json::array();
            std::size_t next = i + 1;
            while (next < history.size() && !expected.empty() && history[next].value("role", "") == "tool" &&
                   expected.erase(history[next].value("tool_call_id", "")) == 1) {
                results.push_back(toolResultBlock(history[next]));
                ++next;
            }
            if (!expected.empty()) {
                std::string missing;
                for (const auto& id : expected) missing += (missing.empty() ? "" : ", ") + id;
                throw std::invalid_argument(
                    "Claude needs every tool call's result right after the call; missing tool_call_id(s): " +
                    missing + ".");
            }
            messages.push_back({{"role", "assistant"}, {"content", std::move(blocks)}});
            messages.push_back({{"role", "user"}, {"content", std::move(results)}});
            i = next;
            continue;
        }
        if (role == "tool") {
            // A result whose call is not right before it goes as text, as Python sends it.
            messages.push_back({{"role", "user"},
                                {"content", "[Tool result: " + msg.value("name", std::string("tool")) + "] " +
                                                (content.is_string() ? content.get<std::string>() : content.dump())}});
            ++i;
            continue;
        }
        if (!isEmptyContent(content)) messages.push_back({{"role", role}, {"content", toContentBlocks(content)}});
        ++i;
    }
    if (messages.empty()) {
        throw std::invalid_argument("The request has no user or assistant message to send to Claude.");
    }

    // Cache marks: last tool, system prompt, newest message (Anthropic allows 4).
    if (!tools.empty()) tools.back()["cache_control"] = cacheMark();
    json& last = messages.back();
    if (last["content"].is_string()) {
        last["content"] = json::array({{{"type", "text"}, {"text", last["content"]}, {"cache_control", cacheMark()}}});
    } else {
        for (auto it = last["content"].rbegin(); it != last["content"].rend(); ++it) {
            if (canCarryBreakpoint(*it)) {
                (*it)["cache_control"] = cacheMark();
                break;
            }
        }
    }

    json& body = out.body;
    body["model"] = model;
    body["max_tokens"] = std::max(chatRequest.value("max_tokens", 0), CLAUDE_MIN_MAX_TOKENS);
    body["messages"] = std::move(messages);
    if (!system.empty()) {
        body["system"] = json::array({{{"type", "text"}, {"text", system}, {"cache_control", cacheMark()}}});
    }
    if (!tools.empty()) {
        body["tools"] = std::move(tools);
        const std::string choice = chatRequest.value("tool_choice", "auto");
        if (choice != "auto" && choice != "none") {
            throw std::invalid_argument("The Claude provider does not support tool_choice '" + choice +
                                        "'. Use auto or none.");
        }
        body["tool_choice"] = {{"type", choice}};
    }
    const std::string effort = chatRequest.value("reasoning_effort", "");
    if (!effort.empty()) body["output_config"] = {{"effort", effort}};
    return out;
}

json ClaudeClient::toChatCompletion(const json& message, const std::map<std::string, std::string>& toolNames) {
    std::string text;
    json toolCalls = json::array();
    std::vector<std::string> blockTypes;
    for (const auto& block : message.value("content", json::array())) {
        const std::string type = block.value("type", "unknown");
        blockTypes.push_back(type);
        if (type == "text") {
            text += block.value("text", "");
        } else if (type == "tool_use") {
            toolCalls.push_back({{"id", block.value("id", "")},
                                 {"type", "function"},
                                 {"function",
                                  {{"name", restoreToolName(toolNames, block.value("name", ""))},
                                   {"arguments", block.value("input", json::object()).dump()}}}});
        }
    }
    const std::string stopReason = stringOr(message, "stop_reason", "");
    if (stopReason == "refusal") throwRefusal();
    if (text.empty() && toolCalls.empty()) checkEmptyReply(stopReason, blockTypes);

    json reply = {{"role", "assistant"}, {"content", text.empty() && !toolCalls.empty() ? json() : json(text)}};
    if (!toolCalls.empty()) reply["tool_calls"] = std::move(toolCalls);
    const json u = message.value("usage", json::object());
    return {{"id", message.value("id", "")},
            {"object", "chat.completion"},
            {"model", message.value("model", "")},
            {"choices", json::array({{{"index", 0}, {"message", std::move(reply)},
                                      {"finish_reason", finishReasonFor(stopReason)}}})},
            {"usage", openAiUsage(countField(u, "input_tokens"), countField(u, "cache_read_input_tokens"),
                                  countField(u, "cache_creation_input_tokens"), countField(u, "output_tokens"))}};
}

void ClaudeClient::rethrowActionable(const HttpError& e) const {
    if (abortCheck_ && abortCheck_()) throw e;  // a cancel, not a network failure
    const int s = e.status();
    std::string said = e.body();
    const json parsed = json::parse(said, nullptr, false);
    if (parsed.is_object() && parsed.contains("error") && parsed["error"].is_object()) {
        said = parsed["error"].value("message", said);
    }
    std::string message;
    if (s == 401) {
        message = "Anthropic rejected the credential (401). Check ANTHROPIC_API_KEY: make a new key at "
                  "https://console.anthropic.com, or a token with `claude setup-token`.";
    } else if (s == 404) {
        message = "Anthropic model not found (404): " + said + ". Pass a valid id with --claude-model (e.g. " +
                  CLAUDE_DEFAULT_MODEL + ").";
    } else if (s == 429) {
        message = "Anthropic rate limit hit (429): " + said +
                  ". Wait for the limit to reset or send fewer requests; see console.anthropic.com for limits.";
    } else if (s == 0) {
        message = std::string("Could not reach the Anthropic API: ") + e.what() +
                  ". Check network and proxy access to " + baseUrl_ + ", then send the message again.";
    } else {
        // The body is kept: context-overflow detection reads "prompt is too long" from it.
        message = "Anthropic API error (HTTP " + std::to_string(s) + "): " + (said.empty() ? e.what() : said) +
                  ". See https://status.anthropic.com if this persists.";
    }
    throw HttpError(message, e.url(), s, e.body());
}

std::string ClaudeClient::chatCompletions(const json& chatRequest, int timeoutSec) {
    const ClaudeRequest req = toMessagesRequest(chatRequest);
    HttpReplyLimits limits;
    limits.totalTimeoutSec = timeoutSec;
    limits.maxBytes = maxReplyBytes_;
    std::string body;
    try {
        body = http_.postWithLimits("/messages", req.body.dump(-1, ' ', false, json::error_handler_t::replace), limits,
                                    {}, timeoutSec)
                   .body;
    } catch (const HttpError& e) {
        rethrowActionable(e);
    }
    const json message = json::parse(body, nullptr, false);
    if (!message.is_object() || message.value("type", "") != "message") {
        throw std::runtime_error("Claude's reply isn't a Messages API message: " + body.substr(0, 200));
    }
    return toChatCompletion(message, req.toolNames).dump();
}

std::string ClaudeClient::chatCompletionsStreaming(const json& chatRequest, StreamCallback onToken,
                                                   std::vector<ToolCall>& outToolCalls, int timeoutSec) {
    outToolCalls.clear();
    const ClaudeRequest req = toMessagesRequest(chatRequest);
    json body = req.body;
    body["stream"] = true;

    MessagesStream stream(req.toolNames, onToken, reasoningCallback_, toolCallCallback_);
    const auto patience = std::chrono::seconds(timeoutSec > 0 ? timeoutSec : HttpClientConfig{}.timeoutSec);
    auto lastOutput = std::chrono::steady_clock::now();
    std::size_t seen = 0, received = 0;
    bool stalled = false, tooLarge = false;
    try {
        http_.postStreaming(
            "/messages", body.dump(-1, ' ', false, json::error_handler_t::replace),
            [&](const char* data, std::size_t len) -> bool {
                if (abortCheck_ && abortCheck_()) return false;
                received += len;
                if (received > maxReplyBytes_) {
                    tooLarge = true;
                    return false;
                }
                const bool more = stream.feed(data, len);
                const auto now = std::chrono::steady_clock::now();
                if (stream.progress() != seen) {
                    seen = stream.progress();
                    lastOutput = now;
                } else if (more && now - lastOutput >= patience) {
                    stalled = true;  // only pings for too long
                    return false;
                }
                return more;
            },
            {}, timeoutSec);
    } catch (const HttpError& e) {
        rethrowActionable(e);
    }

    const std::string url = baseUrl_ + "/messages";
    if (abortCheck_ && abortCheck_() && !stream.stopped()) {
        throw std::runtime_error("Stream stopped: the request was cancelled.");
    }
    if (stalled) {
        throw HttpError("POST " + url + " streaming failed: Claude sent no new output for " +
                            std::to_string(patience.count()) + "s, so the reply was given up on. Send the message again.",
                        url);
    }
    if (tooLarge) {
        throw HttpError("POST " + url + " streaming stopped: the reply is larger than the " +
                            std::to_string(maxReplyBytes_) + "-byte limit for one reply.",
                        url);
    }
    if (!stream.error().is_null()) {
        const std::string type = stream.error().value("type", "error");
        const std::string said = stream.error().value("message", "no message");
        const int status = statusForStreamError(type);
        HttpError e("Claude's stream ended with " + type + ": " + said, url, status,
                    json{{"error", stream.error()}}.dump());
        if (status == 0) throw e;
        rethrowActionable(e);
    }
    if (!stream.stopped()) {
        // A tool call cut off mid-arguments may still parse and mean something else.
        throw HttpError("POST " + url + " streaming failed: the stream ended before message_stop, so the reply "
                        "is incomplete. Check the connection and send the message again.",
                        url);
    }
    if (stream.stopReason() == "refusal") throwRefusal();
    outToolCalls = stream.toolCalls();
    if (!stream.sawText() && outToolCalls.empty()) checkEmptyReply(stream.stopReason(), stream.blockTypes());

    // The parts of a raw OpenAI stream the agent reads afterwards: finish_reason, usage, and
    // whether the model reasoned (its thinking text may be omitted, so a marker stands in).
    json delta = json::object();
    if (stream.sawThinking()) delta["reasoning_content"] = "[thinking]";
    const json summary = {{"choices", json::array({{{"index", 0}, {"delta", delta},
                                                    {"finish_reason", finishReasonFor(stream.stopReason())}}})},
                          {"usage", stream.usage()}};
    if (debug_) std::cerr << "[Claude] stream done: " << summary.dump() << std::endl;
    return "data: " + summary.dump() + "\n\n";
}

}  // namespace gaia
