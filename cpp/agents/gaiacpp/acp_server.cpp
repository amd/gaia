// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "acp_server.h"

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <streambuf>
#include <thread>
#include <utility>
#include <vector>

#include <gaia/approval_text.h>
#include <gaia/http_client.h>
#include <gaia/json_utils.h>
#include <gaia/utf8.h>
#include <gaia/media_tools.h>
#include <gaia/session.h>
#include <gaia/types.h>

#include "gaia_agent.h"
#include "wire_util.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

using wire::dumps;

// JSON-RPC and ACP error codes.
constexpr int kParseError = -32700;
constexpr int kInvalidRequest = -32600;
constexpr int kMethodNotFound = -32601;
constexpr int kInvalidParams = -32602;
constexpr int kInternalError = -32603;
constexpr int kResourceNotFound = -32002;

// A request the client got wrong, answered with its JSON-RPC code.
struct AcpError : std::runtime_error {
    AcpError(int code, const std::string& message) : std::runtime_error(message), code(code) {}
    int code;
};

const json& field(const json& params, const char* key) {
    static const json missing;
    return params.is_object() && params.contains(key) ? params[key] : missing;
}

std::string requiredString(const json& params, const char* key) {
    const json& v = field(params, key);
    if (!v.is_string()) {
        throw AcpError(kInvalidParams, std::string("'") + key + "' must be a string" +
                                           (v.is_null() ? ", and it is missing" : ", got " + std::string(v.type_name())));
    }
    return v.get<std::string>();
}

// The session's stdin: lines pushed here are read as from a pipe that stays open until close().
class LinePipe : public std::streambuf {
public:
    void push(const std::string& line) {
        std::lock_guard<std::mutex> lock(m_);
        data_ += line;
        data_ += '\n';
        cv_.notify_all();
    }
    void close() {
        std::lock_guard<std::mutex> lock(m_);
        closed_ = true;
        cv_.notify_all();
    }

protected:
    int_type underflow() override {
        std::unique_lock<std::mutex> lock(m_);
        cv_.wait(lock, [this] { return !data_.empty() || closed_; });
        if (data_.empty()) return traits_type::eof();
        buf_ = std::move(data_);
        data_.clear();
        setg(buf_.data(), buf_.data(), buf_.data() + buf_.size());
        return traits_type::to_int_type(buf_[0]);
    }

private:
    std::mutex m_;
    std::condition_variable cv_;
    std::string data_, buf_;
    bool closed_ = false;
};

// The session's stdout: each complete line goes to `onLine`. StdioServer writes one line at a time.
class LineTap : public std::streambuf {
public:
    explicit LineTap(std::function<void(const std::string&)> onLine) : onLine_(std::move(onLine)) {}

protected:
    int_type overflow(int_type c) override {
        if (!traits_type::eq_int_type(c, traits_type::eof())) put(traits_type::to_char_type(c));
        return traits_type::not_eof(c);
    }
    std::streamsize xsputn(const char* s, std::streamsize n) override {
        for (std::streamsize i = 0; i < n; ++i) put(s[i]);
        return n;
    }

private:
    void put(char c) {
        if (c != '\n') {
            line_ += c;
            return;
        }
        std::string line;
        line.swap(line_);
        onLine_(line);
    }
    std::function<void(const std::string&)> onLine_;
    std::string line_;
};

// ACP's tool kinds, which clients draw icons and cards from.
std::string toolKind(const std::string& tool) {
    const auto has = [&](const char* part) { return tool.find(part) != std::string::npos; };
    if (isShellTool(tool) || has("execute") || has("run_")) return "execute";
    if (has("fetch") || has("download")) return "fetch";
    if (has("search") || has("grep") || has("glob") || has("find")) return "search";
    if (has("delete") || has("remove")) return "delete";
    if (has("move") || has("rename")) return "move";
    if (has("write") || has("edit")) return "edit";
    if (has("read") || has("list") || has("view")) return "read";
    if (has("plan") || has("think")) return "think";
    return "other";
}

json textContent(const std::string& text) {
    return {{"type", "content"}, {"content", {{"type", "text"}, {"text", text}}}};
}

json chunk(const char* kind, const std::string& text) {
    return {{"sessionUpdate", kind}, {"content", {{"type", "text"}, {"text", text}}}};
}

// A card's title: the first line of a longer text, short enough for a header.
std::string firstLine(const std::string& text) {
    std::string line = text.substr(0, text.find('\n'));
    if (line.size() > 120) line = utf8Clip(line, 117) + "...";
    return line;
}

std::string imageExtension(const std::string& mime) {
    if (mime == "image/png") return ".png";
    if (mime == "image/jpeg") return ".jpg";
    if (mime == "image/gif") return ".gif";
    if (mime == "image/webp") return ".webp";
    return "";
}

}  // namespace

struct AcpServer::Impl {
    Impl(std::istream& in, std::ostream& out, AcpOptions options)
        : in_(in), out_(out), options_(std::move(options)) {}

    ~Impl() { closeSession(); }

    // ---- the client's side of the wire ----

    std::ostream& log() { return options_.log ? *options_.log : std::cerr; }

    void note(const std::string& line) {
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp acp] " << line << std::endl;
    }

    void send(json message) {
        message["jsonrpc"] = "2.0";
        if (hostGone_) return;
        bool failed = false;
        {
            std::lock_guard<std::mutex> lock(outMutex_);
            try {
                out_ << dumps(message) << "\n";
                out_.flush();
                failed = !out_;
            } catch (const std::ios_base::failure&) {
                failed = true;
            }
        }
        if (failed) hostLeft();
    }

    void hostLeft() {
        if (hostGone_.exchange(true)) return;
        note("a write to stdout failed: the client left");
        if (options_.exitWhenHostGone) std::_Exit(0);
        pipe_.push(dumps({{"gaia_control", "cancel"}}));
    }

    void reply(const json& id, json result) { send({{"id", id}, {"result", std::move(result)}}); }

    void replyError(const json& id, int code, const std::string& message) {
        send({{"id", id}, {"error", {{"code", code}, {"message", message}}}});
    }

    void update(json body) {
        send({{"method", "session/update"}, {"params", {{"sessionId", sessionId_}, {"update", std::move(body)}}}});
    }

    // ---- requests ----

    void handleLine(const std::string& line) {
        const json msg = parseBoundedJsonOrDiscarded(line);
        if (msg.is_discarded()) {
            replyError(nullptr, kParseError, "A line was not one complete JSON-RPC message. Send one JSON object per line.");
            return;
        }
        if (!msg.is_object()) {
            replyError(nullptr, kInvalidRequest, "A message must be a JSON object.");
            return;
        }
        const bool hasId = msg.contains("id") && !msg["id"].is_null();
        if (!msg.contains("method")) {
            if (hasId) handleResponse(msg);
            return;
        }
        if (!msg["method"].is_string()) {
            if (hasId) replyError(msg["id"], kInvalidRequest, "'method' must be a string.");
            return;
        }
        const std::string method = msg["method"].get<std::string>();
        const json params = msg.contains("params") ? msg["params"] : json::object();
        if (!hasId) {
            if (method == "session/cancel") cancel(params);
            else note("ignored the notification " + method);
            return;
        }
        const json& id = msg["id"];
        try {
            std::optional<json> result = dispatch(method, params, id);
            if (result) reply(id, std::move(*result));
        } catch (const AcpError& e) {
            replyError(id, e.code, e.what());
        } catch (const std::exception& e) {
            replyError(id, kInternalError, e.what());
        }
    }

    // A result to send now, or none when the answer comes once the session's turn ends.
    std::optional<json> dispatch(const std::string& method, const json& params, const json& id) {
        if (method == "initialize") return initialize();
        if (method == "authenticate") {
            throw AcpError(kInvalidParams, "gaiacpp offers no sign-in methods: it runs models through the GAIA "
                                           "model server on this PC, so start a session without authenticating.");
        }
        if (method == "session/new") return openSession(params, "", false);
        if (method == "session/load") return openSession(params, requiredString(params, "sessionId"), true);
        if (method == "session/resume") return openSession(params, requiredString(params, "sessionId"), false);
        if (method == "session/prompt") {
            prompt(params, id);
            return std::nullopt;
        }
        if (method == "session/set_config_option") {
            const std::string option = requiredString(params, "configId");
            if (option != "model") {
                throw AcpError(kInvalidParams, "Unknown option '" + option + "': gaiacpp offers only 'model'.");
            }
            return selectModel(params, requiredString(params, "value"));
        }
        if (method == "session/set_model") {
            selectModel(params, requiredString(params, "modelId"));
            return json::object();
        }
        throw AcpError(kMethodNotFound, "gaiacpp does not handle '" + method + "'.");
    }

    json initialize() {
        return {{"protocolVersion", AcpServer::kProtocolVersion},
                {"agentCapabilities",
                 {{"loadSession", true},
                  {"promptCapabilities", {{"image", true}, {"audio", false}, {"embeddedContext", true}}},
                  {"mcpCapabilities", {{"http", false}, {"sse", false}}},
                  {"sessionCapabilities", {{"resume", json::object()}}}}},
                {"authMethods", json::array()},
                {"agentInfo", {{"name", "gaiacpp"}, {"title", "GAIA"}, {"version", options_.agentVersion}}}};
    }

    json configOptions(const std::string& current) const {
        json values = json::array();
        bool listed = false;
        for (const auto& id : models_) {
            values.push_back({{"value", id}, {"name", id}});
            listed = listed || id == current;
        }
        // The model the agent runs is always one the client can see selected.
        if (!listed && !current.empty()) values.insert(values.begin(), json{{"value", current}, {"name", current}});
        return json::array({{{"id", "model"},
                             {"name", "Model"},
                             {"category", "model"},
                             {"type", "select"},
                             {"currentValue", current},
                             {"options", values}}});
    }

    SessionStore store() const { return options_.sessionsDir.empty() ? SessionStore() : SessionStore(options_.sessionsDir); }

    json openSession(const json& params, const std::string& resumeId, bool replay) {
        if (agent_) {
            throw AcpError(kInvalidParams, "This gaiacpp process already runs session " + sessionId_ +
                                               ". Start another gaiacpp --acp for another session.");
        }
        const std::string cwd = requiredString(params, "cwd");
        const fs::path folder = fs::u8path(cwd);
        std::error_code ec;
        if (!folder.is_absolute() || !fs::is_directory(folder, ec)) {
            throw AcpError(kInvalidParams, "The session folder must be an absolute path to a folder, got '" + cwd + "'.");
        }
        fs::current_path(folder, ec);
        if (ec) throw AcpError(kInvalidParams, "Cannot work in " + cwd + ": " + ec.message());
        const json& servers = field(params, "mcpServers");
        if (servers.is_array() && !servers.empty()) {
            note("the client offered " + std::to_string(servers.size()) +
                 " MCP server(s); gaiacpp --acp does not connect a client's MCP servers yet, so the session runs "
                 "with GAIA's own tools and connectors only");
        }
        std::vector<Message> history;
        if (!resumeId.empty()) {
            const SessionStore saved = store();
            try {
                if (!saved.exists(resumeId)) {
                    throw AcpError(kResourceNotFound, "No saved GAIA session '" + resumeId + "' in " +
                                                          saved.directory() + ". Start a new chat.");
                }
            } catch (const std::invalid_argument& e) {
                throw AcpError(kInvalidParams, std::string("Not a GAIA session id: ") + e.what());
            }
            history = saved.load(resumeId);
        }
        AcpBackend backend = options_.open();
        if (!backend.agent) throw std::logic_error("AcpOptions::open returned no agent");
        try {
            models_.clear();
            for (const auto& id : switchableModels(*backend.agent)) models_.push_back(id.get<std::string>());
        } catch (const std::exception& e) {
            throw AcpError(kInternalError, "The model server at " + redactUrlCredentials(backend.agent->config().baseUrl) +
                                               " did not list its models (" + e.what() +
                                               "). Start GAIA, or run `gaia init` to set it up, then try again.");
        }
        if (!history.empty()) backend.agent->setHistory(history);
        running_ = selected_ = backend.agent->config().modelId;
        sessionId_ = resumeId.empty() ? SessionStore::generateId() + "-" + wire::randomHex(8) : resumeId;
        saved_ = !resumeId.empty();
        folder_ = folder.u8string();
        agent_ = std::move(backend.agent);
        StdioOptions so = std::move(backend.stdio);
        if (!so.log) so.log = options_.log;
        tap_ = std::make_unique<LineTap>([this](const std::string& line) { onEvent(line); });
        pipeIn_ = std::make_unique<std::istream>(&pipe_);
        tapOut_ = std::make_unique<std::ostream>(tap_.get());
        stdio_ = std::make_unique<StdioServer>(*agent_, *pipeIn_, *tapOut_, std::move(so));
        stdioThread_ = std::thread([this] {
            const int code = stdio_->run();
            std::lock_guard<std::mutex> lock(m_);
            stdioDone_ = true;
            // Nothing will answer what still waits.
            for (const auto& w : waiting_) {
                replyError(w.id, kInternalError, "The session's agent stopped (exit code " + std::to_string(code) +
                                                     "). Start a new chat; see gaiacpp's log for why.");
            }
            waiting_.clear();
        });
        if (replay) {
            for (const auto& m : history) {
                if (m.content.empty()) continue;
                if (m.role == MessageRole::USER) update(chunk("user_message_chunk", m.content));
                else if (m.role == MessageRole::ASSISTANT) update(chunk("agent_message_chunk", m.content));
            }
        }
        json result = {{"configOptions", configOptions(selected_)}};
        if (resumeId.empty()) result["sessionId"] = sessionId_;
        return result;
    }

    void requireSession(const json& params) {
        const std::string id = requiredString(params, "sessionId");
        if (!agent_ || id != sessionId_) {
            throw AcpError(kResourceNotFound, "No session '" + id + "' in this process" +
                                                  (agent_ ? " (it runs " + sessionId_ + ")." : ": start one with session/new."));
        }
    }

    // Saved where the agent can open it; the prompt names the path.
    std::string saveImage(const json& block) {
        const std::string mime = field(block, "mimeType").is_string() ? block["mimeType"].get<std::string>() : "";
        const std::string ext = imageExtension(mime);
        if (ext.empty()) {
            throw AcpError(kInvalidParams, "gaiacpp reads PNG, JPEG, GIF and WebP images, got '" + mime + "'.");
        }
        std::string bytes;
        try {
            bytes = MediaTools::base64Decode(requiredString(block, "data"));
        } catch (const std::invalid_argument& e) {
            throw AcpError(kInvalidParams, std::string("An image's data was not base64: ") + e.what());
        }
        const fs::path dir = (options_.attachmentsDir.empty() ? fs::temp_directory_path() / "gaia-acp"
                                                              : fs::u8path(options_.attachmentsDir)) /
                             sessionId_;
        std::error_code ec;
        fs::create_directories(dir, ec);
        const fs::path file = dir / ("image-" + wire::randomHex(8) + ext);
        std::ofstream outFile(file, std::ios::binary);
        outFile.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
        outFile.close();
        if (!outFile) throw std::runtime_error("Could not save an attached image to " + file.u8string());
        return file.u8string();
    }

    std::string promptText(const json& blocks) {
        if (!blocks.is_array()) throw AcpError(kInvalidParams, "'prompt' must be an array of content blocks.");
        std::string text;
        const auto add = [&](const std::string& part) {
            if (part.empty()) return;
            if (!text.empty()) text += "\n\n";
            text += part;
        };
        for (const auto& b : blocks) {
            const std::string type = field(b, "type").is_string() ? b["type"].get<std::string>() : "";
            if (type == "text") {
                add(requiredString(b, "text"));
            } else if (type == "image") {
                add("The user attached an image, saved at: " + saveImage(b));
            } else if (type == "resource_link") {
                const std::string uri = requiredString(b, "uri");
                const std::string name = field(b, "name").is_string() ? b["name"].get<std::string>() : "";
                add("Attached: " + (name.empty() || name == uri ? uri : name + " (" + uri + ")"));
            } else if (type == "resource") {
                const json& r = field(b, "resource");
                if (!field(r, "text").is_string()) {
                    throw AcpError(kInvalidParams, "gaiacpp takes embedded resources as text only; attach a binary "
                                                   "file as a link to it instead.");
                }
                const std::string uri = field(r, "uri").is_string() ? r["uri"].get<std::string>() : "";
                add((uri.empty() ? std::string("Attached text:") : "Contents of " + uri + ":") + "\n" +
                    r["text"].get<std::string>());
            } else {
                throw AcpError(kInvalidParams, "gaiacpp does not take '" + type + "' content in a prompt.");
            }
        }
        if (text.find_first_not_of(" \t\r\n") == std::string::npos) {
            throw AcpError(kInvalidParams, "The prompt has no text.");
        }
        return text;
    }

    void prompt(const json& params, const json& id) {
        requireSession(params);
        const std::string text = promptText(field(params, "prompt"));
        std::lock_guard<std::mutex> lock(m_);
        if (stdioDone_) throw AcpError(kInternalError, "The session's agent has stopped. Start a new chat.");
        if (turnRunning_) {
            throw AcpError(kInvalidParams, "A turn is already running in this session: wait for it to end, or "
                                           "send session/cancel.");
        }
        // Saved before the turn runs too: a client may kill the process mid-turn and resume next message.
        if (!saved_) {
            try {
                store().save(sessionId_, agent_->history(), folder_);
            } catch (const std::exception& ex) {
                throw AcpError(kInternalError, "Could not save session " + sessionId_ + ", so the chat could not "
                                               "continue past this message: " + ex.what());
            }
            saved_ = true;
        }
        turnRunning_ = true;
        cancelRequested_ = false;
        calls_.clear();
        if (selected_ != running_) {
            waiting_.push_back({Waiter::SwitchThenPrompt, id, text});
            pipe_.push(dumps({{"gaia_query", "/model " + selected_}}));
            return;
        }
        waiting_.push_back({Waiter::Prompt, id, ""});
        pipe_.push(dumps({{"gaia_query", text}}));
    }

    // Checked against the models listed when the session opened, and switched to when the next
    // turn starts: a client may select every model in turn just to read their options.
    json selectModel(const json& params, const std::string& model) {
        requireSession(params);
        std::lock_guard<std::mutex> lock(m_);
        if (model != running_ && std::find(models_.begin(), models_.end(), model) == models_.end()) {
            throw AcpError(kInvalidParams, "Unknown model '" + model + "': pick one of the models this session lists.");
        }
        selected_ = model;
        return {{"configOptions", configOptions(selected_)}};
    }

    void cancel(const json& params) {
        if (!field(params, "sessionId").is_string() || params["sessionId"] != sessionId_) {
            note("ignored session/cancel for a session this process does not run");
            return;
        }
        std::lock_guard<std::mutex> lock(m_);
        if (!turnRunning_) return;
        cancelRequested_ = true;
        pipe_.push(dumps({{"gaia_control", "cancel"}}));
    }

    // An answer to a request this server sent: only approvals are asked.
    void handleResponse(const json& msg) {
        const json& id = msg["id"];
        std::string confirmId;
        {
            std::lock_guard<std::mutex> lock(m_);
            const auto it = id.is_string() ? permissions_.find(id.get<std::string>()) : permissions_.end();
            if (it == permissions_.end()) {
                note("ignored a response to a request this server did not send: " + dumps(id));
                return;
            }
            confirmId = it->second;
            permissions_.erase(it);
        }
        // Unanswered is not the user's no: an error or a cancelled request counts as no answer.
        std::string decision = "timeout";
        const json& outcome = field(field(msg, "result"), "outcome");
        if (msg.contains("error")) {
            note("the client could not ask for approval: " + dumps(msg["error"]));
        } else if (field(outcome, "outcome") == "selected") {
            const json& option = field(outcome, "optionId");
            decision = option == "allow" || option == "always" ? option.get<std::string>() : "deny";
            if (decision == "deny" && option != "deny") note("unknown approval option " + dumps(option) + ": denied");
        }
        pipe_.push(dumps({{"gaia_control", "tool_decision"}, {"decision", decision}, {"confirm_id", confirmId}}));
    }

    // ---- the session's events ----

    struct Waiter {
        enum Kind { Prompt, SwitchThenPrompt } kind;
        json id;
        std::string text;  // SwitchThenPrompt: the turn to run once the model is switched
    };
    struct Call {
        std::string id, tool, title;
        json args;
        bool done = false;
    };

    // Never throws: the session's writer would read an exception as a broken stdout.
    void onEvent(const std::string& line) {
        try {
            const json e = json::parse(line);
            const std::string type = e.value("type", "");
            std::lock_guard<std::mutex> lock(m_);
            if (type == "final" || type == "error") {
                finish(e);
                return;
            }
            if (!turnRunning_) return;
            if (type == "token") {
                // Shown live as a draft: the accepted answer is sent at the end, since an answer check
                // can send a streamed answer back and a client keeps every chunk it got.
                const std::string delta = e.value("delta", "");
                if (!delta.empty()) update(chunk("agent_thought_chunk", delta));
            } else if (type == "tool_call") {
                startCall(e.value("tool", ""), e.contains("args") ? e["args"] : json::object(),
                          e.value("narration", ""));
            } else if (type == "tool_result") {
                endCall(e);
            } else if (type == "needs_confirmation") {
                askApproval(e);
            }
        } catch (const std::exception& ex) {
            note(std::string("could not pass on an event: ") + ex.what());
        }
    }

    Call& startCall(const std::string& tool, const json& args, const std::string& title) {
        calls_.push_back({"call-" + std::to_string(++callCount_), tool, title.empty() ? tool : title, args});
        json body = {{"sessionUpdate", "tool_call"},
                     {"toolCallId", calls_.back().id},
                     {"title", calls_.back().title},
                     {"kind", toolKind(tool)},
                     {"status", "in_progress"},
                     {"rawInput", args}};
        if (args.is_object() && args.contains("path") && args["path"].is_string()) {
            body["locations"] = json::array({{{"path", args["path"]}}});
        }
        update(std::move(body));
        return calls_.back();
    }

    Call* openCall(const std::string& tool) {
        for (auto it = calls_.rbegin(); it != calls_.rend(); ++it) {
            if (!it->done && (tool.empty() || it->tool == tool)) return &*it;
        }
        return nullptr;
    }

    void endCall(const json& e) {
        Call* call = openCall(e.value("tool", ""));
        if (!call) {
            note("a tool result with no tool call open: " + e.value("tool", ""));
            return;
        }
        call->done = true;
        const json& data = field(e, "data");
        const std::string status = field(data, "status").is_string() ? data["status"].get<std::string>() : "";
        const bool failed = status == "error" || status == "denied" ||
                            (field(data, "error").is_string() && !data["error"].get<std::string>().empty());
        json body = {{"sessionUpdate", "tool_call_update"},
                     {"toolCallId", call->id},
                     {"status", failed ? "failed" : "completed"},
                     {"rawOutput", data}};
        const std::string preview = e.value("preview", "");
        if (!preview.empty()) body["content"] = json::array({textContent(preview)});
        update(std::move(body));
    }

    void askApproval(const json& e) {
        const std::string action = e.value("action", "");
        // The card belongs to the call that asked: the tool's own, or the one asking to open a folder.
        Call* call = openCall(action == kPathAccessPrompt ? "" : action);
        if (!call) call = &startCall(action, json::object(), firstLine(e.value("summary", action)));
        const std::string request = "gaia-approval-" + std::to_string(++requestCount_);
        permissions_[request] = e.value("confirm_id", "");
        const std::string summary = e.value("full_summary", e.value("summary", ""));
        json options = json::array({{{"optionId", "allow"}, {"name", "Allow once"}, {"kind", "allow_once"}}});
        if (e.contains("always_scope") && e["always_scope"].is_string()) {
            options.push_back({{"optionId", "always"},
                               {"name", "Always allow " + e["always_scope"].get<std::string>()},
                               {"kind", "allow_always"}});
        }
        options.push_back({{"optionId", "deny"}, {"name", "Deny"}, {"kind", "reject_once"}});
        send({{"id", request},
              {"method", "session/request_permission"},
              {"params",
               {{"sessionId", sessionId_},
                {"toolCall",
                 {{"toolCallId", call->id},
                  {"title", call->title},
                  {"kind", toolKind(call->tool)},
                  {"status", "pending"},
                  {"rawInput", call->args},
                  {"content", json::array({textContent(summary)})}}},
                {"options", options}}}});
    }

    // The terminal event of the oldest request still waiting.
    void finish(const json& e) {
        if (waiting_.empty()) {
            note("a " + e.value("type", "") + " event with no request waiting for it");
            return;
        }
        const Waiter w = waiting_.front();
        waiting_.pop_front();
        const bool error = e.value("type", "") == "error";
        if (w.kind == Waiter::SwitchThenPrompt) {
            if (error || cancelRequested_) {
                turnRunning_ = false;
                selected_ = running_;
                if (cancelRequested_) {
                    cancelRequested_ = false;
                    reply(w.id, {{"stopReason", "cancelled"}});
                } else {
                    replyError(w.id, kInvalidParams, e.value("detail", "The model was not changed."));
                }
                return;
            }
            running_ = selected_;
            waiting_.push_front({Waiter::Prompt, w.id, ""});
            pipe_.push(dumps({{"gaia_query", w.text}}));
            return;
        }
        turnRunning_ = false;
        const bool cancelled = cancelRequested_;
        cancelRequested_ = false;
        for (auto& c : calls_) {
            if (c.done) continue;
            c.done = true;
            update({{"sessionUpdate", "tool_call_update"}, {"toolCallId", c.id}, {"status", "failed"}});
        }
        // Saved before the reply: a client may end the process as soon as it has the turn's answer.
        try {
            store().save(sessionId_, agent_->history(), folder_);
        } catch (const std::exception& ex) {
            note("the turn ended, but session " + sessionId_ + " could not be saved, so it can't be resumed: " +
                 ex.what());
        }
        if (error && !cancelled) {
            replyError(w.id, kInternalError, e.value("detail", "The turn failed."));
            return;
        }
        const std::string answer = error ? "" : e.value("answer", "");
        if (!answer.empty()) update(chunk("agent_message_chunk", answer));
        json result = {{"stopReason", cancelled ? "cancelled" : "end_turn"}};
        const json& u = field(e, "usage");
        if (u.is_object()) {
            const long long in = u.value("input_tokens", 0LL), out = u.value("tokens", 0LL);
            if (in > 0 || out > 0) {
                result["usage"] = {{"inputTokens", in}, {"outputTokens", out}, {"totalTokens", in + out}};
            }
        }
        reply(w.id, std::move(result));
    }

    void closeSession() {
        pipe_.close();
        if (stdioThread_.joinable()) stdioThread_.join();
        stdio_.reset();
        agent_.reset();
    }

    std::istream& in_;
    std::ostream& out_;
    AcpOptions options_;
    std::mutex outMutex_, logMutex_;
    std::atomic<bool> hostGone_{false};

    // The session. Set up once, by the reader thread, before its StdioServer starts.
    std::string sessionId_, folder_;
    std::string running_;   // the model the agent runs
    std::string selected_;  // the model the client picked, switched to when its next turn starts
    bool saved_ = false;  // on disk, so a later process can resume it
    std::vector<std::string> models_;
    std::unique_ptr<GaiaAgent> agent_;
    LinePipe pipe_;
    std::unique_ptr<LineTap> tap_;
    std::unique_ptr<std::istream> pipeIn_;
    std::unique_ptr<std::ostream> tapOut_;
    std::unique_ptr<StdioServer> stdio_;
    std::thread stdioThread_;

    // Shared between the reader and the session's writers.
    std::mutex m_;
    std::deque<Waiter> waiting_;
    bool turnRunning_ = false;
    bool cancelRequested_ = false;
    bool stdioDone_ = false;
    std::vector<Call> calls_;
    std::map<std::string, std::string> permissions_;  // our request id -> the card's confirm_id
    int callCount_ = 0;
    int requestCount_ = 0;
};

AcpServer::AcpServer(std::istream& in, std::ostream& out, AcpOptions options)
    : impl_(std::make_unique<Impl>(in, out, std::move(options))) {
    if (!impl_->options_.open) throw std::invalid_argument("AcpOptions::open is required");
}

AcpServer::~AcpServer() = default;

int AcpServer::run() {
    for (std::string line; std::getline(impl_->in_, line);) {
        if (line.find_first_not_of(" \t\r") == std::string::npos) continue;
        impl_->handleLine(line);
        if (impl_->hostGone_) break;
    }
    // Queued work still ends; nobody is left to approve anything.
    impl_->closeSession();
    return 0;
}

}  // namespace gaia
