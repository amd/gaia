// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gaia/claude_compat.h>
#include "stdio_server.h"
#include "workspace_command.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <limits>
#include <set>
#include <stdexcept>
#include <utility>
#include <vector>

#include <gaia/approval_text.h>
#include <gaia/console.h>
#include <gaia/file_tools.h>
#include <gaia/history_summary.h>
#include <gaia/http_client.h>
#include <gaia/json_event_handler.h>
#include <gaia/json_utils.h>
#include <gaia/lemonade_client.h>
#include <gaia/memory_store.h>
#include <gaia/secrets.h>
#include <gaia/shell_audit.h>
#include <gaia/shell_guard.h>
#include <gaia/workspace.h>

#include "bash_tools.h"
#include "cli_setup.h"
#include "delegation.h"
#include "gaia_agent.h"
#include "gaia_setup.h"
#include "path_utils.h"
#include "text_util.h"
#include "question.h"
#include "wire_util.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

using wire::dumps;

const char* const kQueryKey = "gaia_query";
const char* const kControlKey = "gaia_control";
const std::string kClearQuery("\0gaia:clear_conversation\0", 25);
const std::string kMemoryDumpQuery("\0gaia:memory_dump\0", 18);
const std::string kWarmUpQuery("\0gaia:warm_up\0", 14);
constexpr int kStatusProbeSeconds = 3;

// The field as a string, "" when absent; a value of another type is a malformed message.
std::string controlString(const json& message, const char* key) {
    if (!message.contains(key) || message[key].is_null()) return "";
    if (!message[key].is_string()) {
        throw std::invalid_argument(std::string("'") + key + "' must be a string, got " + message[key].type_name());
    }
    return message[key].get<std::string>();
}

bool controlFlag(const json& message, const char* key) {
    if (!message.contains(key) || !message[key].is_boolean()) {
        throw std::invalid_argument(std::string("'") + key + "' must be true or false");
    }
    return message[key].get<bool>();
}

std::vector<std::string> splitList(const std::string& s, char sep) {
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= s.size()) {
        const size_t end = s.find(sep, start);
        const std::string part = s.substr(start, end == std::string::npos ? std::string::npos : end - start);
        if (!part.empty()) out.push_back(part);
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return out;
}

// The field, which must be there and a string.
std::string requiredString(const json& message, const char* key) {
    if (!message.contains(key)) throw std::invalid_argument(std::string("'") + key + "' is missing");
    if (!message[key].is_string()) {
        throw std::invalid_argument(std::string("'") + key + "' must be a string, got " + message[key].type_name());
    }
    return message[key].get<std::string>();
}

// Set while this thread is inside a post, so its "waiting" notice follows the acknowledgement.
thread_local bool tPosting = false;
thread_local bool tWaitingSeen = false;

bool isHidden(const std::string& part) { return part.size() > 1 && part[0] == '.' && part != ".."; }

// A home folder or a drive root holds everything the user owns.
bool tooBroad(const fs::path& root) {
    std::error_code ec;
    const fs::path real = fs::weakly_canonical(root, ec);
    if (ec) return true;
    if (!real.has_relative_path()) return true;
    const std::string home = getEnvVar("USERPROFILE", getEnvVar("HOME"));
    return !home.empty() && pathKey(real) == pathKey(fs::u8path(home));
}

// The library's stdio events, plus the step lines --dev adds.
class StdioEvents : public JsonEventOutputHandler {
public:
    StdioEvents(JsonEventOptions options, bool dev) : JsonEventOutputHandler(std::move(options)), dev_(dev) {}

    void printStepHeader(int step, int limit) override {
        if (dev_) printInfo("Step " + std::to_string(step) + " of " + std::to_string(limit));
    }
    void printStateInfo(const std::string& m) override {
        if (dev_) printInfo(m);
    }

private:
    const bool dev_;
};

}  // namespace

std::string cloudProviderOf(const std::string& modelId) {
    const size_t dot = modelId.find('.');
    if (dot == std::string::npos || dot + 1 >= modelId.size()) return "";
    const std::string provider = modelId.substr(0, dot);
    return provider == "fireworks" || provider == "amd" ? provider : "";
}

void applyStdioModel(AgentConfig& cfg, const std::string& modelId, NativeToolCalls launchMode, bool cloud) {
    cfg.modelId = modelId;
    // Cloud models behind Lemonade speak native tool calls.
    if (modelId.rfind("fireworks.", 0) == 0 || (cloud && launchMode != NativeToolCalls::Never)) {
        cfg.nativeToolCalls = NativeToolCalls::Always;
    } else {
        cfg.nativeToolCalls = launchMode;
    }
    // Under Auto only the turn knows: it asks the server about a model GAIA doesn't list.
    cfg.streaming = cfg.nativeToolCalls != NativeToolCalls::Never;
    cfg.streamNativeOnly = true;
}

std::string workingFolderUtf8() {
    std::error_code ec;
    return fs::current_path(ec).u8string();
}

std::string workspaceGrantRoot(const std::string& folder) {
    if (folder.empty() || folder.find('\0') != std::string::npos) return {};
    const auto root = fs::u8path(folder);
    if (!root.is_absolute()) return {};
    std::error_code ec;
    const auto real = fs::canonical(root, ec);
    if (ec || !fs::is_directory(real, ec) || ec || tooBroad(real)) return {};
    return real.u8string();
}

bool editIsInside(const std::string& target, const std::vector<std::string>& roots) {
    // Judged where the write lands, past every link and junction, even one to a file not there yet.
    if (target.find('\0') != std::string::npos) return false;
    const std::string landing = resolveWriteTarget(target);
    if (landing.empty()) return false;
    const fs::path resolved = fs::u8path(landing);
    // The name as given too: a server list may be a link to a file with another name.
    if (landsWhereCodeRuns(resolved) || listsMcpServers(fs::u8path(target))) return false;
    const std::string key = pathKey(resolved);
    for (const auto& r : roots) {
        const fs::path root = fs::u8path(r);
        // A replaced directory must not redirect a saved grant through a new symlink.
        if (workspaceGrantRoot(r) != r) continue;
        const std::string rootKey = pathKey(root);
        if (key.size() <= rootKey.size() + 1 || key.compare(0, rootKey.size(), rootKey) != 0 ||
            key[rootKey.size()] != '/') {
            continue;
        }
        const std::vector<std::string> parts = splitList(key.substr(rootKey.size() + 1), '/');
        return std::none_of(parts.begin(), parts.end(), isHidden);
    }
    return false;
}

bool acceptsEdit(const std::string& tool, const json& args, const std::vector<std::string>& roots) {
    if (args.contains("from_document")) return false;
    // A shipped skill's call that only adds files here; GAIA's own check of the call sets the list.
    if (tool == "run_skill_tool") {
        const json files = cardCall(tool, args).args.value("_new_files", json::array());
        return files.is_array() && !files.empty() &&
               std::all_of(files.begin(), files.end(), [&](const json& file) {
                   return file.is_string() && editIsInside(file.get<std::string>(), roots);
               });
    }
    if (tool == kWriteFilesPrompt) {
        if (!args.is_object() || !args.contains("files") || !args["files"].is_array()) return false;
        const json& files = args["files"];
        return !files.empty() && std::all_of(files.begin(), files.end(), [&](const json& file) {
            return acceptsEdit("file_write", file, roots);
        });
    }
    if (tool != "file_write" && tool != "file_edit") return false;
    if (!args.is_object() || !args.contains("path") || !args["path"].is_string()) return false;
    return editIsInside(paths::expandUser(args["path"].get<std::string>()), roots);
}

const std::vector<std::string>& StdioServer::eventTypes() {
    static const std::vector<std::string> types = {"status", "token", "tool_call", "tool_result",
                                                   "needs_confirmation", "needs_input", "final", "error", "context_usage"};
    return types;
}

const std::vector<std::string>& StdioServer::controlVerbs() {
    static const std::vector<std::string> verbs = {"tool_decision", "full_access", "accept_edits", "workspace",
                                                   "cancel", "clear_history"};
    return verbs;
}

const std::vector<std::string>& StdioServer::hostVerbs() {
    static const std::vector<std::string> verbs = {
        "question_answer", "post_event", "process_events", "load_skill", "unload_skill", "list_tools",
        "reindex_file", "stop_watching", "skill_levels"};
    return verbs;
}

std::string StdioServer::surfaceFromEnv() {
    const std::string given = detail::trimAllSpace(getEnvVar("GAIA_AGENT_SURFACE"));
    if (given.empty()) return "tui";
    for (const char* known : {"agent_ui", "cli", "messaging", "tui"}) {
        if (given == known) return given;
    }
    throw std::invalid_argument("GAIA_AGENT_SURFACE='" + given +
                                "' is not a front-end this agent serves; set it to agent_ui, cli, messaging or tui, "
                                "or unset it for the terminal app.");
}

const std::vector<std::string>& StdioServer::decisions() {
    static const std::vector<std::string> answers = {"allow", "deny", "always", "timeout"};
    return answers;
}

const std::vector<std::string>& StdioServer::hostDecisions() {
    static const std::vector<std::string> answers = {"always_changes"};
    return answers;
}

StdioServer::StdioServer(GaiaAgent& agent, std::istream& in, std::ostream& out, StdioOptions options)
    : agent_(agent),
      in_(in),
      out_(out),
      options_(std::move(options)),
      grants_(std::make_shared<AllowedToolsStore>("")),
      fullAccess_(options_.fullAccess),
      acceptEdits_(options_.acceptEdits),
      workspace_(options_.workspace) {
    if (options_.editRoots.empty()) options_.editRoots.push_back(workingFolderUtf8());
    for (auto& root : options_.editRoots) root = workspaceGrantRoot(root);
    if (workspace_ && options_.editRoots.front().empty())
        throw std::invalid_argument("--workspace needs a project folder, not a home folder or drive root");
    if (options_.confirmTimeout.count() <= 0) {
        throw std::invalid_argument("confirmTimeout must be above 0 ms, got " +
                                    std::to_string(options_.confirmTimeout.count()));
    }
    // The terminal UI starts this program itself, so its user has no --max-tokens to pass.
    AgentConfig cfg = agent_.config();
    cfg.replyLimitRemedy = GaiaAgent::kChatReplyLimitRemedy;
    agent_.setConfig(cfg);
    if (options_.questions) {
        if (options_.apiRequest) throw std::invalid_argument("API requests cannot answer questions");
        agent_.toolRegistry().registerTool(questionTool(options_.confirmTimeout,
            [this](const json& args, const json& card, std::chrono::milliseconds wait) {
                return askQuestion(args, card, wait);
            }));
    }
    if (!options_.apiRequest) {
        agent_.setSandboxExecutor([this](const ToolInfo&, const json& args) -> std::optional<json> {
            {
                std::lock_guard<std::mutex> lock(mutex_);
                if (!workspace_ || fullAccess_ || cancelled_ || inputClosed_ || hostGone_) return std::nullopt;
            }
            return runWorkspaceCommand(args, agent_.shellFolderNow(), options_.editRoots);
        });
    }
}

StdioServer::~StdioServer() {
    agent_.setSkillFullAccess({});
    agent_.setFullAccessCheck({});
    if (options_.questions) agent_.toolRegistry().removeTool("request_user_input");
    agent_.setSandboxExecutor({});
    if (reader_.joinable()) reader_.join();
}

std::ostream& StdioServer::log() { return options_.log ? *options_.log : std::cerr; }

void StdioServer::write(const json& event) {
    const std::string type = event.value("type", "");
    const auto& known = eventTypes();
    const bool embedderOnly = type == "reasoning" && options_.reasoningDeltas;  // never sent to the TUI
    if (!embedderOnly && std::find(known.begin(), known.end(), type) == known.end()) {
        throw std::logic_error("gaiacpp --stdio tried to write a '" + type + "' event, which the TUI can't read");
    }
    // Before the line goes out, so a host that has already left still finds the turn's outcome on disk.
    listing([&event](SessionIndex& index) { index.observe(event); });
    if (hostGone_) return;
    json sent = event;
    const std::string tool = type == "tool_result" ? event.value("tool", "")
                             : type == "needs_confirmation" ? event.value("action", "") : "";
    if (isShellTool(tool)) {
        if (type == "needs_confirmation" && inWords_.is_object()) {
            sent["in_words"] = inWords_;
            // A card with only an exact "always" was flagged, or is no one plain command.
            if (event.contains("always_exact")) sent["in_words"]["show_command"] = true;
        }
        if (const json skill = agent_.skillCard(); skill.is_object()) {
            sent["skill"] = skill;
            const bool named = event.contains("always_scope") && !event.contains("always_exact");
            if (named && skill.contains("always_label")) sent["always_scope"] = skill["always_label"];
            if (type == "needs_confirmation" && skill.contains("always_changes_label")) {
                sent["changes_scope"] = skill["always_changes_label"];
            }
        }
    }
    bool failed = false;
    {
        std::lock_guard<std::mutex> lock(outMutex_);
        try {
            out_ << dumps(sent) << "\n";
            out_.flush();
            failed = !out_;
        } catch (const std::ios_base::failure&) {
            failed = true;
        }
    }
    if (failed) hostLeft("a write to stdout failed");
}

void StdioServer::listing(const std::function<void(SessionIndex&)>& update) {
    if (!index_) return;
    try {
        update(*index_);
    } catch (const std::exception& e) {
        {
            std::lock_guard<std::mutex> lock(logMutex_);
            log() << "[gaiacpp] could not update session listing " << index_->metaPath() << ": " << e.what() << std::endl;
        }
        // The notice is itself an event the listing would follow: said once per failure, not in a loop.
        if (listingFailing_.exchange(true)) return;
        write({{"type", "status"},
               {"message", std::string("Could not save this session's listing (") + e.what() +
                               "); /sessions may show it out of date."}});
        listingFailing_ = false;
    }
}

void StdioServer::recordTurn(size_t before) {
    const std::vector<Message> all = agent_.history();
    const size_t removed = agent_.messagesRemovedLastTurn();
    std::vector<Message> turn;
    for (size_t i = (std::min)(before - (std::min)(before, removed), all.size()); i < all.size(); ++i) {
        Message m = all[i];
        // Kept as said: the summary of older turns and that moment's folder and clock are rebuilt on reopening.
        if (turn.empty() && m.role == MessageRole::USER) m.content = history_summary::userWords(m.content);
        turn.push_back(std::move(m));
    }
    if (turn.empty()) transcript_->discardPending();
    else transcript_->record(turn);
}

void StdioServer::hostLeft(const std::string& why) {
    if (hostGone_.exchange(true)) return;
    {
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp] the host left (" << why << "): stopping" << std::endl;
    }
    // A model call or a tool in flight can't be interrupted, and nobody is left to read its result.
    if (options_.exitWhenHostGone) {
        releaseAllScratchDirs();
        std::_Exit(0);
    }
    std::lock_guard<std::mutex> lock(mutex_);
    cancelInFlightLocked("the host left");
    queue_.clear();
    queue_.push_back({Item::Stop, ""});
    queueCv_.notify_all();
    doneCv_.notify_all();
}

// After stdin closes, notice a host that is gone without waiting for the next write to fail.
void StdioServer::watchHost() {
    if (!options_.hostAlive) return;
    for (;;) {
        {
            std::unique_lock<std::mutex> lock(mutex_);
            if (doneCv_.wait_for(lock, std::chrono::milliseconds(200), [this] { return finished_ || hostGone_; })) {
                return;
            }
        }
        if (!options_.hostAlive()) {
            hostLeft("stdin and stdout are both closed");
            return;
        }
    }
}

namespace {
/// The status ping's reason for an HttpError, in the vocabulary gaiapy shares
/// (see #11159). Empty for a case it does not recognise, so no field is sent.
std::string lemonadeStatusOf(const HttpError& e) {
    switch (e.transport()) {
        case TransportFailure::BadAddress:
            return "bad-address";
        case TransportFailure::ConnectFailed:
            // A refused connection, an unresolved host and no route look alike,
            // so this can't claim the server is stopped.
            return "unreachable";
        case TransportFailure::Timeout:
            return "unresponsive";
        case TransportFailure::Dropped:  // these two: only a streamed reply, never a status ping
        case TransportFailure::EndedEarly:
        case TransportFailure::None:
            break;
    }
    if (e.status() == 401 || e.status() == 403) return "unauthorized";
    if (e.status() >= 500) return "server-error";
    return "";
}
}  // namespace

json StdioServer::statusEvent() {
    const AgentConfig cfg = agent_.config();
    const std::string provider = cfg.baseUrl == kClaudeEndpoint ? "claude" : cloudProviderOf(cfg.modelId);
    const LemonadeClient lc(LemonadeClientConfig{cfg.baseUrl});
    const std::string base = lc.displayUrl();
    json skillCommands = json::array();
    for (const auto& [name, description] : agent_.availableSkillCommands()) {
        skillCommands.push_back({{"name", name}, {"description", description}});
    }
    json event = {{"type", "status"},
                  {"message", ""},
                  {"model_id", cfg.modelId},
                  {"model_display", cfg.modelId},
                  {"model_backend", provider.empty() ? "lemonade" : provider},
                  {"model_remote", !provider.empty()},
                  {"lemonade_reachable", false},
                  {"lemonade_base_url", base},
                  {"agent_version", options_.agentVersion},
                  {"gaia_version", options_.agentVersion},
                  {"skills", std::move(skillCommands)},
                  {"skill_controls", true},
                  {"document_controls", documentControls()},
                  {"tool_catalog", true},
                  {"permission_modes", json::array({"ask", "accept_edits", "workspace", "full_access"})},
                  {"commands_ask", workspaceCommandsAsk()},
                  {"capabilities", {{"skill_access", GaiaAgent::skillCapabilities()}}}};
    if (provider == "claude") return event;  // No Lemonade health endpoint.
    // Its own short-lived client: a server that doesn't answer must not hold up the first line.
    try {
        HttpClientConfig hc;
        hc.baseUrl = lc.baseUrl();
        hc.timeoutSec = kStatusProbeSeconds;
        hc.connectTimeoutSec = kStatusProbeSeconds;
        if (!cfg.apiKey.empty()) hc.defaultHeaders.insert(apiKeyHeaderFor(cfg.apiKey, cfg.apiKeyHeader));
        hc.urlSignIn = cfg.apiKey.empty() || cfg.apiKeyHeader.empty();
        HttpClient http(hc);
        const bool lemonade = base.size() >= 7 && base.compare(base.size() - 7, 7, "/api/v1") == 0;
        const json health = parseBoundedJsonOrDiscarded(http.get(lemonade ? "/health" : "/models").body);
        event["lemonade_reachable"] = true;
        event["lemonade_status"] = "ok";
        if (provider.empty()) {
            const std::string resolved = agent_.resolveCloudProvider(cfg);
            if (!resolved.empty()) {
                event["model_backend"] = resolved;
                event["model_remote"] = true;
            }
        }
        if (health.is_object() && health.contains("version") && health["version"].is_string()) {
            event["lemonade_version"] = health["version"];
        }
    } catch (const HttpError& e) {
        // A typed reason, so the TUI can say a key was rejected or the server is
        // busy instead of showing one down chip for everything (#11163).
        const std::string status = lemonadeStatusOf(e);
        if (!status.empty()) event["lemonade_status"] = status;
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp] the model server at " << base << " did not answer: " << e.what() << std::endl;
    } catch (const std::exception& e) {
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp] the model server at " << base << " did not answer: " << e.what() << std::endl;
    }
    return event;
}

void StdioServer::cancelInFlightLocked(const std::string& why) {
    if (!inFlight_) return;
    cancelled_ = true;
    agent_.requestCancel();
    refuseOpenApprovals();
    std::lock_guard<std::mutex> lock(logMutex_);
    log() << "[gaiacpp] stopping the running turn: " << why << std::endl;
}

// Nobody will answer: an open card ends as unanswered, which is not the user's no.
void StdioServer::refuseOpenApprovals() {
    events_->answerConfirmation("", "timeout");
    questionCv_.notify_all();
}

json StdioServer::askQuestion(const json& args, const json& card, std::chrono::milliseconds wait) {
    std::unique_lock<std::mutex> lock(mutex_);
    if (!interactiveQuery_ || !inFlight_ || cancelled_ || inputClosed_ || hostGone_ || !questionId_.empty())
        return {{"status", "error"}, {"error", "No one is available to answer this question"}};
    questionId_ = card.at("request_id").get<std::string>();
    reply_.reset();
    lock.unlock();
    agent_.releaseNpu();
    write(card);
    const auto asked = std::chrono::steady_clock::now();
    lock.lock();
    const auto deadline = std::chrono::steady_clock::now() + wait;
    // Host cancellation and EOF notify directly. Also observe the agent's own time budget.
    while (!reply_ && !cancelled_ && !inputClosed_ && !hostGone_ && agent_.stopReason().empty()) {
        const auto now = std::chrono::steady_clock::now();
        if (now >= deadline) break;
        questionCv_.wait_until(lock, std::min(deadline, now + std::chrono::milliseconds(100)));
    }
    agent_.recordQuestionWait(asked);
    questionId_.clear();
    auto answer = std::move(reply_);
    reply_.reset();
    if (cancelled_ || !answer || answer->empty()) {
        if (!args.value("continue_if_no_response", true)) cancelInFlightLocked("no reply to the question");
        return unansweredQuestion(args);
    }
    return {{"status", "success"}, {"answer", *answer}};
}

json StdioServer::inboxStatus(const std::string& state, const std::string& message) {
    return {{"type", "status"}, {"message", message}, {"event_inbox", state}};
}

void StdioServer::eventsWaiting() {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        // Said after the terminal event, and only if the turn left them waiting.
        if (inFlight_) {
            waitingOwed_ = true;
            return;
        }
    }
    write(inboxStatus("waiting", "Events are waiting and no turn is running. Send {\"gaia_control\": "
                                 "\"process_events\"} to run a turn on them, or they go with the next query."));
}

void StdioServer::postEvent(const json& message) {
    json ack;
    tWaitingSeen = false;
    {
        struct Posting {
            Posting() { tPosting = true; }
            ~Posting() { tPosting = false; }
        } posting;
        try {
            const std::string source = requiredString(message, "source");
            if (agent_.postEvent(source, requiredString(message, "payload"))) {
                ack = inboxStatus("queued", "Event from " + source + " queued.");
            } else {
                ack = inboxStatus("refused",
                                  "Event from " + source + " refused: " + std::to_string(EventInbox::kMaxPending) +
                                      " events are already waiting. Send it again once a turn has taken them.");
            }
        } catch (const std::invalid_argument& e) {
            ack = inboxStatus("refused", std::string("Event refused: ") + e.what());
        }
    }
    write(ack);
    if (tWaitingSeen) eventsWaiting();
}

bool StdioServer::documentControls() const {
    return !options_.apiRequest && agent_.appSurface() != "agent_ui" && agent_.appSurface() != "messaging";
}

void StdioServer::applyControl(const json& message) {
    const std::string verb = controlString(message, kControlKey);
    if (options_.apiRequest && verb != "cancel" && verb != "tool_decision") {
        throw std::invalid_argument("API sessions only accept cancellation and tool decisions");
    }
    // Off the lock: the ready callback runs inside the post and writes to stdout.
    if (verb == "post_event") return postEvent(message);
    std::unique_lock<std::mutex> lock(mutex_);
    auto note = [this](const std::string& line) {
        std::lock_guard<std::mutex> logLock(logMutex_);
        log() << "[gaiacpp] " << line << std::endl;
    };
    if (verb == "full_access") {
        fullAccess_ = controlFlag(message, "enabled");
        agent_.rebuildSystemPrompt();  // how to check its work depends on whether commands ask
        note(std::string("full access ") + (fullAccess_ ? "ENABLED: approval prompts are off" : "disabled"));
    } else if (verb == "accept_edits") {
        acceptEdits_ = controlFlag(message, "enabled");
        note(std::string("accept edits ") + (acceptEdits_ ? "ENABLED" : "disabled"));
    } else if (verb == "skill_levels") {
        agent_.chatSkillLevels().replace(parseSkillLevels(message.value("levels", json())));
        note("this chat's skill levels were set");
    } else if (verb == "workspace") {
        workspace_ = controlFlag(message, "enabled");
        note(!workspace_ ? "workspace disabled" : workspaceCommandsAsk().is_null()
            ? "workspace enabled; eligible commands run sandboxed" : "workspace enabled; commands still ask");
    } else if (verb == "cancel") {
        // A query read but not started yet is the one the host means.
        auto queued = std::find_if(queue_.begin(), queue_.end(),
                                   [](const Item& i) { return i.kind == Item::Query && !i.cancelled; });
        if (inFlight_) {
            cancelInFlightLocked("the host asked to cancel");
        } else if (queued != queue_.end()) {
            queued->cancelled = true;
            note("cancelled a queued query before it started");
        } else {
            note("cancel with no turn running: nothing to stop");
        }
    } else if (verb == "list_tools") {
        queue_.push_back({Item::ListTools, ""});
        queueCv_.notify_all();
    } else if (verb == "reindex_file" || verb == "stop_watching") {
        if (!documentControls()) throw std::invalid_argument("Document controls require a local stdio session");
        if (verb == "reindex_file") queue_.push_back({Item::ReindexFile, controlString(message, "path")});
        else queue_.push_back({Item::StopWatching, ""});
        queueCv_.notify_all();
    } else if (verb == "load_skill" || verb == "unload_skill") {
        queue_.push_back({verb == "load_skill" ? Item::LoadSkill : Item::UnloadSkill, controlString(message, "name")});
        queueCv_.notify_all();
    } else if (verb == "clear_history") {
        queue_.push_back({Item::Clear, ""});
        queueCv_.notify_all();
    } else if (verb == "process_events") {
        const bool queued = std::any_of(queue_.begin(), queue_.end(), [](const Item& i) {
            return i.kind == Item::Query || i.kind == Item::Events;
        });
        if (inFlight_ || queued) {
            lock.unlock();
            write(inboxStatus("busy", "A turn is running or about to start, so none was started for the waiting "
                                      "events. A running turn takes them at its next step."));
        } else {
            queue_.push_back({Item::Events, ""});
            queueCv_.notify_all();
        }
    } else if (verb == "question_answer") {
        const auto id = controlString(message, "request_id");
        if (id.empty() || id != questionId_ || reply_ || cancelled_) {
            note("dropped a question answer without a matching open request");
            return;
        }
        // Null declines this question. A malformed reply never becomes a model input.
        reply_ = "";
        if (message.contains("value") && message["value"].is_string() &&
            validQuestionAnswer(message["value"].get_ref<const std::string&>())) {
            reply_ = message["value"].get<std::string>();
        } else if (!message.contains("value") || !message["value"].is_null()) {
            note("refused invalid or sensitive question answer");
        }
        questionCv_.notify_all();
    } else if (verb == "tool_decision") {
        std::string decision, id;
        try {
            decision = controlString(message, "decision");
            id = controlString(message, "confirm_id");
        } catch (const std::invalid_argument&) {
            // An unreadable answer is not consent: the open approval is denied.
            events_->answerConfirmation("", "deny");
            throw;
        }
        const auto& known = decisions();
        const auto& own = hostDecisions();
        if (std::find(known.begin(), known.end(), decision) == known.end() &&
            std::find(own.begin(), own.end(), decision) == own.end()) {
            note("unknown tool decision '" + decision + "', denying");
            decision = "deny";
        }
        // A yes needs the card's id (a late one must not approve the next card), and the first answer stands.
        std::string why;
        // Kept on the agent's thread, in decide(); the card itself is answered with a plain yes.
        if (events_->answerConfirmation(id, decision == "always_changes" ? "allow" : decision, &why)) {
            answered_ = decision;
        } else {
            const bool refusal = decision == "deny" || decision == "timeout";
            note("dropped a '" + decision + "' decision" +
                 (!id.empty() ? " for " + id : refusal ? "" : " with no confirm_id") + ": " +
                 (openCards_ == 0 ? "nothing is waiting for one" : why.substr(why.rfind(": ") + 2)));
        }
    } else {
        note("ignored unknown control verb '" + verb + "'");
    }
}

void StdioServer::pumpStdin() {
    for (std::string line; std::getline(in_, line);) {
        const size_t first = line.find_first_not_of(" \t\r");
        if (first == std::string::npos) continue;
        line = line.substr(first, line.find_last_not_of(" \t\r") - first + 1);
        if (line.front() == '{') {
            const json msg = parseBoundedJsonOrDiscarded(line);
            if (msg.is_discarded()) {
                // Likely a cut-off message; queued so its error lands in turn order.
                const bool deep = jsonNestingDepth(line) > kMaxWireJsonDepth;
                std::lock_guard<std::mutex> lock(mutex_);
                queue_.push_back({Item::Reject,
                                  deep ? "A line nested more than " + std::to_string(kMaxWireJsonDepth) +
                                             " levels deep was not read, so nothing was sent to the model and no "
                                             "control was applied. Send a flatter JSON object."
                                       : std::string("A line starting with '{' was not valid JSON, so it was not "
                                                     "sent to the model. Send one complete JSON object per line, "
                                                     "or plain text that does not start with '{'.")});
                queueCv_.notify_all();
                continue;
            }
            if (msg.is_object() && msg.contains(kControlKey)) {
                try {
                    applyControl(msg);
                } catch (const std::exception& e) {
                    std::lock_guard<std::mutex> lock(logMutex_);
                    log() << "[gaiacpp] rejected a control message: " << e.what() << std::endl;
                }
                continue;
            }
            if (!options_.apiRequest && msg.is_object() && msg.contains(kQueryKey) && msg[kQueryKey].is_string()) {
                line = msg[kQueryKey].get<std::string>();
            }
        }
        std::lock_guard<std::mutex> lock(mutex_);
        queue_.push_back({Item::Query, line});
        queueCv_.notify_all();
    }
    // Queries already read still run while stdout has a reader (a one-line
    // pipe gets its answer), but nobody is left to answer an approval.
    if (options_.hostAlive && !options_.hostAlive()) hostLeft("stdin and stdout are both closed");
    {
        std::lock_guard<std::mutex> lock(mutex_);
        inputClosed_ = true;
        refuseOpenApprovals();
        queue_.push_back({Item::Stop, ""});
        queueCv_.notify_all();
    }
    watchHost();
}

bool StdioServer::declinedThisTurn(const std::string& path) const {
    return std::any_of(declinedPaths_.begin(), declinedPaths_.end(), [&](const std::string& d) {
        return path.rfind(d, 0) == 0 &&
               (path.size() == d.size() || path[d.size()] == '/' || path[d.size()] == '\\');
    });
}

bool StdioServer::askForPath(const std::string& path) {
    // One prompt per place per turn: a no is not asked again for what is inside it.
    if (declinedThisTurn(path)) return false;
    json args = {{"path", path}};
    std::error_code ec;
    if (fs::is_directory(fs::u8path(path), ec)) args["kind"] = "folder";
    else if (fs::is_regular_file(fs::u8path(path), ec)) args["kind"] = "file";
    // Asked inside a turn, so the turn's stop or time limit ends the wait.
    const bool granted = events_->requestConfirmation(kPathAccessPrompt, args, [this] {
        return agent_.isCancelled();
    }) == ToolConfirmResult::ALLOW_ONCE;
    if (!granted) declinedPaths_.insert(path);
    return granted;
}

ToolConfirmResult StdioServer::askToRead(const std::vector<std::string>& files, const std::string& grant) {
    json args = {{"path", files.front()}, {"kind", "file"}};
    if (files.size() > 1) args = {{"paths", files}, {"kind", "files"}};
    readGrant_ = grant;
    const ToolConfirmResult answer =
        events_->requestConfirmation(kPathAccessPrompt, args, [this] { return agent_.isCancelled(); });
    readGrant_.clear();
    if (answer != ToolConfirmResult::ALLOW_ONCE && answer != ToolConfirmResult::ALWAYS_ALLOW) {
        declinedPaths_.insert(files.begin(), files.end());
    }
    return answer;
}

// gaiacpp's policy around a card: what runs unasked, and when nobody is left to ask.
ToolConfirmResult StdioServer::decide(const std::string& tool, const json& args,
                                      const std::function<ToolConfirmResult()>& ask) {
    const bool pathAccess = tool == kPathAccessPrompt;
    // Judged off the lock: it reads the filesystem and PATH.
    const bool acceptable = acceptsEdit(tool, args, options_.editRoots);
    // Read off the lock: it looks at the files the command names.
    const bool shell = isShellTool(tool);
    const std::string command =
        shell && args.is_object() && args.contains("command") && args["command"].is_string()
            ? args["command"].get<std::string>()
            : "";
    const std::string unchecked = shell ? agent_.shellApprovalNote(command) : "";
    auto note = [this](const std::string& line) {
        std::lock_guard<std::mutex> logLock(logMutex_);
        log() << "[gaiacpp] " << line << std::endl;
    };
    {
        std::lock_guard<std::mutex> lock(mutex_);
        // Full access here turns tool prompts off; it never opens another folder unasked. A command GAIA
        // can't check could reach one, so its card still shows.
        if (fullAccess_ && !pathAccess && !agent_.fileCard().outside && !agent_.browserNeedsPerson(tool, args) && !needsPersonToApprove(tool, args) && !agent_.sendsAttachment(tool) &&
            unchecked.empty()) {
            return ToolConfirmResult::ALLOW_ONCE;
        }
        if ((acceptEdits_ || workspace_) && acceptable) return ToolConfirmResult::ALLOW_ONCE;
        if (cancelled_ || inputClosed_ || hostGone_) {
            note("denied " + tool + ": " + (cancelled_ ? "the turn was cancelled" : "nobody is left to approve it"));
            return ToolConfirmResult::UNATTENDED;
        }
        ++openCards_;
        answered_.clear();
    }
    // The library gives up the NPU for a tool's card; the folder prompt is this server's own.
    if (pathAccess) agent_.releaseNpu();
    inWords_ = agent_.commandInWords(tool, args);
    const ToolConfirmResult result = ask();
    inWords_ = nullptr;
    std::unique_lock<std::mutex> lock(mutex_);
    --openCards_;
    if (result == ToolConfirmResult::ALLOW_ONCE && answered_ == "always_changes") {
        lock.unlock();
        const bool kept = shell && agent_.allowAllSkillChanges();
        lock.lock();
        if (!kept) note("'always_changes' was not offered for " + tool + ": allowed this one call");
    }
    if (result == ToolConfirmResult::ALLOW_ONCE && answered_ == "always" && !pathAccess && agent_.fileCard().grant.empty()) {
        note("'always' was not offered for " + tool + ": allowed this one call");
    } else if (result == ToolConfirmResult::UNATTENDED) {
        // The turn's own stop (its time or token limit) ends the wait too, and is not a timeout.
        const std::string stopped = agent_.stopReason();
        note("denied " + tool + ": " +
             (answered_ == "timeout" ? "the host's approval prompt timed out"
              : cancelled_ ? "the turn was cancelled"
              : inputClosed_ || hostGone_ ? "the host left before answering"
              : !stopped.empty() ? "the turn stopped (" + stopped + ")"
              : "no answer to the approval request in " + wire::waitWords(options_.confirmTimeout)));
    }
    return result;
}

json StdioServer::switchableModels() { return switchableChatModels(agent_); }

json switchableChatModels(GaiaAgent& agent) {
    // The same labels as NON_CHAT_LABELS in src/gaia/installer/model_choice.py, pinned by a test.
    static const std::set<std::string> notChat = {"embeddings", "embedding", "image", "reranker", "reranking",
                                                  "audio", "transcription", "realtime-transcription", "tts", "stt",
                                                  "audio-generation", "voice-design", "classification", "upscaling",
                                                  "3d", "video", "image-to-video"};
    const json catalog = agent.lemonade().listModels(true);
    if (!catalog.is_object() || !catalog.contains("data") || !catalog["data"].is_array()) {
        throw std::runtime_error("its model list had no 'data' array");
    }
    json ids = json::array();
    for (const auto& m : catalog["data"]) {
        if (!m.is_object() || !m.contains("id") || !m["id"].is_string()) continue;
        const std::string id = m["id"].get<std::string>();
        const bool cloud = !cloudProviderOf(id).empty() || m.value("recipe", "") == "cloud";
        if (!cloud && m.contains("downloaded") && m["downloaded"].is_boolean() && !m["downloaded"].get<bool>()) continue;
        bool chat = true;
        if (m.contains("labels") && m["labels"].is_array()) {
            bool saysChat = false, saysOther = false, oneMessageOnly = false;
            for (const auto& l : m["labels"]) {
                if (!l.is_string()) continue;
                saysChat = saysChat || l.get<std::string>() == "chat";
                saysOther = saysOther || notChat.count(l.get<std::string>()) > 0;
                oneMessageOnly = oneMessageOnly || l.get<std::string>() == "single-turn";
            }
            chat = !oneMessageOnly && (saysChat || !saysOther);
        }
        if (chat) ids.push_back(id);
    }
    return ids;
}

json StdioServer::runModelCommand(const std::string& arg) {
    const AgentConfig current = agent_.config();
    if (current.baseUrl == kClaudeEndpoint) {
        if (arg.empty() || arg == current.modelId)
            return {{"type", "final"}, {"answer", "Currently running on Anthropic: " + current.modelId}};
        if (!isClaudeModelId(arg)) {
            return {{"type", "error"}, {"detail", "Choose a Claude model id or restart without --use-claude for Lemonade."}};
        }
        AgentConfig next = current;
        next.modelId = arg;
        agent_.setConfig(next);
        agent_.rebuildSystemPrompt();
        write(statusEvent());
        return {{"type", "final"}, {"answer", "Selected **" + arg + "** on Anthropic. Availability is checked on the next request."}};
    }
    json models;
    std::string listError;
    try {
        models = switchableModels();
    } catch (const std::exception& e) {
        listError = "The model server at " + redactUrlCredentials(current.baseUrl) + " did not list its models (" +
                    e.what() + ").";
    }
    if (arg.empty()) {
        std::string text;
        if (!listError.empty()) {
            text = listError + "\n\n";
        } else {
            text = "**Models this server can run now:**\n";
            for (const auto& id : models) {
                text += "- `" + id.get<std::string>() + "`" + (id == current.modelId ? " ← current" : "") + "\n";
            }
            if (models.empty()) text += "- (none downloaded)\n";
            text += "\n";
        }
        return {{"type", "final"},
                {"answer", text + "Currently running: **" + current.modelId + "**. Switch with `/model <id>`."}};
    }
    if (!listError.empty()) {
        return {{"type", "error"}, {"detail", "Could not switch to " + arg + ". " + listError + " The model was not changed."}};
    }
    std::string wanted = arg;
    if (isHybridModel(arg)) {
        try {
            wanted = resolveHybridModel(arg);
        } catch (const std::exception& e) {
            return {{"type", "error"}, {"detail", e.what()}};
        }
    }
    std::string target;
    for (const auto& id : models) {
        const std::string name = id.get<std::string>();
        // The server's own spelling: it lists a registered user.X as X, or the other way round.
        if (name == wanted) target = name;
        else if (target.empty() && ("user." + name == wanted || name == "user." + wanted)) target = name;
    }
    if (target.empty()) {
        std::string names;
        for (const auto& id : models) names += (names.empty() ? "" : ", ") + id.get<std::string>();
        return {{"type", "error"},
                {"detail", "Unknown model '" + arg + "'. Models this server can run now: " +
                               (names.empty() ? std::string("(none downloaded)") : names) + "."}};
    }
    AgentConfig cfg = current;
    cfg.modelId = target;
    const std::string provider = !cloudProviderOf(target).empty() ? cloudProviderOf(target)
                                                                  : agent_.resolveCloudProvider(cfg);
    try {
        applyChatChoices(cfg, options_.chat, [&] { return !provider.empty() || isHostedModel(target, cfg.baseUrl); });
        applyStdioModel(cfg, target, options_.nativeTools, !provider.empty());
        resizeUnsetWindow(cfg, !provider.empty());
    } catch (const std::exception& e) {
        return {{"type", "error"}, {"detail", e.what()}};
    }
    agent_.setConfig(cfg);
    agent_.rebuildSystemPrompt();
    write(statusEvent());
    return {{"type", "final"},
            {"answer", "Switched to **" + target + "** " +
                           (provider.empty() ? "(runs on this PC)." : "(cloud: chat is sent to " + provider + ").")}};
}

void StdioServer::resizeUnsetWindow(AgentConfig& cfg, bool cloud) const {
    if (options_.unsetWindow <= 0) return;
    cfg.contextSize = unsetWindowFor(cfg.modelId, cfg.baseUrl, options_.unsetWindow, cloud,
                                     [&] { return agent_.hostedContextWindow(cfg); });
    if (!cloud && !isHostedModel(cfg.modelId, cfg.baseUrl)) {
        cfg.contextSize = localWindowFor(agent_.lemonade(), cfg.modelId, cfg.contextSize);
    }
    if (cfg.maxTokensFromWindow) cfg.maxTokens = localMaxOutputTokens(cfg.contextSize);
}

json StdioServer::warmUp() {
    const AgentConfig cfg = agent_.config();
    const std::string provider = !cloudProviderOf(cfg.modelId).empty() ? cloudProviderOf(cfg.modelId)
                                                                       : agent_.resolveCloudProvider(cfg);
    if (!provider.empty()) return {{"type", "final"}, {"answer", "warm_up_skipped"}};
    try {
        write({{"type", "status"}, {"message", "Getting " + cfg.modelId + " ready"}});
        agent_.lemonade().ensureModelLoaded();
    } catch (const std::exception& e) {
        return {{"type", "error"},
                {"detail", std::string("Could not get the model ready ahead of time. Chat still works, but the "
                                       "first answer will take longer. ") + e.what()}};
    }
    return {{"type", "final"}, {"answer", "warmed_up"}};
}

// The store keeps no confidence score and no last-use time, so those keys are
// left out rather than sent as a number that would read as a measurement.
json StdioServer::memoryDump() {
    if (!options_.memory) {
        return {{"available", false},
                {"reason", "Memory is off for this session (--no-memory, or GAIA_MEMORY_DISABLED=1)."}};
    }
    const std::string path = options_.memoryPath.empty() ? MemoryStore::defaultPath() : options_.memoryPath;
    std::error_code ec;
    if (!fs::exists(path, ec)) return {{"available", false}, {"reason", "Nothing has been remembered yet."}};
    MemoryStore store(path);
    const auto entries = store.recall("", "", 300, true);
    json items = json::array(), byCategory = json::object(), byContext = json::object();
    int sensitive = 0;
    std::set<std::string> entities;
    for (const auto& e : entries) {
        const std::string& ctx = e.context;
        json item = {{"id", e.id}, {"category", e.category}, {"content", e.content}, {"context", ctx},
                     {"sensitive", e.sensitive}, {"created_at", e.createdAt}, {"updated_at", e.updatedAt}};
        if (!e.entity.empty()) {
            item["entity"] = e.entity;
            entities.insert(e.entity);
        }
        items.push_back(std::move(item));
        byCategory[e.category] = byCategory.value(e.category, 0) + 1;
        byContext[ctx] = byContext.value(ctx, 0) + 1;
        if (e.sensitive) ++sensitive;
    }
    json contexts = json::array();
    for (auto& [ctx, n] : byContext.items()) contexts.push_back({{"context", ctx}, {"count", n}});
    const size_t total = store.count();
    return {{"available", true},
            {"stats", {{"total_knowledge", total}, {"by_category", byCategory}, {"by_context", byContext},
                       {"sensitive_count", sensitive}, {"entity_count", entities.size()}}},
            {"contexts", contexts}, {"shown", items.size()}, {"total", total}, {"items", items}};
}

// A fresh conversation starts with nothing pre-approved: the "always" answers went with the old one.
void StdioServer::clearConversation() {
    agent_.clearSessionHistory();
    grants_->clearAll();
    if (transcript_) transcript_->clear();
    listing([](SessionIndex& index) { index.cleared(); });
}

bool StdioServer::applyTurnChoices(AgentConfig& cfg) const {
    return applyChatChoices(cfg, options_.chat, [&] {
        return isHostedModel(cfg.modelId, cfg.baseUrl) || !agent_.resolveCloudProvider(cfg).empty();
    });
}

// The Python OpenAI transport owns a fresh child per request. Never interpret
// caller messages as terminal commands or replay the client's earlier tool calls.
json StdioServer::runApiRequest(const std::string& line) {
    if (apiRequestSeen_) throw std::invalid_argument("An API session accepts only one request");
    apiRequestSeen_ = true;
    const json request = parseBoundedJsonOrDiscarded(line);
    if (!request.is_object() || !request.contains("history") || !request.at("history").is_array()) {
        throw std::invalid_argument("An API request needs a history array");
    }
    const std::string query = requiredString(request, kQueryKey);
    std::vector<Message> history;
    for (const auto& entry : request.at("history")) {
        const auto role = requiredString(entry, "role");
        Message message;
        message.content = controlString(entry, "content");
        if (role == "user") {
            message.role = MessageRole::USER;
        } else if (role == "assistant") {
            message.role = MessageRole::ASSISTANT;
            if (entry.contains("tool_calls")) {
                if (!entry["tool_calls"].is_array()) throw std::invalid_argument("tool_calls must be an array");
                for (const auto& call : entry["tool_calls"]) message.toolCalls.push_back(ToolCall::fromJson(call));
            }
        } else if (role == "tool") {
            message.role = MessageRole::TOOL;
            message.toolCallId = requiredString(entry, "tool_call_id");
        } else {
            throw std::invalid_argument("Unsupported API history role");
        }
        history.push_back(std::move(message));
    }
    AgentConfig cfg = agent_.config();
    if (request.contains("temperature")) {
        cfg.temperature = request.at("temperature").get<double>();
        cfg.cardSampling = false;
    }
    if (request.contains("top_p")) cfg.topP = request.at("top_p").get<double>();
    if (request.contains("max_tokens")) {
        const auto& limit = request.at("max_tokens");
        if (!limit.is_number_integer() || limit < 1 || limit > std::numeric_limits<int>::max()) {
            throw std::invalid_argument("max_tokens must be a positive integer in range");
        }
        cfg.maxTokensFromWindow = false;
        cfg.maxTokens = limit.get<int>();
    }
    cfg.streaming = controlFlag(request, "streaming");
    cfg.showPrompts = controlFlag(request, "show_prompts");
    // API callers own their sampling parameters. Preserve their existing effort defaults.
    if (options_.chat.effort.empty()) {
        applySavedEffort(cfg, [&] {
            return isHostedModel(cfg.modelId, cfg.baseUrl) || !agent_.resolveCloudProvider(cfg).empty();
        });
    }
    agent_.setConfig(cfg);
    agent_.setHistory(std::move(history));
    agent_.setCallerSystemPrompt(controlString(request, "system"));
    return agent_.processQuery(query);
}

void StdioServer::runQuery(const std::string& query, bool events) {
    json terminal;
    std::optional<json> turn;  // an agent turn's result: the library writes its terminal event
    try {
        if (events) {
            declinedPaths_.clear();
            // Read settings before draining the inbox so an invalid edit leaves the events queued.
            if (agent_.eventInbox()->hasPending()) {
                if (AgentConfig cfg = agent_.config(); applyTurnChoices(cfg)) agent_.setConfig(cfg);
                const size_t before = agent_.history().size();
                turn = agent_.processEvents();
                if (turn && transcript_) recordTurn(before);
            }
            if (!turn) terminal = inboxStatus("empty", "No events are waiting, so no turn was started.");
        } else if (cancelled_) {
            terminal = {{"type", "final"}, {"answer", ""}, {"status", "cancelled"}};
        } else if (options_.apiRequest) {
            turn = runApiRequest(query);
        } else if (query == kClearQuery) {
            clearConversation();
            terminal = {{"type", "final"}, {"answer", "conversation_cleared"}};
        } else if (query == kMemoryDumpQuery) {
            terminal = {{"type", "final"}, {"answer", dumps(memoryDump())}};
        } else if (query == kWarmUpQuery) {
            terminal = warmUp();
        } else {
            const size_t first = query.find_first_not_of(" \t\r\n");
            const size_t last = query.find_last_not_of(" \t\r\n");
            const std::string trimmed = first == std::string::npos ? "" : query.substr(first, last - first + 1);
            if (trimmed == "/model" || trimmed.rfind("/model ", 0) == 0) {
                const size_t at = trimmed.find_first_not_of(' ', 6);
                terminal = runModelCommand(at == std::string::npos ? "" : trimmed.substr(at));
            } else {
                declinedPaths_.clear();
                if (AgentConfig cfg = agent_.config(); applyTurnChoices(cfg)) agent_.setConfig(cfg);
                // The apps' Summarize long chats switch takes effect on the next message.
                if (AgentConfig cfg = agent_.config(); cfg.historyCompaction != historyCompactionEnabled()) {
                    cfg.historyCompaction = !cfg.historyCompaction;
                    agent_.setConfig(cfg);
                }
                const size_t before = agent_.history().size();
                listing([&query](SessionIndex& index) { index.turnStarted(query); });
                if (transcript_) {
                    Message question;
                    question.role = MessageRole::USER;
                    question.content = query;
                    transcript_->begin({question});
                }
                try {
                    turn = agent_.processQuery(query);
                } catch (...) {
                    // A turn that never ran must not come back as a question when the session reopens.
                    if (transcript_) transcript_->discardPending();
                    throw;
                }
                if (transcript_) recordTurn(before);
            }
        }
    } catch (const std::exception& e) {
        terminal = {{"type", "error"}, {"detail", e.what()}};
    } catch (...) {
        // Anything else would end the process and the session with it.
        terminal = {{"type", "error"}, {"detail", "The turn failed with an unknown error"}};
    }
    bool waiting;
    {
        // Over before its terminal event goes out: a cancel from here on is for a later query.
        std::lock_guard<std::mutex> lock(mutex_);
        inFlight_ = false;
        cancelled_ = false;
        waiting = waitingOwed_;
        waitingOwed_ = false;
    }
    if (turn && turn->contains("reply_cut")) {
        // The user reads a plain sentence; the transport's words are for whoever debugs it.
        log() << "[gaiacpp] reply cut off: "
              << redactCredentials(maskCredentials((*turn)["reply_cut"].value("detail", ""))) << std::endl;
    }
    if (turn) events_->emitRunResult(*turn);
    else write(terminal);
    if (waiting && agent_.eventInbox()->hasPending()) eventsWaiting();
}

int StdioServer::run() {
    int code = 0;
    std::string failure;
    bool started = false;  // the opening status event went out
    try {
        // The events and the approval wait are the library's; this server adds gaiacpp's policy.
        JsonEventOptions wire;
        wire.schema = JsonEventSchema::Stdio;
        wire.includeRunStatus = true;
        wire.confirmTimeout = options_.confirmTimeout;
        wire.reasoningDeltas = options_.reasoningDeltas;
        wire.sink = [this, wrappedMedia = false](const json& event) mutable {
            // The stdio handler serializes these events. Only the call has
            // arguments, and another call must never inherit its attachment.
            const auto type = event.value("type", "");
            if (type == "tool_call") {
                wrappedMedia = false;
                if (event.value("tool", "") == "call_tool" && agent_.appSurface() == "messaging") {
                    const auto& args = event.at("args");
                    if (args.contains("name") && args["name"].is_string()) {
                        const auto name = agent_.tools().resolveName(args["name"].get<std::string>());
                        wrappedMedia = agent_.sendsAttachment(name);
                        if (wrappedMedia && args["name"] != name) {
                            // The chat bridge uses this name to pick the media output field.
                            json resolved = event;
                            resolved["args"]["name"] = name;
                            return write(resolved);
                        }
                    }
                }
            }
            if (auto masked = agent_.maskedMemoryCall(event)) return write(*masked);
            if (type == "tool_result") {
                const bool wrapped = std::exchange(wrappedMedia, false);
                const auto tool = event.value("tool", "");
                if (agent_.sendsAttachment(tool) || (tool == "call_tool" && wrapped)) {
                    // Only the envelope can mark media. A tool's own result cannot opt in.
                    json marked = event;
                    marked["chat_attachment"] = true;
                    return write(marked);
                }
            }
            write(event);
        };
        wire.shellNote = [this](const std::string& command) { return agent_.shellApprovalNote(command); };
        wire.toolNote = [this](const std::string& tool) { return agent_.automationDeliveryWarning(tool); };
        wire.grantOffer = [this](const std::string& tool) -> std::optional<std::string> {
            if (tool == kPathAccessPrompt) return readGrant_;
            const GaiaAgent::FileCard& card = agent_.fileCard();
            if (card.outside || !card.grant.empty()) return card.grant;
            return std::nullopt;
        };
        wire.confirmPolicy = [this](const std::string& tool, const json& args,
                                    const std::function<ToolConfirmResult()>& ask) { return decide(tool, args, ask); };
        auto events = std::make_unique<StdioEvents>(std::move(wire), options_.dev);
        events_ = events.get();
        events_->attach(agent_);
        agent_.setOutputHandler(std::move(events));
        // After every counted model call: the terminal UI's context meter.
        agent_.setContextCallback([this](const json& context) {
            json event = context;
            event["type"] = "context_usage";
            write(event);
        });
        agent_.setAllowedToolsStore(grants_);
        agent_.setPathAccessPrompt([this](const std::string& path) { return askForPath(path); });
        GaiaAgent::FileCards cards;
        cards.shown = [this] {
            std::lock_guard<std::mutex> lock(mutex_);
            return !fullAccess_;
        };
        cards.covers = [this](const std::string& path) { return !declinedThisTurn(path); };
        cards.askReads = [this](const std::vector<std::string>& files, const std::string& grant) {
            return askToRead(files, grant);
        };
        agent_.setFileCards(std::move(cards));
        agent_.setSkillFullAccess([this] {
            std::lock_guard<std::mutex> lock(mutex_);
            return fullAccess_;
        });
        agent_.setFullAccessCheck([this] {
            std::lock_guard<std::mutex> lock(mutex_);
            return fullAccess_;
        });
        // With nobody asked, the audit log is the only record of what the shell ran.
        agent_.toolRegistry().setRunObserver(shellAuditObserver(
            [this] {
                std::lock_guard<std::mutex> lock(mutex_);
                return fullAccess_;
            },
            [] { return BashTools::defaultSession().cwd(); }));
        agent_.setGrantedPathOpener([this](const std::string& path) { return !declinedThisTurn(path); });
        if (options_.preApproveTools) {
            agent_.setPreApproval([this] {
                std::lock_guard<std::mutex> lock(mutex_);
                return !fullAccess_;
            });
        }
        // A cancel that lands before the agent resets its own flag still holds.
        agent_.setCancelCheck([this] { return cancelled_.load(); });
        // Never starts a turn: it only tells the host that events wait.
        agent_.setEventReadyCallback([this] {
            if (tPosting) tWaitingSeen = true;
            else eventsWaiting();
        });
        if (options_.fullAccess) {
            std::lock_guard<std::mutex> lock(logMutex_);
            log() << "[gaiacpp] full access ENABLED at launch: approval prompts are off" << std::endl;
        }
        if (!options_.historyFile.empty()) {
            // Lock before opening SQLite so a closing window cannot leave us with stale history.
            if (!options_.sessionKind.empty()) {
                index_ = std::make_unique<SessionIndex>(options_.historyFile, options_.sessionKind);
            }
            transcript_ = std::make_unique<SessionTranscript>(options_.historyFile);
            std::vector<Message> saved;
            for (auto& turn : transcript_->turns()) {
                saved.insert(saved.end(), std::make_move_iterator(turn.begin()), std::make_move_iterator(turn.end()));
            }
            if (!saved.empty()) agent_.setHistory(std::move(saved));
        } else if (!options_.sessionKind.empty()) {
            throw std::invalid_argument("--session-kind needs --history-file: the listing is kept beside the "
                                        "session's transcript");
        }
        const json status = statusEvent();
        if (status.value("model_remote", false)) {
            AgentConfig cfg = agent_.config();
            const bool autoTools = cfg.nativeToolCalls == NativeToolCalls::Auto;
            if (autoTools) applyStdioModel(cfg, cfg.modelId, options_.nativeTools, /*cloud=*/true);
            const int launchWindow = cfg.contextSize;
            resizeUnsetWindow(cfg, /*cloud=*/true);
            if (autoTools || cfg.contextSize != launchWindow) agent_.setConfig(cfg);
        }
        write(status);
        started = true;
        reader_ = std::thread([this] { pumpStdin(); });
        for (;;) {
            Item item;
            {
                std::unique_lock<std::mutex> lock(mutex_);
                queueCv_.wait(lock, [this] { return !queue_.empty(); });
                item = queue_.front();
                queue_.pop_front();
                // In the same step as leaving the queue, so a cancel always finds the query.
                if (item.kind == Item::Query || item.kind == Item::Events) {
                    interactiveQuery_ = item.kind == Item::Query;
                    inFlight_ = true;
                    cancelled_ = item.cancelled;
                }
            }
            if (item.kind == Item::Stop) break;
            if (item.kind == Item::Clear) {
                clearConversation();
                continue;
            }
            if (item.kind == Item::ListTools) {
                agent_.refreshMcpServers();
                // Read on the turn thread so skill and MCP changes are visible in queue order.
                json catalog = json::object();
                for (const auto& [name, info] : agent_.tools().allTools()) {
                    if (!info.enabled || info.policy == ToolPolicy::DENY) continue;
                    json parameters = json::object();
                    for (const auto& p : info.parameters) {
                        parameters[p.name] = {{"type", paramTypeToString(p.type)},
                                              {"description", p.description}, {"required", p.required}};
                        if (p.schema.is_object()) parameters[p.name]["schema"] = p.schema;
                    }
                    catalog[name] = {{"name", name}, {"description", info.description},
                                     {"listed", info.listed}, {"parameters", std::move(parameters)},
                                     {"requires_confirmation", info.policy == ToolPolicy::CONFIRM}};
                }
                write({{"type", "status"}, {"message", ""}, {"tools_info", std::move(catalog)}});
                continue;
            }
            if (item.kind == Item::ReindexFile || item.kind == Item::StopWatching) {
                const bool refresh = item.kind == Item::ReindexFile;
                json ack = {{"type", "status"}, {"message", ""}, {"document_control", refresh ? "reindex_file" : "stop_watching"}};
                if (refresh) ack["path"] = item.text;
                try {
                    if (refresh) agent_.reindexFile(item.text);
                    else agent_.stopWatching();
                    ack["ok"] = true;
                } catch (const std::exception& e) {
                    ack["ok"] = false;
                    ack["document_error"] = e.what();
                }
                write(ack);
                continue;
            }
            if (item.kind == Item::LoadSkill || item.kind == Item::UnloadSkill) {
                const bool enable = item.kind == Item::LoadSkill;
                try {
                    agent_.setSessionSkill(item.text, enable);
                    write({{"type", "status"}, {"message", ""}, {"skill", item.text}, {"loaded", enable}});
                } catch (const std::exception& e) {
                    write({{"type", "status"}, {"message", ""}, {"skill", item.text}, {"skill_error", e.what()}});
                }
                continue;
            }
            if (item.kind == Item::Reject) {
                write({{"type", "error"}, {"detail", item.text}});
                continue;
            }
            runQuery(item.text, item.kind == Item::Events);
        }
    } catch (const std::exception& e) {
        failure = e.what();
    } catch (...) {
        failure = "unknown error";
    }
    if (!failure.empty()) {
        code = 1;
        {
            std::lock_guard<std::mutex> lock(logMutex_);
            log() << "[gaiacpp] stopped on an internal error: " << failure << std::endl;
        }
        bool owed;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            owed = inFlight_;
            inFlight_ = false;
        }
        // The query in flight still gets its one terminal event, and a host is told why a launch failed.
        if (owed || !started) {
            try {
                write({{"type", "error"},
                       {"detail", (started ? "gaiacpp stopped on an internal error: " : "gaiacpp could not start: ") + failure}});
            } catch (const std::exception& e) {
                std::lock_guard<std::mutex> lock(logMutex_);
                log() << "[gaiacpp] could not report it on stdout: " << e.what() << std::endl;
            }
        }
    }
    listing([](SessionIndex& index) { index.closed(); });
    {
        std::lock_guard<std::mutex> lock(mutex_);
        finished_ = true;
    }
    doneCv_.notify_all();
    // After an error or with the host gone, stdin may never close: the reader
    // is left to the destructor and the caller decides whether to wait for it.
    if (code == 0 && !hostGone_ && reader_.joinable()) reader_.join();
    return code;
}

}  // namespace gaia
