// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "stdio_server.h"

#include "learning.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <random>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>
#include <vector>

#include <gaia/console.h>
#include <gaia/context_load.h>
#include <gaia/file_tools.h>
#include <gaia/history_summary.h>
#include <gaia/http_client.h>
#include <gaia/json_event_handler.h>
#include <gaia/json_utils.h>
#include <gaia/lemonade_client.h>
#include <gaia/memory_store.h>
#include <gaia/shell_guard.h>
#include <gaia/workspace.h>

#include "cli_setup.h"
#include "delegation.h"
#include "gaia_agent.h"
#include "gaia_setup.h"
#include "text_util.h"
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
    // A prompt-JSON model streams its tool calls as text, which is not an answer.
    cfg.streaming = cfg.useNativeToolCalls();
}

std::string workingFolderUtf8() {
    std::error_code ec;
    return fs::current_path(ec).u8string();
}

bool editIsInside(const std::string& target, const std::vector<std::string>& roots) {
    // Judged where the write lands, past every link and junction, even one to a file not there yet.
    const std::string landing = resolveWriteTarget(target);
    if (landing.empty()) return false;
    const fs::path resolved = fs::u8path(landing);
    if (landsWhereCodeRuns(resolved)) return false;
    const std::string key = pathKey(resolved);
    for (const auto& r : roots) {
        const fs::path root = fs::u8path(r);
        if (tooBroad(root)) continue;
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
    if (tool != "file_write" && tool != "file_edit") return false;
    if (!args.is_object() || !args.contains("path") || !args["path"].is_string()) return false;
    return editIsInside(args["path"].get<std::string>(), roots);
}

const std::vector<std::string>& StdioServer::eventTypes() {
    static const std::vector<std::string> types = {"status", "token", "tool_call", "tool_result",
                                                   "needs_confirmation", "final", "error", "context_usage"};
    return types;
}

const std::vector<std::string>& StdioServer::controlVerbs() {
    static const std::vector<std::string> verbs = {"tool_decision", "full_access", "accept_edits", "workspace",
                                                   "cancel", "clear_history"};
    return verbs;
}

const std::vector<std::string>& StdioServer::hostVerbs() {
    static const std::vector<std::string> verbs = {"post_event", "process_events"};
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
    // One memory session per chat: its transcript's name when it has one, so a reopened chat goes on
    // under the same id; otherwise one of its own, as gaiapy's stdio starts each session.
    if (agent_.memorySessionId() == "gaiacpp") {
        if (!options_.historyFile.empty()) {
            agent_.setMemorySessionId("tui-" + fs::u8path(options_.historyFile).stem().u8string());
        } else {
            std::random_device rd;
            std::ostringstream id;
            id << "tui-" << std::hex << rd() << rd();
            agent_.setMemorySessionId(id.str());
        }
    }
    if (options_.hybrid) {
        hybrid_ = std::make_unique<HybridRouter>(
            HybridSettings::load(),
            [this](const json& body, int timeoutSec) { return agent_.lemonade().chatCompletions(body, timeoutSec); },
            [this](const std::string& model) { agent_.lemonade().refuseUnderLocalOnly(model); });
        hybrid_->stopped = [this] { return cancelled_.load(); };
    }
    if (options_.confirmTimeout.count() <= 0) {
        throw std::invalid_argument("confirmTimeout must be above 0 ms, got " +
                                    std::to_string(options_.confirmTimeout.count()));
    }
    // The terminal UI starts this program itself, so its user has no --max-tokens to pass.
    AgentConfig cfg = agent_.config();
    cfg.replyLimitRemedy = GaiaAgent::kChatReplyLimitRemedy;
    agent_.setConfig(cfg);
}

void StdioServer::startMemoryUpkeep() {
    if (!options_.memory || !options_.memoryUpkeep) return;
    const std::string python = SkillToolHost::pythonFromEnv();
    if (python.empty()) {
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp] memory: facts from finished chats are not saved: GAIA's Python tools are not "
                 "installed here (GAIA_TOOLHOST_PYTHON is unset)"
              << std::endl;
        return;
    }
    upkeep_ = std::make_unique<MemoryUpkeep>(python, [this] {
        std::lock_guard<std::mutex> lock(mutex_);
        return inFlight_;
    });
    upkeep_->start([this] {
        std::lock_guard<std::mutex> lock(upkeepServerMu_);
        return upkeepServer_;
    });
    agent_.setProcedureRecall(
        [this](const std::string& goal, const std::string& model, bool privateChat) -> std::optional<json> {
            const std::optional<MemoryUpkeep::Server> server = chatServerForMemory();
            if (!server) return std::nullopt;
            return upkeep_->recall(*server, model, goal, privateChat);
        });
    // Memory opens now, so the first turn's recall needn't wait for it.
    if (agent_.recallsProcedures()) {
        if (const auto server = chatServerForMemory()) upkeep_->prepare(*server, agent_.config().modelId);
    }
}

std::optional<MemoryUpkeep::Server> StdioServer::chatServerForMemory() {
    const AgentConfig cfg = agent_.config();
    // The key this chat's own calls send, so the host's model call and embedder are let in too.
    std::string key;
    try {
        key = resolveApiKey(cfg);
    } catch (const std::exception&) {
        // A named key variable that is unset: the chat itself can't run either, and says so.
        return std::nullopt;
    }
    MemoryUpkeep::Server server{cfg.baseUrl, key};
    std::lock_guard<std::mutex> lock(upkeepServerMu_);
    upkeepServer_ = server;
    return server;
}

void StdioServer::keepForMemory(const std::string& query, const std::string& answer) {
    if (!agent_.memoryUpkeepAllowed()) return;
    try {
        // Kept for search_past_conversations, as gaiapy's stdio keeps every turn.
        agent_.rememberTurn(agent_.memorySessionId(), query, answer);
    } catch (const std::exception& e) {
        std::lock_guard<std::mutex> lock(logMutex_);
        log() << "[gaiacpp] could not keep the turn for past-chat search: " << e.what() << std::endl;
    }
    if (!upkeep_) return;
    const AgentConfig cfg = agent_.config();
    if (!chatServerForMemory()) return;  // the chat itself could not have run, so nothing is queued
    const GaiaAgent::TurnMemoryFacts facts = agent_.turnMemoryFacts();
    UpkeepTurn turn;
    turn.sessionId = agent_.memorySessionId();
    turn.userInput = query;
    turn.answer = answer;
    turn.toolCalls = facts.toolCalls;
    turn.saidAt = facts.saidAt;
    turn.eraseCount = facts.eraseCount;
    turn.userForgot = facts.forgot;
    turn.savedIds = facts.savedIds;
    turn.procedures = facts.procedures;
    turn.decisions = facts.decisions;
    turn.folder = agent_.workingFolder();
    turn.modelId = cfg.modelId;
    turn.stillAllowed = [this] { return agent_.memoryUpkeepAllowed(); };
    upkeep_->enqueue(std::move(turn));
}

StdioServer::~StdioServer() {
    if (reader_.joinable()) reader_.join();
    if (sandboxProbe_.joinable()) sandboxProbe_.join();
}

std::ostream& StdioServer::log() { return options_.log ? *options_.log : std::cerr; }

void StdioServer::write(const json& event) {
    const std::string type = event.value("type", "");
    const auto& known = eventTypes();
    if (std::find(known.begin(), known.end(), type) == known.end()) {
        throw std::logic_error("gaiacpp --stdio tried to write a '" + type + "' event, which the TUI can't read");
    }
    // Before the line goes out, so a host that has already left still finds the turn's outcome on disk.
    listing([&event](SessionIndex& index) { index.observe(event); });
    if (hostGone_) return;
    bool failed = false;
    {
        std::lock_guard<std::mutex> lock(outMutex_);
        if (type == "status" && event.contains("permission_modes")) lastStatus_ = event;
        try {
            out_ << dumps(event) << "\n";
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
    if (options_.exitWhenHostGone) std::_Exit(0);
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

json StdioServer::statusEvent() {
    const AgentConfig cfg = agent_.config();
    const std::string provider = cloudProviderOf(cfg.modelId);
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
                  {"permission_modes", json::array({"ask", "accept_edits", "workspace", "full_access"})},
                  // Why workspace mode's commands still ask on this PC; null when they run sandboxed.
                  {"commands_ask", nullptr}};
    // Not asked here: starting the tool host must not hold up this line (see run()).
    if (const auto why = agent_.commandsAskKnown(); why && !why->empty()) event["commands_ask"] = *why;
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
void StdioServer::refuseOpenApprovals() { events_->answerConfirmation("", "timeout"); }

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

void StdioServer::applyControl(const json& message) {
    const std::string verb = controlString(message, kControlKey);
    // Off the lock: the ready callback runs inside the post and writes to stdout.
    if (verb == "post_event") return postEvent(message);
    std::unique_lock<std::mutex> lock(mutex_);
    auto note = [this](const std::string& line) {
        std::lock_guard<std::mutex> logLock(logMutex_);
        log() << "[gaiacpp] " << line << std::endl;
    };
    if (verb == "full_access") {
        fullAccess_ = controlFlag(message, "enabled");
        note(std::string("full access ") + (fullAccess_ ? "ENABLED: approval prompts are off" : "disabled"));
    } else if (verb == "accept_edits") {
        acceptEdits_ = controlFlag(message, "enabled");
        note(std::string("accept edits ") + (acceptEdits_ ? "ENABLED" : "disabled"));
    } else if (verb == "workspace") {
        workspace_ = controlFlag(message, "enabled");
        note(std::string("workspace ") + (workspace_ ? "ENABLED" : "disabled"));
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
        if (std::find(known.begin(), known.end(), decision) == known.end()) {
            note("unknown tool decision '" + decision + "', denying");
            decision = "deny";
        }
        // A yes needs the card's id (a late one must not approve the next card), and the first answer stands.
        std::string why;
        if (events_->answerConfirmation(id, decision, &why)) {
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
            if (msg.is_object() && msg.contains(kQueryKey) && msg[kQueryKey].is_string()) {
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

bool StdioServer::askForPath(const std::string& path) {
    // One prompt per place per turn: a no is not asked again for what is inside it.
    for (const auto& d : declinedPaths_) {
        if (path.rfind(d, 0) == 0 &&
            (path.size() == d.size() || path[d.size()] == '/' || path[d.size()] == '\\')) {
            return false;
        }
    }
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

// gaiacpp's policy around a card: what runs unasked, and when nobody is left to ask.
ToolConfirmResult StdioServer::decide(const std::string& tool, const json& args,
                                      const std::function<ToolConfirmResult()>& ask) {
    const bool pathAccess = tool == kPathAccessPrompt;
    // Judged off the lock: it reads the filesystem and PATH. A risk note is for a person to read.
    const bool acceptable =
        acceptsEdit(tool, args, options_.editRoots) && !(args.is_object() && args.contains("_risk_note"));
    // Read off the lock: it looks at the files the command names.
    const bool shell = isShellTool(tool);
    const std::string command =
        shell && args.is_object() && args.contains("command") && args["command"].is_string()
            ? args["command"].get<std::string>()
            : "";
    const std::string unchecked = shell ? agent_.shellApprovalNote(command) : "";
    // Only a person may approve it (a question went unanswered this turn): no mode answers for them.
    const bool personOnly = agent_.needsPerson(tool, args);
    auto note = [this](const std::string& line) {
        std::lock_guard<std::mutex> logLock(logMutex_);
        log() << "[gaiacpp] " << line << std::endl;
    };
    bool workspace = false;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        // Full access here turns tool prompts off; it never opens another folder unasked. A command GAIA
        // can't check could reach one, so its card still shows.
        if (fullAccess_ && !pathAccess && !personOnly && unchecked.empty()) {
            return ToolConfirmResult::ALLOW_ONCE;
        }
        if ((acceptEdits_ || workspace_) && acceptable && !personOnly) return ToolConfirmResult::ALLOW_ONCE;
        workspace = workspace_ && !fullAccess_ && shell && !personOnly;
    }
    // Judged off the lock: it asks the workspace sandbox where the command would run.
    if (workspace && agent_.fenceShellCall(tool, args, options_.editRoots)) {
        note("runs " + tool + " in the workspace sandbox without asking");
        return ToolConfirmResult::ALLOW_ONCE;
    }
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (cancelled_ || inputClosed_ || hostGone_) {
            note("denied " + tool + ": " + (cancelled_ ? "the turn was cancelled" : "nobody is left to approve it"));
            return ToolConfirmResult::UNATTENDED;
        }
        ++openCards_;
        answered_.clear();
    }
    // The library gives up the NPU for a tool's card; the folder prompt is this server's own.
    if (pathAccess) agent_.releaseNpu();
    const ToolConfirmResult result = ask();
    // A person's yes or no (UNATTENDED is nobody's), counted on the turn's recalled procedures.
    if (!pathAccess && result != ToolConfirmResult::UNATTENDED) {
        agent_.notePersonDecision(tool, result != ToolConfirmResult::DENY);
    }
    std::lock_guard<std::mutex> lock(mutex_);
    --openCards_;
    if (result == ToolConfirmResult::ALLOW_ONCE && answered_ == "always" && !pathAccess) {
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

json StdioServer::switchableModels() {
    static const std::set<std::string> notChat = {"embeddings", "image", "reranker", "reranking", "transcription",
                                                  "realtime-transcription", "tts", "audio-generation",
                                                  "voice-design", "classification", "upscaling", "3d"};
    const json catalog = agent_.lemonade().listModels(true);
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
            bool saysChat = false, saysOther = false;
            for (const auto& l : m["labels"]) {
                if (!l.is_string()) continue;
                saysChat = saysChat || l.get<std::string>() == "chat";
                saysOther = saysOther || notChat.count(l.get<std::string>()) > 0;
            }
            chat = saysChat || !saysOther;
        }
        if (chat) ids.push_back(id);
    }
    return ids;
}

json StdioServer::runModelCommand(const std::string& arg) {
    const AgentConfig current = agent_.config();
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
    std::unique_ptr<HybridRouter> router;
    if (isHybridModel(arg)) {
        try {
            router = std::make_unique<HybridRouter>(
                HybridSettings::load(),
                [this](const json& body, int timeoutSec) { return agent_.lemonade().chatCompletions(body, timeoutSec); },
                [this](const std::string& model) { agent_.lemonade().refuseUnderLocalOnly(model); });
            // As a turn would: Local only refuses a cloud model before the switch, not at the first message.
            for (const auto& model : {router->settings().cheapModel, router->settings().strongModel,
                                      router->settings().classifierModel}) {
                agent_.lemonade().refuseUnderLocalOnly(model);
            }
            router->stopped = [this] { return cancelled_.load(); };
            wanted = router->settings().cheapModel;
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
    try {
        useModel(target);
    } catch (const std::exception& e) {
        return {{"type", "error"}, {"detail", e.what()}};
    }
    hybrid_ = std::move(router);  // a model picked by name stops routing
    if (hybrid_) {
        return {{"type", "final"},
                {"answer", "Switched to **hybrid**: each turn runs on `" + hybrid_->settings().cheapModel + "` or `" +
                               hybrid_->settings().strongModel + "`."}};
    }
    const AgentConfig now = agent_.config();
    const std::string provider = !cloudProviderOf(target).empty() ? cloudProviderOf(target)
                                                                  : agent_.resolveCloudProvider(now);
    return {{"type", "final"},
            {"answer", "Switched to **" + target + "** " +
                           (provider.empty() ? "(runs on this PC)." : "(cloud: chat is sent to " + provider + ").")}};
}

void StdioServer::useModel(const std::string& target) {
    const std::string nextEffort = options_.launchEffort.empty() ? savedThinkingLevel(target) : options_.launchEffort;
    AgentConfig cfg = agent_.config();
    cfg.modelId = target;
    cfg.reasoningEffort = nextEffort;
    const std::string provider = !cloudProviderOf(target).empty() ? cloudProviderOf(target)
                                                                  : agent_.resolveCloudProvider(cfg);
    applyStdioModel(cfg, target, options_.nativeTools, !provider.empty());
    resizeUnsetWindow(cfg, !provider.empty());
    agent_.setConfig(cfg);
    agent_.rebuildSystemPrompt();
    write(statusEvent());
}

std::optional<RouteDecision> StdioServer::routeTurn(const std::string& query) {
    if (!hybrid_) return std::nullopt;
    const RouteDecision d = hybrid_->decide(query);
    if (!d.notice.empty()) write({{"type", "status"}, {"message", d.notice}});
    if (d.model != agent_.config().modelId) {
        try {
            useModel(d.model);
        } catch (const std::exception& e) {
            const std::string why = explainHybridRouteFailure(hybrid_->settings(), d.model, e);
            if (why.empty()) throw;
            throw HybridModelError(why);
        }
    }
    hybrid_->ran(d);
    return d;
}

void StdioServer::resizeUnsetWindow(AgentConfig& cfg, bool cloud) const {
    if (options_.unsetWindow <= 0) return;
    cfg.contextSize = unsetWindowFor(cfg.modelId, cfg.baseUrl, options_.unsetWindow, cloud,
                                     [&] { return agent_.hostedContextWindow(cfg); });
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

json StdioServer::runSkillsCommand(const std::string& arg) {
    static const std::string usage =
        "`/skills` lists installed skills. Type `/<skill-name>` to run one. `/skills add <link>` shows what a skill or "
        "skills library holds — a GitHub repo or folder, `owner/repo`, a skills.sh page, or an https .zip — then "
        "`/skills add <link> confirm` adds it. Add `--allow-code` to also add skills that ship scripts.";
    // The apps offer each installed skill as a slash command, so a new one is sent at once.
    const auto sendSkills = [this]() -> size_t {
        json commands = json::array();
        for (const auto& [name, description] : agent_.rescanSkillCommands()) {
            commands.push_back({{"name", name}, {"description", description}});
        }
        const size_t count = commands.size();
        write({{"type", "status"}, {"message", ""}, {"skills", std::move(commands)}});
        return count;
    };
    if (!arg.empty()) {
        std::vector<std::string> words;
        std::istringstream in(arg);
        for (std::string w; in >> w;) words.push_back(w);
        if (words.size() < 2 || words[0] != "add") return {{"type", "error"}, {"detail", usage}};
        words.erase(words.begin());
        const auto link = std::find_if(words.begin(), words.end(),
                                       [](const std::string& w) { return w != "--allow-code" && w != "confirm"; });
        if (link != words.end()) write({{"type", "status"}, {"status", "working"}, {"message", "Reading " + *link + "…"}});
        json out = agent_.addSkillsFromLink(words);
        if (out.value("added", false)) sendSkills();
        out.erase("added");
        return out;
    }
    const size_t count = sendSkills();
    std::string listing;
    for (const auto& [name, description] : agent_.availableSkillCommands()) {
        listing += (listing.empty() ? "`" : ", `") + name + "`";
    }
    return {{"type", "final"},
            {"answer", "**Installed skills (" + std::to_string(count) + "):** " + (listing.empty() ? "none" : listing) +
                           "\n\n" + usage}};
}

// The store keeps no confidence score and no last-use time, so those keys are
// left out rather than sent as a number that would read as a measurement.
json StdioServer::memoryDump() {
    if (!options_.memory) {
        return {{"available", false}, {"reason", "Memory is off for this session (--no-memory)."}};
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
    agent_.clearHistory();
    if (hybrid_) hybrid_->reset();  // a new conversation is routed afresh
    grants_->clearAll();
    if (transcript_) transcript_->clear();
    listing([](SessionIndex& index) { index.cleared(); });
}

void StdioServer::runQuery(const std::string& query, bool events) {
    json terminal;
    std::optional<json> turn;  // an agent turn's result: the library writes its terminal event
    std::optional<RouteDecision> route;  // a hybrid session's pick for this turn
    bool userTurn = false;               // the user's own words went to the model
    try {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            lastMeasured_ = nullptr;  // a count from an earlier turn describes another load
        }
        if (events) {
            declinedPaths_.clear();
            const size_t before = agent_.history().size();
            turn = agent_.processEvents();
            if (turn && transcript_) recordTurn(before);
            if (!turn) terminal = inboxStatus("empty", "No events are waiting, so no turn was started.");
        } else if (cancelled_) {
            terminal = {{"type", "final"}, {"answer", ""}};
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
            } else if (trimmed == "/skills" || trimmed.rfind("/skills ", 0) == 0) {
                const size_t at = trimmed.find_first_not_of(' ', 7);
                terminal = runSkillsCommand(at == std::string::npos ? "" : trimmed.substr(at));
            } else {
                declinedPaths_.clear();
                route = routeTurn(query);
                // One turn's level never carries into the next: with none at launch, the level
                // saved for this model in Settings.
                if (options_.launchEffort.empty()) {
                    AgentConfig cfg = agent_.config();
                    const std::string saved = savedThinkingLevel(cfg.modelId);
                    if (cfg.reasoningEffort != saved) {
                        cfg.reasoningEffort = saved;
                        agent_.setConfig(cfg);
                    }
                }
                // The apps' Summarize long chats switch takes effect on the next message.
                if (AgentConfig cfg = agent_.config(); cfg.historyCompaction != historyCompactionEnabled()) {
                    cfg.historyCompaction = !cfg.historyCompaction;
                    agent_.setConfig(cfg);
                }
                const TurnMarker busy;  // another gaiacpp holds off its idle review while this turn has the model
                const size_t before = agent_.history().size();
                listing([&query](SessionIndex& index) { index.turnStarted(query); });
                if (transcript_) {
                    Message question;
                    question.role = MessageRole::USER;
                    question.content = query;
                    transcript_->begin({question});
                }
                try {
                    userTurn = true;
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
        const bool stopped = cancelled_.load();
        // A stop that ended the turn before it ran (the hybrid label, say) is a stop, not a failure.
        terminal = stopped && !turn ? json{{"type", "final"}, {"answer", ""}} : json{{"type", "error"}, {"detail", e.what()}};
    } catch (...) {
        // Anything else would end the process and the session with it.
        terminal = {{"type", "error"}, {"detail", "The turn failed with an unknown error"}};
    }
    if (userTurn && turn && turn->value("status", "success") != "error" && !cancelled_.load()) {
        keepForMemory(query, turn->value("result", ""));
    }
    if (turn && turn->value("status", "success") != "error") {
        // What the next message will find in the window, before the turn's last event. A meter never fails a turn.
        try {
            json measured;
            {
                std::lock_guard<std::mutex> lock(mutex_);
                measured = lastMeasured_;
            }
            // The turn's last count Lemonade made stands as the load; the forecast is this estimate's.
            json usage = withServerLoad(agent_.contextUsage(), measured);
            usage["type"] = "context_usage";
            write(usage);
        } catch (const std::exception& e) {
            std::lock_guard<std::mutex> logLock(logMutex_);
            log() << "[gaiacpp] could not measure the context: " << e.what() << std::endl;
        }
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
    std::string routedFailure;  // a routed model's failure, naming the hybrid setting that chose it
    if (turn && route && hybrid_ && turn->value("status", "") == "error") {
        std::string told = turn->value("result", "");
        const std::string llmError = "LLM error: ";
        if (const size_t at = told.find(llmError); at != std::string::npos) told = told.substr(at + llmError.size());
        routedFailure = explainHybridRouteFailure(hybrid_->settings(), route->model, std::runtime_error(told));
    }
    if (!routedFailure.empty()) events_->emitRunError(routedFailure);
    else if (turn) events_->emitRunResult(*turn);  // the routed model went out in the status ping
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
        wire.confirmTimeout = options_.confirmTimeout;
        wire.sink = [this](const json& event) { write(event); };
        wire.shellNote = [this](const std::string& command) { return agent_.shellApprovalNote(command); };
        wire.toolNote = [this](const std::string& tool) { return agent_.automationDeliveryWarning(tool); };
        wire.confirmPolicy = [this](const std::string& tool, const json& args,
                                    const std::function<ToolConfirmResult()>& ask) { return decide(tool, args, ask); };
        auto events = std::make_unique<StdioEvents>(std::move(wire), options_.dev);
        events_ = events.get();
        events_->attach(agent_);
        agent_.setOutputHandler(std::move(events));
        // After every model call Lemonade counted: the terminal UI's context meter.
        agent_.setContextCallback([this](const json& context) {
            {
                std::lock_guard<std::mutex> lock(mutex_);
                lastMeasured_ = context.value("measured", json());
            }
            json event = context;
            event["type"] = "context_usage";
            write(event);
        });
        agent_.setAllowedToolsStore(grants_);
        agent_.setPathAccessPrompt([this](const std::string& path) { return askForPath(path); });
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
            transcript_ = std::make_unique<SessionTranscript>(options_.historyFile);
            std::vector<Message> saved;
            for (auto& turn : transcript_->turns()) {
                saved.insert(saved.end(), std::make_move_iterator(turn.begin()), std::make_move_iterator(turn.end()));
            }
            if (!saved.empty()) agent_.setHistory(std::move(saved));
            if (!options_.sessionKind.empty()) {
                index_ = std::make_unique<SessionIndex>(options_.historyFile, options_.sessionKind);
            }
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
        if (!agent_.commandsAskKnown()) {
            // The first line said commands run sandboxed; one that says otherwise follows once the tool host answers.
            // The newest status line again, so nothing else in it goes back; statusEvent() reads state
            // that only this thread may.
            sandboxProbe_ = std::thread([this] {
                const std::string why = agent_.commandsAsk();
                if (why.empty()) return;
                json again;
                {
                    std::lock_guard<std::mutex> lock(outMutex_);
                    again = lastStatus_;
                }
                again["commands_ask"] = why;
                write(again);
            });
        }
        reader_ = std::thread([this] { pumpStdin(); });
        startMemoryUpkeep();
        for (;;) {
            Item item;
            {
                std::unique_lock<std::mutex> lock(mutex_);
                queueCv_.wait(lock, [this] { return !queue_.empty(); });
                item = queue_.front();
                queue_.pop_front();
                // In the same step as leaving the queue, so a cancel always finds the query.
                if (item.kind == Item::Query || item.kind == Item::Events) {
                    inFlight_ = true;
                    cancelled_ = item.cancelled;
                }
            }
            if (item.kind == Item::Stop) break;
            if (item.kind == Item::Clear) {
                clearConversation();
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
    if (upkeep_) {
        // As gaiapy's stdio does before it exits: the last turns' memories, bounded by the host's exit grace.
        const std::size_t left = upkeep_->drain(MemoryUpkeep::kExitWaitSeconds);
        if (left > 0) {
            std::lock_guard<std::mutex> lock(logMutex_);
            log() << "[gaiacpp] memory: " << left << " finished turn(s) not saved before exit" << std::endl;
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
    if (sandboxProbe_.joinable()) sandboxProbe_.join();
    return code;
}

}  // namespace gaia
