// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "acp_server.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <initializer_list>
#include <iostream>
#include <stdexcept>
#include <streambuf>
#include <utility>

#include <gaia/json_utils.h>

#include "gaia_agent.h"
#include "wire_util.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

using wire::dumps;

constexpr int kParseError = -32700;
constexpr int kInvalidRequest = -32600;
constexpr int kMethodNotFound = -32601;
constexpr int kInvalidParams = -32602;
constexpr int kInternalError = -32603;

const char* const kQueryKey = "gaia_query";
const char* const kControlKey = "gaia_control";

// The field as a string, "" when it is absent or another type.
std::string stringField(const json& object, const char* key) {
    if (!object.is_object() || !object.contains(key) || !object[key].is_string()) return "";
    return object[key].get<std::string>();
}

// The field, which must be there and a string.
std::string requiredString(const json& object, const char* key) {
    if (!object.is_object() || !object.contains(key)) {
        throw std::invalid_argument(std::string("'") + key + "' is missing");
    }
    if (!object[key].is_string()) {
        throw std::invalid_argument(std::string("'") + key + "' must be a string, got " + object[key].type_name());
    }
    return object[key].get<std::string>();
}

json textContent(const std::string& text) { return {{"type", "text"}, {"text", text}}; }

// A tool call's content list holding one piece of text.
json callContent(const std::string& text) {
    json list = json::array();
    list.push_back({{"type", "content"}, {"content", textContent(text)}});
    return list;
}

std::string firstLine(const std::string& text) {
    const size_t start = text.find_first_not_of(" \t\r\n");
    if (start == std::string::npos) return "";
    const size_t end = text.find_first_of("\r\n", start);
    return text.substr(start, end == std::string::npos ? std::string::npos : end - start);
}

bool namesAny(const std::string& name, std::initializer_list<const char*> words) {
    return std::any_of(words.begin(), words.end(),
                       [&](const char* word) { return name.find(word) != std::string::npos; });
}

// [{"name": ..., "value": ...}] as an object, the way mcp.json writes env and headers.
json pairsToObject(const json& pairs, const std::string& server, const char* key) {
    json out = json::object();
    if (pairs.is_null()) return out;
    if (!pairs.is_array()) {
        throw std::invalid_argument("MCP server '" + server + "': '" + key + "' must be a list of name and value pairs");
    }
    for (const auto& pair : pairs) {
        out[requiredString(pair, "name")] = requiredString(pair, "value");
    }
    return out;
}

json field(const json& object, const char* key) {
    return object.is_object() && object.contains(key) ? object[key] : json();
}

json rpcMessage() { return {{"jsonrpc", "2.0"}}; }

}  // namespace

std::string acpToolKind(const std::string& tool, const std::string& risk) {
    if (risk == "read") return "read";
    if (risk == "write") return "edit";
    if (risk == "execute") return "execute";
    if (namesAny(tool, {"search", "grep", "glob", "find"})) return "search";
    if (namesAny(tool, {"fetch", "download", "web", "browser", "http"})) return "fetch";
    if (namesAny(tool, {"delete", "remove"})) return "delete";
    if (namesAny(tool, {"move", "rename"})) return "move";
    if (namesAny(tool, {"write", "edit", "create", "append"})) return "edit";
    if (namesAny(tool, {"read", "list", "view"})) return "read";
    if (namesAny(tool, {"shell", "bash", "command", "exec"})) return "execute";
    return "other";
}

// True when the block is marked for the agent alone, as an app's instructions are.
static bool forAssistantOnly(const json& block) {
    const json audience = field(field(block, "annotations"), "audience");
    if (!audience.is_array() || audience.empty()) return false;
    return std::all_of(audience.begin(), audience.end(),
                       [](const json& who) { return who.is_string() && who.get<std::string>() == "assistant"; });
}

std::string acpSystemPrompt(const json& systemPrompt) {
    if (systemPrompt.is_null()) return "";
    if (!systemPrompt.is_object()) throw std::invalid_argument("'systemPrompt' must be an object");
    const std::string mode = requiredString(systemPrompt, "mode");
    if (mode != "append") {
        throw std::invalid_argument("gaiacpp takes 'systemPrompt' in 'append' mode only, got '" + mode +
                                    "'. GAIA keeps its own instructions and adds yours after them.");
    }
    const json content = field(systemPrompt, "content");
    if (!content.is_array() || content.empty()) {
        throw std::invalid_argument("'systemPrompt.content' must be a non-empty list of text blocks");
    }
    std::string text;
    for (const auto& block : content) {
        const std::string type = stringField(block, "type");
        if (type != "text") {
            throw std::invalid_argument("gaiacpp reads only 'text' blocks in 'systemPrompt', got '" + type + "'");
        }
        const std::string part = requiredString(block, "text");
        if (part.empty()) continue;
        if (!text.empty()) text += "\n\n";
        text += part;
    }
    return text;
}

std::string acpPromptText(const json& blocks, const std::string& sessionInstructions) {
    if (!blocks.is_array()) throw std::invalid_argument("'prompt' must be a list of content blocks");
    std::string text, instructions = sessionInstructions;
    auto add = [](std::string& to, const std::string& part) {
        if (part.empty()) return;
        if (!to.empty()) to += "\n\n";
        to += part;
    };
    for (const auto& block : blocks) {
        const std::string type = stringField(block, "type");
        if (type == "text") {
            add(forAssistantOnly(block) ? instructions : text, requiredString(block, "text"));
        } else if (type == "resource_link") {
            const std::string uri = requiredString(block, "uri");
            const std::string name = stringField(block, "name");
            add(text, "[" + (name.empty() ? uri : name) + "](" + uri + ")");
        } else if (type == "resource") {
            const json resource = field(block, "resource");
            if (!resource.is_object() || !resource.contains("text")) {
                throw std::invalid_argument("gaiacpp can't read a binary resource in a prompt. Send it as text, "
                                            "or as a resource_link to a file the agent can open.");
            }
            const std::string uri = stringField(resource, "uri");
            add(text, (uri.empty() ? std::string() : uri + ":\n") + requiredString(resource, "text"));
        } else {
            throw std::invalid_argument("gaiacpp can't read '" + type + "' content in a prompt yet. Send text, "
                                        "a resource_link, or a text resource.");
        }
    }
    if (text.find_first_not_of(" \t\r\n") == std::string::npos) {
        throw std::invalid_argument("The prompt has no text. Send at least one text block.");
    }
    if (instructions.find_first_not_of(" \t\r\n") == std::string::npos) return text;
    return "Instructions from the app for this chat:\n" + instructions + "\n\nThe user's message:\n" + text;
}

json acpUsage(const json& usage) {
    auto count = [&usage](const char* key) -> long long {
        const json value = field(usage, key);
        return value.is_number_integer() ? value.get<long long>() : 0;
    };
    const long long input = count("input_tokens");
    const long long output = count("tokens");
    json out = {{"inputTokens", input}, {"outputTokens", output}, {"totalTokens", input + output}};
    if (const long long cached = count("cached_tokens"); cached > 0) out["cachedReadTokens"] = cached;
    return out;
}

json acpMcpServers(const json& servers) {
    json out = json::object();
    if (servers.is_null()) return out;
    if (!servers.is_array()) throw std::invalid_argument("'mcpServers' must be a list");
    for (const auto& server : servers) {
        const std::string name = requiredString(server, "name");
        if (name.empty()) throw std::invalid_argument("An MCP server in 'mcpServers' has an empty name");
        if (out.contains(name)) throw std::invalid_argument("'mcpServers' names '" + name + "' twice");
        const std::string type = stringField(server, "type");
        json spec = json::object();
        if (server.contains("command")) {
            spec["command"] = requiredString(server, "command");
            const json args = field(server, "args");
            if (!args.is_null()) {
                if (!args.is_array() ||
                    !std::all_of(args.begin(), args.end(), [](const json& a) { return a.is_string(); })) {
                    throw std::invalid_argument("MCP server '" + name + "': 'args' must be a list of strings");
                }
                spec["args"] = args;
            }
            const json env = pairsToObject(field(server, "env"), name, "env");
            if (!env.empty()) spec["env"] = env;
        } else if (type == "http") {
            spec["type"] = "http";
            spec["url"] = requiredString(server, "url");
            const json headers = pairsToObject(field(server, "headers"), name, "headers");
            if (!headers.empty()) spec["headers"] = headers;
        } else {
            throw std::invalid_argument("MCP server '" + name + "' uses a transport gaiacpp acp doesn't connect" +
                                        (type.empty() ? "" : " ('" + type + "')") +
                                        ". Use a stdio server (command and args) or an http one.");
        }
        // Use the same timeout validation and transport limits as a file entry.
        if (server.contains("timeout")) spec["timeout"] = server["timeout"];
        out[name] = std::move(spec);
    }
    return out;
}

const std::vector<std::string>& AcpServer::methods() {
    static const std::vector<std::string> names = {"initialize", "authenticate", "session/new", "session/prompt",
                                                   "session/cancel", "session/set_config_option",
                                                   "session/set_model"};
    return names;
}

const std::vector<std::string>& AcpServer::updateKinds() {
    static const std::vector<std::string> kinds = {"agent_message_chunk", "agent_thought_chunk", "tool_call",
                                                   "tool_call_update", "config_option_update"};
    return kinds;
}

AcpServer::AcpServer(std::istream& in, std::ostream& out, AcpBackendFactory factory, AcpOptions options)
    : in_(in), out_(out), factory_(std::move(factory)), options_(std::move(options)) {
    if (!factory_) throw std::invalid_argument("AcpServer needs a session factory");
}

AcpServer::~AcpServer() {
    // Off the lock: ending a session waits for its thread, which may be waiting for the lock.
    std::map<std::string, std::shared_ptr<Session>> ending;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        ending.swap(sessions_);
    }
    ending.clear();
}

void AcpServer::note(const std::string& line) {
    std::lock_guard<std::mutex> lock(logMutex_);
    (options_.log ? *options_.log : std::cerr) << "[gaiacpp acp] " << line << std::endl;
}

void AcpServer::writeMessage(const json& message) {
    std::lock_guard<std::mutex> lock(outMutex_);
    try {
        out_ << dumps(message) << "\n";
        out_.flush();
    } catch (const std::ios_base::failure&) {
        // The client left; stdin closing ends the session.
    }
}

void AcpServer::respond(const json& id, const json& result) {
    json message = rpcMessage();
    message["id"] = id;
    message["result"] = result;
    writeMessage(message);
}

void AcpServer::respondError(const json& id, int code, const std::string& message) {
    json reply = rpcMessage();
    reply["id"] = id;
    reply["error"] = {{"code", code}, {"message", message}};
    writeMessage(reply);
}

void AcpServer::update(const Session& s, json update) {
    json message = rpcMessage();
    message["method"] = "session/update";
    message["params"] = {{"sessionId", s.id}, {"update", std::move(update)}};
    writeMessage(message);
}

bool AcpServer::busy() {
    std::lock_guard<std::mutex> lock(mutex_);
    return std::any_of(sessions_.begin(), sessions_.end(),
                       [](const auto& entry) { return entry.second->op != Session::Op::None; });
}

int AcpServer::run() {
    for (std::string line; std::getline(in_, line);) {
        try {
            handleLine(line);
        } catch (const std::exception& e) {
            note(std::string("could not handle a message: ") + e.what());
        }
    }
    // The client closed stdin: nobody is left to read an answer or approve a tool.
    std::vector<std::shared_ptr<Session>> live;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        for (auto& entry : sessions_) {
            if (entry.second->op != Session::Op::Prompt) continue;
            entry.second->cancelRequested = true;
            live.push_back(entry.second);
        }
    }
    for (auto& session : live) session->backend->send({{kControlKey, "cancel"}});
    return 0;
}

void AcpServer::handleLine(const std::string& raw) {
    const size_t first = raw.find_first_not_of(" \t\r");
    if (first == std::string::npos) return;
    const std::string line = raw.substr(first, raw.find_last_not_of(" \t\r") - first + 1);
    const json message = parseBoundedJsonOrDiscarded(line);
    if (message.is_discarded() || !message.is_object()) {
        respondError(nullptr, kParseError, "A line was not one complete JSON object. Send one JSON-RPC message per line.");
        return;
    }
    const json id = field(message, "id");
    if (message.contains("method") && message["method"].is_string()) {
        const std::string method = message["method"].get<std::string>();
        const json params = message.contains("params") ? message["params"] : json::object();
        if (id.is_null()) {
            handleNotification(method, params);
            return;
        }
        try {
            handleRequest(id, method, params);
        } catch (const std::invalid_argument& e) {
            respondError(id, kInvalidParams, e.what());
        } catch (const std::exception& e) {
            respondError(id, kInternalError, e.what());
        }
        return;
    }
    if (!id.is_null() && (message.contains("result") || message.contains("error"))) {
        handleResponse(message);
        return;
    }
    respondError(id, kInvalidRequest, "The message is neither a request, a notification nor a response.");
}

void AcpServer::handleRequest(const json& id, const std::string& method, const json& params) {
    if (method == "initialize") {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            initialized_ = true;
        }
        respond(id, initialize());
        return;
    }
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!initialized_) {
            respondError(id, kInvalidRequest, "Send 'initialize' before '" + method + "'.");
            return;
        }
    }
    if (method == "authenticate") {
        respond(id, json::object());  // nothing to sign in to: the model server is local or already set up
    } else if (method == "session/new") {
        newSession(id, params);
    } else if (method == "session/prompt") {
        prompt(id, params);
    } else if (method == "session/set_config_option") {
        setModel(id, params, /*legacy=*/false);
    } else if (method == "session/set_model") {
        setModel(id, params, /*legacy=*/true);
    } else if (method == "session/load") {
        respondError(id, kMethodNotFound,
                     "gaiacpp acp can't reload an earlier session yet. Start a new one with 'session/new'.");
    } else {
        respondError(id, kMethodNotFound, "gaiacpp acp has no method '" + method + "'.");
    }
}

void AcpServer::handleNotification(const std::string& method, const json& params) {
    if (method == "session/cancel") {
        try {
            cancel(params);
        } catch (const std::exception& e) {
            note(std::string("ignored a session/cancel: ") + e.what());
        }
    }
    // Any other notification is one this agent has no use for.
}

json AcpServer::initialize() {
    return {{"protocolVersion", kProtocolVersion},
            {"agentCapabilities",
             {{"loadSession", false},
              {"promptCapabilities", {{"image", false}, {"audio", false}, {"embeddedContext", true}}},
              {"mcpCapabilities", {{"http", true}, {"sse", false}}},
              {"sessionCapabilities", {{"systemPrompt", json::object()}}}}},
            {"agentInfo", {{"name", "gaiacpp"}, {"title", "GAIA"}, {"version", options_.agentVersion}}},
            {"authMethods", json::array()}};
}

json AcpServer::configOptions(const Session& s) {
    json choices = json::array();
    bool listed = false;
    for (const auto& id : s.modelIds) {
        if (!id.is_string()) continue;
        const std::string name = id.get<std::string>();
        listed = listed || name == s.model;
        choices.push_back({{"value", name}, {"name", name}});
    }
    // The running model is always a choice, even when its server lists it under another spelling.
    if (!listed && !s.model.empty()) {
        const json current = {{"value", s.model}, {"name", s.model}};
        choices.insert(choices.begin(), current);
    }
    json options = json::array();
    options.push_back({{"id", "model"},
                       {"name", "Model"},
                       {"category", "model"},
                       {"type", "select"},
                       {"currentValue", s.model},
                       {"options", choices}});
    return options;
}

json AcpServer::legacyModels(const Session& s) {
    json available = json::array();
    const json options = configOptions(s);  // kept: a range-for over part of a temporary reads freed memory
    for (const auto& choice : options[0]["options"]) {
        available.push_back({{"modelId", choice["value"]}, {"name", choice["name"]}});
    }
    return {{"currentModelId", s.model}, {"availableModels", available}};
}

void AcpServer::newSession(const json& id, const json& params) {
    AcpSessionRequest request;
    request.cwd = requiredString(params, "cwd");
    if (!fs::u8path(request.cwd).is_absolute()) {
        throw std::invalid_argument("'cwd' must be an absolute path, got '" + request.cwd + "'");
    }
    request.mcpServers = acpMcpServers(field(params, "mcpServers"));
    const std::string instructions = acpSystemPrompt(field(params, "systemPrompt"));
    // Not advertised, so a client that sends them anyway is told rather than ignored.
    if (const json dirs = field(params, "additionalDirectories"); !dirs.is_null() && !(dirs.is_array() && dirs.empty())) {
        throw std::invalid_argument("gaiacpp works in one folder per session and does not take "
                                    "'additionalDirectories'. Start the session in a folder that holds them all.");
    }
    if (const json initial = field(params, "configOptions"); !initial.is_null() && !(initial.is_array() && initial.empty())) {
        throw std::invalid_argument("gaiacpp does not take initial 'configOptions' in 'session/new'. Create the "
                                    "session, then pick the model with 'session/set_config_option'.");
    }

    auto session = std::make_shared<Session>();
    session->instructions = instructions;
    session->id = "gaia-" + wire::randomHex(24);
    // The session outlives its backend, which stops writing before it is gone.
    Session* raw = session.get();
    std::unique_ptr<AcpBackend> backend = factory_(request, [this, raw](const json& event) { onEvent(*raw, event); });
    if (!backend) throw std::runtime_error("The agent for this session could not be started.");
    {
        std::unique_lock<std::mutex> lock(mutex_);
        session->backend = std::move(backend);
        if (!startedCv_.wait_for(lock, options_.startTimeout, [&] { return session->started; })) {
            lock.unlock();
            session.reset();  // off the lock: this waits for the session's thread
            throw std::runtime_error("The agent did not start within " + wire::waitWords(options_.startTimeout) +
                                     ". Check that the model server is running, then start a new session.");
        }
    }
    // Asked once, before any turn runs: the client shows these as the model choices.
    json ids;
    try {
        ids = session->backend->models();
    } catch (const std::exception& e) {
        session.reset();
        throw std::runtime_error(std::string("The model server did not list its models (") + e.what() +
                                 "). Start it, or point gaiacpp at one with --base-url, then start a new session.");
    }
    json result;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        session->modelIds = ids.is_array() ? ids : json::array();
        sessions_[session->id] = session;
        result = {{"sessionId", session->id},
                  {"configOptions", configOptions(*session)},
                  {"models", legacyModels(*session)}};
    }
    respond(id, result);
}

std::shared_ptr<AcpServer::Session> AcpServer::findSession(const json& params) {
    const std::string id = requiredString(params, "sessionId");
    std::lock_guard<std::mutex> lock(mutex_);
    const auto found = sessions_.find(id);
    if (found == sessions_.end()) {
        throw std::invalid_argument("No session '" + id + "' in this process. Start one with 'session/new'.");
    }
    return found->second;
}

void AcpServer::prompt(const json& id, const json& params) {
    const std::shared_ptr<Session> session = findSession(params);
    const std::string text = acpPromptText(field(params, "prompt"), session->instructions);
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (session->op != Session::Op::None) {
            throw std::invalid_argument("This session is still answering. Wait for it to finish, or send "
                                        "'session/cancel' first.");
        }
        session->op = Session::Op::Prompt;
        session->opId = id;
        session->cancelRequested = false;
        session->streamed = false;
        session->retracted = false;
    }
    session->backend->send({{kQueryKey, text}});
}

void AcpServer::setModel(const json& id, const json& params, bool legacy) {
    const std::shared_ptr<Session> session = findSession(params);
    std::string model;
    if (legacy) {
        model = requiredString(params, "modelId");
    } else {
        const std::string option = requiredString(params, "configId");
        if (option != "model") {
            throw std::invalid_argument("gaiacpp has one session option, 'model'; got '" + option + "'.");
        }
        model = requiredString(params, "value");
    }
    const bool plain = !model.empty() && std::none_of(model.begin(), model.end(), [](unsigned char c) {
        return std::isspace(c) || std::iscntrl(c);
    });
    if (!plain) throw std::invalid_argument("A model id has no spaces or control characters, got '" + model + "'.");
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (session->op != Session::Op::None) {
            throw std::invalid_argument("This session is still answering. Change the model once it has finished.");
        }
        session->op = Session::Op::Model;
        session->opId = id;
        session->legacyModelReply = legacy;
    }
    session->backend->send({{kQueryKey, "/model " + model}});
}

void AcpServer::cancel(const json& params) {
    const std::shared_ptr<Session> session = findSession(params);
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (session->op != Session::Op::Prompt) return;
        session->cancelRequested = true;
        // The stop answers every open approval; a late reply from the client is for nothing.
        session->permissions.clear();
    }
    session->backend->send({{kControlKey, "cancel"}});
}

void AcpServer::handleResponse(const json& message) {
    if (!message["id"].is_string()) return;
    const std::string requestId = message["id"].get<std::string>();
    std::shared_ptr<Session> session;
    Permission asked;
    std::string decision = "deny";  // an answer this server can't read is not consent
    {
        std::lock_guard<std::mutex> lock(mutex_);
        for (auto& entry : sessions_) {
            const std::shared_ptr<Session>& candidate = entry.second;
            const auto found = candidate->permissions.find(requestId);
            if (found == candidate->permissions.end()) continue;
            session = candidate;
            asked = found->second;
            candidate->permissions.erase(found);
            break;
        }
        if (!session) return;
        const json outcome = field(field(message, "result"), "outcome");
        const std::string kind = stringField(outcome, "outcome");
        if (kind == "selected") {
            const std::string option = stringField(outcome, "optionId");
            if (option == "allow" || option == "deny" || (option == "always" && asked.offeredAlways)) {
                decision = option;
            }
        } else if (kind == "cancelled") {
            decision = "timeout";
        }
        // A card the turn already closed (the approval timed out) stays as it ended.
        const auto call = std::find_if(session->open.begin(), session->open.end(),
                                       [&](const Call& c) { return c.id == asked.callId; });
        // A folder prompt is no tool: nothing runs after it, so its card ends with the answer.
        if (asked.folderPrompt) {
            if (call != session->open.end()) {
                const bool allowed = decision == "allow" || decision == "always";
                update(*session, {{"sessionUpdate", "tool_call_update"},
                                  {"toolCallId", asked.callId},
                                  {"status", allowed ? "completed" : "failed"}});
                session->open.erase(call);
            }
        } else if (asked.wasRunning && call != session->open.end() &&
                   (decision == "allow" || decision == "always")) {
            update(*session, {{"sessionUpdate", "tool_call_update"},
                              {"toolCallId", asked.callId},
                              {"status", "in_progress"}});
        }
    }
    session->backend->send({{kControlKey, "tool_decision"}, {"decision", decision}, {"confirm_id", asked.confirmId}});
}

void AcpServer::onEvent(Session& s, const json& event) {
    const std::string type = stringField(event, "type");
    std::lock_guard<std::mutex> lock(mutex_);
    if (type == "status") {
        const std::string model = stringField(event, "model_id");
        if (!model.empty()) {
            const bool changed = s.started && model != s.model;
            s.model = model;
            if (!s.started) {
                s.started = true;
                startedCv_.notify_all();
            } else if (changed && s.op != Session::Op::Model) {
                // A "/model" typed as a prompt moved it: the client's picker follows.
                update(s, {{"sessionUpdate", "config_option_update"}, {"configOptions", configOptions(s)}});
            }
        }
        const json retracts = field(event, "retracts_answer");
        if (s.op == Session::Op::Prompt && retracts.is_boolean() && retracts.get<bool>()) s.retracted = s.streamed;
        return;
    }
    if (s.op == Session::Op::None) return;
    if (type == "final") {
        onTerminal(s, event, /*failed=*/false);
    } else if (type == "error") {
        onTerminal(s, event, /*failed=*/true);
    } else if (s.op != Session::Op::Prompt) {
        return;
    } else if (type == "token") {
        std::string delta = stringField(event, "delta");
        if (delta.empty()) return;
        // Text already sent can't be taken back: the next try starts a new paragraph.
        if (s.retracted) {
            delta = "\n\n" + delta;
            s.retracted = false;
        }
        update(s, {{"sessionUpdate", "agent_message_chunk"}, {"content", textContent(delta)}});
        s.streamed = true;
    } else if (type == "reasoning") {
        const std::string delta = stringField(event, "delta");
        if (!delta.empty()) update(s, {{"sessionUpdate", "agent_thought_chunk"}, {"content", textContent(delta)}});
    } else if (type == "tool_call") {
        onToolCall(s, event);
    } else if (type == "tool_result") {
        onToolResult(s, event);
    } else if (type == "needs_confirmation") {
        onConfirmation(s, event);
    }
}

void AcpServer::onToolCall(Session& s, const json& event) {
    const std::string tool = stringField(event, "tool");
    const json args = event.contains("args") ? event["args"] : json::object();
    const std::string narration = stringField(event, "narration");
    const std::string title = narration.empty() ? tool : narration;
    // An approval already showed this call: it starts running now.
    const auto approved = std::find_if(s.open.begin(), s.open.end(),
                                       [&](const Call& c) { return c.awaitingRun && c.tool == tool; });
    if (approved != s.open.end()) {
        approved->awaitingRun = false;
        update(s, {{"sessionUpdate", "tool_call_update"},
                   {"toolCallId", approved->id},
                   {"status", "in_progress"},
                   {"title", title},
                   {"rawInput", args}});
        return;
    }
    Call call;
    call.id = "call-" + std::to_string(++s.nextCall);
    call.tool = tool;
    s.open.push_back(call);
    update(s, {{"sessionUpdate", "tool_call"},
               {"toolCallId", call.id},
               {"title", title},
               {"kind", acpToolKind(tool)},
               {"status", "in_progress"},
               {"rawInput", args}});
}

void AcpServer::onToolResult(Session& s, const json& event) {
    const std::string tool = stringField(event, "tool");
    auto call = std::find_if(s.open.begin(), s.open.end(),
                             [&](const Call& c) { return !c.awaitingRun && c.tool == tool; });
    if (call == s.open.end()) {
        call = std::find_if(s.open.begin(), s.open.end(), [&](const Call& c) { return c.tool == tool; });
    }
    if (call == s.open.end()) return;
    const json data = field(event, "data");
    const std::string status = stringField(data, "status");
    json change = {{"sessionUpdate", "tool_call_update"},
                   {"toolCallId", call->id},
                   {"status", status == "error" || status == "denied" ? "failed" : "completed"},
                   {"rawOutput", data}};
    const std::string preview = stringField(event, "preview");
    if (!preview.empty()) change["content"] = callContent(preview);
    update(s, std::move(change));
    s.open.erase(call);
}

void AcpServer::onConfirmation(Session& s, const json& event) {
    const std::string confirmId = stringField(event, "confirm_id");
    if (confirmId.empty()) return;
    const std::string action = stringField(event, "action");
    const std::string summary = stringField(event, "summary");
    const std::string full = stringField(event, "full_summary");
    const std::string scope = stringField(event, "always_scope");
    const std::string risk = stringField(event, "risk");
    const bool folderPrompt = !event.contains("risk");
    const std::string headline = firstLine(summary);
    const std::string title = headline.empty() ? action : headline;
    const std::string kind = acpToolKind(action, risk);
    const std::string& shown = full.empty() ? summary : full;

    std::string callId;
    const auto running = std::find_if(s.open.rbegin(), s.open.rend(),
                                      [&](const Call& c) { return !c.awaitingRun && c.tool == action; });
    const bool wasRunning = running != s.open.rend();
    if (wasRunning) {
        callId = running->id;
        // Nothing runs until the user answers.
        update(s, {{"sessionUpdate", "tool_call_update"}, {"toolCallId", callId}, {"status", "pending"}});
    } else {
        Call call;
        call.id = "call-" + std::to_string(++s.nextCall);
        call.tool = action;
        call.awaitingRun = true;
        callId = call.id;
        s.open.push_back(call);
        json card = {{"sessionUpdate", "tool_call"},
                     {"toolCallId", callId},
                     {"title", title},
                     {"kind", kind},
                     {"status", "pending"}};
        if (!shown.empty()) card["content"] = callContent(shown);
        update(s, std::move(card));
    }

    json options = json::array();
    options.push_back({{"optionId", "allow"}, {"name", "Allow"}, {"kind", "allow_once"}});
    if (!scope.empty()) {
        options.push_back({{"optionId", "always"}, {"name", "Always allow " + scope}, {"kind", "allow_always"}});
    }
    options.push_back({{"optionId", "deny"}, {"name", "Deny"}, {"kind", "reject_once"}});

    json toolCall = {{"toolCallId", callId}, {"title", title}, {"kind", kind}, {"status", "pending"}};
    if (!shown.empty()) toolCall["content"] = callContent(shown);

    const std::string requestId = "gaia-perm-" + std::to_string(++nextRequest_);
    Permission asked;
    asked.confirmId = confirmId;
    asked.callId = callId;
    asked.folderPrompt = folderPrompt;
    asked.offeredAlways = !scope.empty();
    asked.wasRunning = wasRunning;
    s.permissions[requestId] = asked;

    json request = rpcMessage();
    request["id"] = requestId;
    request["method"] = "session/request_permission";
    request["params"] = {{"sessionId", s.id}, {"toolCall", toolCall}, {"options", options}};
    writeMessage(request);
}

void AcpServer::closeCalls(Session& s, bool failed) {
    for (const auto& call : s.open) {
        const bool unfinished = failed || s.cancelRequested || call.awaitingRun;
        update(s, {{"sessionUpdate", "tool_call_update"},
                   {"toolCallId", call.id},
                   {"status", unfinished ? "failed" : "completed"}});
    }
    s.open.clear();
}

void AcpServer::onTerminal(Session& s, const json& event, bool failed) {
    const std::string detail = stringField(event, "detail");
    if (s.op == Session::Op::Prompt) {
        if (failed) {
            closeCalls(s, /*failed=*/true);
            respondError(s.opId, kInternalError, detail.empty() ? "The turn failed." : detail);
        } else {
            // Without native tool calls the answer is not streamed: it arrives whole here.
            const std::string answer = stringField(event, "answer");
            if (!s.streamed && !answer.empty()) {
                update(s, {{"sessionUpdate", "agent_message_chunk"}, {"content", textContent(answer)}});
            }
            closeCalls(s, /*failed=*/false);
            json result = json::object();
            result["stopReason"] = s.cancelRequested ? "cancelled" : "end_turn";
            if (event.contains("usage")) result["usage"] = acpUsage(event["usage"]);
            respond(s.opId, result);
        }
    } else if (failed) {
        respondError(s.opId, kInvalidParams, detail.empty() ? "The model was not changed." : detail);
    } else if (s.legacyModelReply) {
        respond(s.opId, json::object());
    } else {
        json result = json::object();
        result["configOptions"] = configOptions(s);
        respond(s.opId, result);
    }
    s.op = Session::Op::None;
    s.opId = nullptr;
    s.permissions.clear();
}

// An input stream that blocks for more lines until close(), like a pipe.
class StdioAcpBackend::InBuf : public std::streambuf {
public:
    void push(const std::string& line) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (closed_) return;
        data_ += line;
        data_ += '\n';
        ready_.notify_all();
    }
    void close() {
        std::lock_guard<std::mutex> lock(mutex_);
        closed_ = true;
        ready_.notify_all();
    }

protected:
    int_type underflow() override {
        std::unique_lock<std::mutex> lock(mutex_);
        ready_.wait(lock, [this] { return pos_ < data_.size() || closed_; });
        if (pos_ >= data_.size()) return traits_type::eof();
        current_ = data_[pos_++];
        if (pos_ == data_.size()) {
            data_.clear();
            pos_ = 0;
        }
        setg(&current_, &current_, &current_ + 1);
        return traits_type::to_int_type(current_);
    }

private:
    std::mutex mutex_;
    std::condition_variable ready_;
    std::string data_;
    size_t pos_ = 0;
    bool closed_ = false;
    char current_ = 0;
};

// Hands each complete line the stdio server writes to the sink, as one event.
class StdioAcpBackend::OutBuf : public std::streambuf {
public:
    explicit OutBuf(AcpEventSink sink) : sink_(std::move(sink)) {}

protected:
    int_type overflow(int_type c) override {
        if (traits_type::eq_int_type(c, traits_type::eof())) return traits_type::not_eof(c);
        if (traits_type::to_char_type(c) != '\n') {
            line_.push_back(traits_type::to_char_type(c));
            return c;
        }
        std::string line;
        line.swap(line_);
        try {
            const json event = parseBoundedJsonOrDiscarded(line);
            if (event.is_object()) sink_(event);
        } catch (const std::exception& e) {
            // Thrown into the agent's turn otherwise, which has no use for a transport's failure.
            std::cerr << "[gaiacpp acp] dropped an event: " << e.what() << std::endl;
        }
        return c;
    }

private:
    AcpEventSink sink_;
    std::string line_;
};

StdioAcpBackend::StdioAcpBackend(std::unique_ptr<GaiaAgent> agent, StdioOptions options, AcpEventSink sink)
    : agent_(std::move(agent)),
      inBuf_(std::make_unique<InBuf>()),
      outBuf_(std::make_unique<OutBuf>(std::move(sink))),
      in_(inBuf_.get()),
      out_(outBuf_.get()) {
    if (!agent_) throw std::invalid_argument("StdioAcpBackend needs an agent");
    // The pipe is in this process: the real host is the ACP client, which AcpServer watches.
    options.hostAlive = nullptr;
    options.exitWhenHostGone = false;
    server_ = std::make_unique<StdioServer>(*agent_, in_, out_, std::move(options));
    thread_ = std::thread([this] { server_->run(); });
}

StdioAcpBackend::~StdioAcpBackend() {
    send({{kControlKey, "cancel"}});
    inBuf_->close();
    if (thread_.joinable()) thread_.join();
    server_.reset();  // joins its reader, before the streams and the agent go
}

void StdioAcpBackend::send(const json& message) { inBuf_->push(dumps(message)); }

json StdioAcpBackend::models() { return switchableChatModels(*agent_); }

}  // namespace gaia
