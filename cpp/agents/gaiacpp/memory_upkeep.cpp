// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "memory_upkeep.h"

#include <filesystem>
#include <fstream>
#include <iostream>
#include <random>
#include <sstream>
#include <stdexcept>
#include <system_error>

#include <gaia/skill_tool_host.h>
#include <gaia/tool_registry.h>

#include "learning.h"
#include "text_util.h"

namespace gaia {

using json = nlohmann::json;

namespace {

std::size_t wordCount(const std::string& text) {
    std::istringstream in(text);
    std::size_t n = 0;
    for (std::string w; in >> w;) ++n;
    return n;
}

std::string newCancelPath() {
    std::random_device rd;
    std::ostringstream name;
    name << "gaia-memory-cancel-" << std::hex << rd() << rd();
    std::error_code ec;
    // UTF-8, as the JSON it is sent in must be: a profile folder may hold any letters.
    return (std::filesystem::temp_directory_path(ec) / name.str()).u8string();
}

std::filesystem::path pathOf(const std::string& utf8) { return std::filesystem::u8path(utf8); }

}  // namespace

json upkeepToolCall(const std::string& tool, const json& args, const std::string& result, const std::string& error) {
    json call = {{"tool", tool}, {"arguments", args.is_null() ? json::object() : args}};
    // The result too when it failed: the host judges each call by gaiapy's own rules.
    call["result"] = result;
    if (!error.empty()) call["error"] = error;
    return call;
}

bool MemoryUpkeep::serverAllowed(const std::string& baseUrl) {
    // A cloud provider's endpoint takes the chat's own key, which the host is never sent.
    return detail::lowerAscii(baseUrl).find("api.fireworks.ai") == std::string::npos;
}

MemoryUpkeep::MemoryUpkeep(std::string python, std::function<bool()> busy)
    : python_(std::move(python)), busy_(std::move(busy)), cancelPath_(newCancelPath()) {
    request_ = [this](const std::string& method, const json& params) {
        if (!host_) throw std::logic_error("memory upkeep has no host for a server yet");
        return host_->requestBuiltin("memory", method, params);
    };
}

void MemoryUpkeep::useServer(const Server& server) {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    if (python_.empty() || (host_ && hostServer_ && *hostServer_ == server)) return;
    host_.reset();
    openFor_.clear();
    registry_ = std::make_unique<ToolRegistry>();
    SkillToolHostOptions options;
    options.python = python_;
    options.timeoutSec = kHostTimeoutSeconds;
    // A chat turn stops a job through its cancel file. The host itself is stopped on teardown, and
    // when the exit drain's deadline passes while memory is still opening, which no file can stop.
    options.cancelled = [this] { return kill_.load() || (opening_.load() && draining_.load() && interrupted()); };
    // The Python agent sends this key to this server only, and its embedder uses the same one.
    options.env = {{"LEMONADE_BASE_URL", server.baseUrl}, {"LEMONADE_API_KEY", server.apiKey}};
    host_ = std::make_unique<SkillToolHost>(*registry_, std::move(options));
    hostServer_ = server;
}

MemoryUpkeep::MemoryUpkeep(Request request, std::function<bool()> busy, std::string cancelPath)
    : request_(std::move(request)), busy_(std::move(busy)), cancelPath_(std::move(cancelPath)) {}

MemoryUpkeep::~MemoryUpkeep() {
    quit_ = true;
    kill_ = true;
    if (thread_.joinable()) thread_.join();
    std::error_code ec;
    if (!cancelPath_.empty()) std::filesystem::remove(pathOf(cancelPath_), ec);
}

bool MemoryUpkeep::worthKeeping(const std::string& userInput) { return wordCount(userInput) >= kMinWords; }

bool MemoryUpkeep::enqueue(UpkeepTurn turn) {
    {
        std::lock_guard<std::mutex> lock(mu_);
        tidyModel_ = turn.modelId;
    }
    // A short turn says no fact, but its tool calls can still teach one.
    const bool calls = turn.toolCalls.is_array() && !turn.toolCalls.empty();
    const bool outcome = !turn.procedures.empty() && !turn.decisions.empty();
    if (!worthKeeping(turn.userInput) && !calls && !outcome) return false;
    if (turn.toolCalls.is_array() && turn.toolCalls.size() > kMaxToolCalls) {
        turn.toolCalls.erase(turn.toolCalls.begin(), turn.toolCalls.end() - kMaxToolCalls);
    }
    std::lock_guard<std::mutex> lock(mu_);
    queue_.push_back(std::move(turn));
    while (queue_.size() > kMaxQueued) queue_.pop_front();
    return true;
}

std::size_t MemoryUpkeep::queued() const {
    std::lock_guard<std::mutex> lock(mu_);
    return queue_.size();
}

bool MemoryUpkeep::interrupted() const {
    if (draining_.load()) return std::chrono::steady_clock::now().time_since_epoch().count() >= drainEnds_.load();
    return busy_ && busy_();
}

void MemoryUpkeep::signalCancel() {
    if (cancelPath_.empty()) return;
    std::error_code ec;
    if (std::filesystem::exists(pathOf(cancelPath_), ec)) return;
    std::ofstream out(pathOf(cancelPath_));
    out.put('\n');
    if (!out) {
        std::cerr << "memory: could not stop saving for a chat turn: cannot create " << cancelPath_ << std::endl;
    }
}

bool MemoryUpkeep::openFor(const Server& server, const std::string& model) const {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    return (python_.empty() || (host_ && hostServer_ && *hostServer_ == server)) && openFor_ == model;
}

void MemoryUpkeep::open(const Server& server, const std::string& model) {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    useServer(server);
    if (openFor_ == model) return;
    opening_ = true;
    struct Done {
        std::atomic<bool>& flag;
        ~Done() { flag = false; }
    } done{opening_};
    request_("gaia/memory/open", {{"model", model}, {"base_url", server.baseUrl}});
    openFor_ = model;
}

void MemoryUpkeep::openOnce(const Server& server) {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    if (openTried_) return;
    std::string model;
    {
        std::lock_guard<std::mutex> lock(mu_);
        if (queue_.empty()) return;
        model = queue_.front().modelId;
    }
    openTried_ = true;
    if (!serverAllowed(server.baseUrl)) return;
    try {
        open(server, model);
    } catch (const std::exception& e) {
        // Each job tries again, and reports it with the turn it could not save.
        std::cerr << "memory: memory upkeep could not start: " << e.what() << std::endl;
    }
}

void MemoryUpkeep::prepare(const Server& server, const std::string& model) {
    if (!serverAllowed(server.baseUrl)) return;
    std::lock_guard<std::mutex> lock(mu_);
    wantOpen_ = std::make_pair(server, model);
}

void MemoryUpkeep::openWanted() {
    std::optional<std::pair<Server, std::string>> want;
    {
        std::lock_guard<std::mutex> lock(mu_);
        want.swap(wantOpen_);
    }
    if (!want) return;
    try {
        open(want->first, want->second);  // no model call: it may run while a chat is busy
    } catch (const std::exception& e) {
        std::cerr << "memory: could not open memory to recall learned procedures: " << e.what() << std::endl;
    }
}

std::optional<json> MemoryUpkeep::recall(const Server& server, const std::string& model, const std::string& goal,
                                         bool privateChat, std::chrono::milliseconds wait) {
    // A cloud provider's own endpoint: the host is never given its key, so memory never runs there.
    if (!serverAllowed(server.baseUrl)) return std::nullopt;
    const auto deadline = std::chrono::steady_clock::now() + wait;
    std::unique_lock<std::recursive_timed_mutex> hostLock(hostMu_, std::defer_lock);
    while (true) {
        if (!hostLock.try_lock_until(deadline)) {
            std::cerr << "memory: learned procedures were not recalled for this turn: memory was busy" << std::endl;
            return std::nullopt;
        }
        if (openFor(server, model)) break;
        hostLock.unlock();
        prepare(server, model);  // opened in the background: no turn waits on Python starting
        if (std::chrono::steady_clock::now() >= deadline) {
            std::cerr << "memory: learned procedures were not recalled for this turn: memory is still opening"
                      << std::endl;
            return std::nullopt;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    json params = {{"model", model}, {"base_url", server.baseUrl}, {"goal", goal}};
    if (privateChat) params["private"] = true;
    try {
        json reply = request_("gaia/memory/recall", params);
        if (!reply.is_object() || !reply.contains("prompt") || !reply["prompt"].is_string() ||
            !reply.contains("procedures") || !reply["procedures"].is_array()) {
            throw std::runtime_error("the memory host answered recall with " + reply.dump());
        }
        return reply;
    } catch (const std::exception& e) {
        std::cerr << "memory: learned procedures were not recalled for this turn: " << e.what() << std::endl;
        return std::nullopt;
    }
}

MemoryUpkeep::Outcome MemoryUpkeep::runNext(const Server& server, std::string* detail) {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    UpkeepTurn turn;
    {
        std::lock_guard<std::mutex> lock(mu_);
        if (queue_.empty()) return Outcome::Idle;
        turn = std::move(queue_.front());
        queue_.pop_front();
    }
    if (turn.stillAllowed && !turn.stillAllowed()) return Outcome::Dropped;
    if (!serverAllowed(server.baseUrl)) {
        if (detail) *detail = "this chat's model runs on a cloud provider's own endpoint";
        return Outcome::Dropped;
    }
    const auto requeue = [&] {
        // Back at the front, as gaiapy does; on a full queue it is the oldest, so it is the one dropped.
        std::lock_guard<std::mutex> lock(mu_);
        if (queue_.size() < kMaxQueued) queue_.push_front(std::move(turn));
    };
    try {
        // Memory's startup work, apart from the model call: only the drain's deadline can stop it.
        open(server, turn.modelId);
    } catch (const std::exception& e) {
        if (draining_.load() && interrupted()) {
            requeue();
            return Outcome::Interrupted;
        }
        if (detail) *detail = e.what();
        return Outcome::Failed;
    }
    if (interrupted()) {
        requeue();
        return Outcome::Interrupted;
    }
    std::string learned;
    if (!turn.lessonsDone && turn.toolCalls.is_array() && !turn.toolCalls.empty()) {
        // No model call: errors to avoid and fixes that worked, from what the calls returned.
        json p = {{"model", turn.modelId},     {"base_url", server.baseUrl}, {"session_id", turn.sessionId},
                  {"context", turn.context},   {"folder", turn.folder},      {"tool_calls", turn.toolCalls}};
        if (turn.eraseCount) p["erase_count"] = *turn.eraseCount;
        try {
            learned = request_("gaia/memory/tool_lessons", p).dump();
        } catch (const std::exception& e) {
            std::cerr << "memory: what a finished turn's tool calls taught was not saved: " << e.what() << std::endl;
        }
        turn.lessonsDone = true;
    }
    if (!turn.outcomeDone && !turn.procedures.empty() && !turn.decisions.empty()) {
        json p = {{"model", turn.modelId},
                  {"base_url", server.baseUrl},
                  {"procedures", turn.procedures},
                  {"decisions", turn.decisions}};
        if (turn.eraseCount) p["erase_count"] = *turn.eraseCount;
        try {
            const std::string counted = request_("gaia/memory/procedure_outcome", p).dump();
            learned += (learned.empty() ? "" : "; ") + std::string("procedures: ") + counted;
        } catch (const std::exception& e) {
            std::cerr << "memory: a finished turn was not counted on the procedures it used: " << e.what()
                      << std::endl;
        }
        turn.outcomeDone = true;
    }
    if (!worthKeeping(turn.userInput)) {
        if (detail) *detail = "tool calls: " + (learned.empty() ? std::string("not replayed") : learned);
        return Outcome::Saved;
    }
    json params = {{"model", turn.modelId},
                   {"base_url", server.baseUrl},
                   {"session_id", turn.sessionId},
                   {"user_input", turn.userInput},
                   {"assistant_response", turn.answer},
                   {"tool_calls", turn.toolCalls},
                   {"said_at", turn.saidAt},
                   {"user_forgot", turn.userForgot},
                   {"saved_ids", turn.savedIds},
                   {"context", turn.context},
                   {"folder", turn.folder}};
    if (turn.eraseCount) params["erase_count"] = *turn.eraseCount;
    json proposed;
    try {
        proposed = requestStoppable("gaia/memory/extract", std::move(params));
    } catch (const std::exception& e) {
        if (detail) *detail = e.what();
        return Outcome::Failed;
    }
    if (proposed.is_object() && proposed.value("cancelled", false)) {
        requeue();
        return Outcome::Interrupted;
    }
    if (!proposed.is_object() || !proposed.contains("token") || !proposed["token"].is_string()) {
        if (detail) *detail = "the memory host gave no token: " + proposed.dump();
        return Outcome::Failed;
    }
    // Asked again: the chat may have gone private while the model read it.
    if (turn.stillAllowed && !turn.stillAllowed()) return Outcome::Dropped;
    json counts;
    try {
        counts = request_("gaia/memory/apply", {{"token", proposed["token"]}});
    } catch (const std::exception& e) {
        if (detail) *detail = e.what();
        return Outcome::Failed;
    }
    if (detail) *detail = counts.dump() + (learned.empty() ? "" : "; tool calls: " + learned);
    return Outcome::Saved;
}

json MemoryUpkeep::requestStoppable(const std::string& method, json params) {
    std::error_code ec;
    if (!cancelPath_.empty()) {
        std::filesystem::remove(pathOf(cancelPath_), ec);
        params["cancel_file"] = cancelPath_;
    }
    // While the model reads, a chat turn (or the drain's deadline) drops the cancel file the host watches.
    std::atomic<bool> done{false};
    std::thread watcher;
    if (!cancelPath_.empty()) {
        watcher = std::thread([&] {
            while (!done.load()) {
                if (interrupted()) {
                    signalCancel();
                    return;
                }
                std::this_thread::sleep_for(std::chrono::milliseconds(50));
            }
        });
    }
    struct Join {
        std::atomic<bool>& done;
        std::thread& t;
        ~Join() {
            done = true;
            if (t.joinable()) t.join();
        }
    } join{done, watcher};
    return request_(method, params);
}

bool MemoryUpkeep::tidyDue() const {
    std::lock_guard<std::mutex> lock(mu_);
    return !tidyDone_ && !tidyModel_.empty() && tidyModel_ != tidyHeldFor_;
}

MemoryUpkeep::Outcome MemoryUpkeep::runTidy(const Server& server, std::string* detail) {
    std::lock_guard<std::recursive_timed_mutex> hostLock(hostMu_);
    if (!tidyDue()) return Outcome::Idle;
    std::string model;
    {
        std::lock_guard<std::mutex> lock(mu_);
        model = tidyModel_;
    }
    if (!serverAllowed(server.baseUrl)) {
        tidyHeldFor_ = model;
        if (detail) *detail = "this chat's model runs on a cloud provider's own endpoint";
        return Outcome::Dropped;
    }
    if (interrupted()) return Outcome::Interrupted;
    json reply;
    try {
        open(server, model);
        reply = requestStoppable("gaia/memory/tidy", {{"model", model}, {"base_url", server.baseUrl}});
    } catch (const std::exception& e) {
        if (draining_.load() && interrupted()) return Outcome::Interrupted;
        tidyDone_ = true;  // said once; the next run of gaiacpp tries again
        if (detail) *detail = e.what();
        return Outcome::Failed;
    }
    if (reply.is_object() && reply.value("cancelled", false)) return Outcome::Interrupted;
    if (reply.is_object() && reply.value("held", "") == "cloud") {
        // gaiapy's rule: it reads older chats and memories into the model, so it waits for a local one.
        tidyHeldFor_ = model;
        if (detail) *detail = "the chat model runs in the cloud; it waits for a local model";
        return Outcome::Dropped;
    }
    tidyDone_ = true;
    if (detail) *detail = reply.dump();
    return Outcome::Saved;
}

void MemoryUpkeep::start(std::function<Server()> server) {
    server_ = std::move(server);
    thread_ = std::thread([this] { loop(); });
}

void MemoryUpkeep::loop() {
    const auto quiet = std::chrono::seconds(kIdleSeconds);
    auto lastBusy = std::chrono::steady_clock::now();
    std::string serverProblem;
    while (!quit_.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        openWanted();
        if (queued() == 0 && !tidyDue()) continue;
        Server server;
        try {
            server = server_();
        } catch (const std::exception& e) {
            // The turns stay queued; said once, not every poll.
            if (serverProblem != e.what()) std::cerr << "memory: saving waits: " << e.what() << std::endl;
            serverProblem = e.what();
            continue;
        }
        serverProblem.clear();
        openOnce(server);  // memory's startup work, done while the chat that queued it is still running
        if (busy_ && busy_()) {
            lastBusy = std::chrono::steady_clock::now();
            continue;
        }
        if (std::chrono::steady_clock::now() - lastBusy < quiet) continue;
        if (anotherGaiacppIsBusy()) {
            lastBusy = std::chrono::steady_clock::now();
            continue;
        }
        std::string detail;
        Outcome outcome = Outcome::Failed;
        if (queued() == 0) {
            // The turns first, while they are fresh; then gaiapy's once-a-session upkeep.
            try {
                outcome = runTidy(server, &detail);
            } catch (const std::exception& e) {
                outcome = Outcome::Failed;
                detail = e.what();
                tidyDone_ = true;
            }
            if (outcome == Outcome::Saved) std::cerr << "memory: tidied: " << detail << std::endl;
            if (outcome == Outcome::Failed) std::cerr << "memory: could not tidy memory: " << detail << std::endl;
            if (outcome == Outcome::Interrupted) std::cerr << "memory: tidying paused for a chat turn" << std::endl;
            if (outcome == Outcome::Dropped) std::cerr << "memory: tidying waits: " << detail << std::endl;
            if (outcome == Outcome::Interrupted) lastBusy = std::chrono::steady_clock::now();
            continue;
        }
        try {
            outcome = runNext(server, &detail);
        } catch (const std::exception& e) {
            detail = e.what();
        } catch (...) {
            // Anything else would end the process and every chat with it.
            detail = "unknown error";
        }
        switch (outcome) {
            case Outcome::Saved:
                std::cerr << "memory: kept from a finished turn: " << detail << std::endl;
                break;
            case Outcome::Failed:
                std::cerr << "memory: a finished turn was not saved: " << detail << std::endl;
                break;
            case Outcome::Interrupted:
                std::cerr << "memory: saving paused for a chat turn" << std::endl;
                break;
            case Outcome::Dropped:
                std::cerr << "memory: a finished turn was not saved: "
                          << (detail.empty() ? "its chat's memory was switched off or made private" : detail)
                          << std::endl;
                break;
            case Outcome::Idle:
                break;
        }
        // The next queued turn follows at once; after a pause or a failure, only once it is quiet again.
        const bool again = outcome == Outcome::Interrupted || outcome == Outcome::Failed;
        lastBusy = std::chrono::steady_clock::now() - (again ? std::chrono::seconds(0) : quiet);
    }
}

std::size_t MemoryUpkeep::drain(int seconds) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(seconds);
    drainEnds_ = deadline.time_since_epoch().count();
    draining_ = true;  // from here only the deadline stops a model call, as gaiapy's bounded wait does
    quit_ = true;      // the job in flight finishes; the loop starts no other
    if (thread_.joinable()) thread_.join();
    Server server;
    try {
        server = server_ ? server_() : Server{};
    } catch (const std::exception& e) {
        std::cerr << "memory: " << queued() << " finished turn(s) were not saved: " << e.what() << std::endl;
        return queued();
    }
    while (queued() > 0 && std::chrono::steady_clock::now() < deadline) {
        std::string detail;
        Outcome outcome = Outcome::Failed;
        try {
            outcome = runNext(server, &detail);
        } catch (const std::exception& e) {
            detail = e.what();
        }
        if (outcome == Outcome::Saved) std::cerr << "memory: kept from a finished turn: " << detail << std::endl;
        if (outcome == Outcome::Failed || (outcome == Outcome::Dropped && !detail.empty())) {
            std::cerr << "memory: a finished turn was not saved: " << detail << std::endl;
        }
        if (outcome == Outcome::Interrupted) break;  // the deadline passed mid-call
    }
    return queued();
}

}  // namespace gaia
