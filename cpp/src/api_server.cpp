// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// ApiServer — OpenAI-compatible HTTP server wrapping a GAIA Agent.

#include "gaia/api_server.h"
#include "text_util.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <future>
#include <iostream>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_set>
#include <vector>

#include <httplib.h>

#include "gaia/agent.h"
#include "gaia/console.h"
#include "gaia/json_utils.h"
#include "gaia/secrets.h"
#include "gaia/session.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"
#include "masked_or_withheld.h"

#ifndef GAIA_CORE_VERSION
#error "GAIA_CORE_VERSION must be defined by the build (see cpp/CMakeLists.txt)"
#endif

namespace gaia {

namespace {

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

std::string generateCompletionId() {
    static std::atomic<uint64_t> counter{0};
    auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                  std::chrono::system_clock::now().time_since_epoch())
                  .count();
    return "chatcmpl-" + std::to_string(ms) + "-" +
           std::to_string(counter.fetch_add(1, std::memory_order_relaxed));
}

int64_t unixTimestamp() {
    return std::chrono::duration_cast<std::chrono::seconds>(
               std::chrono::system_clock::now().time_since_epoch())
        .count();
}

json errorJson(const std::string& message, const std::string& type,
               const std::string& code = "") {
    json err = {{"error", {{"message", message}, {"type", type}}}};
    if (!code.empty()) err["error"]["code"] = code;
    return err;
}

void sendError(httplib::Response& res, int status, const std::string& message,
               const std::string& type, const std::string& code = "") {
    res.status = status;
    res.set_content(errorJson(message, type, code).dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
}

// Compares every byte of the longer input so timing doesn't leak the key.
bool constantTimeEquals(const std::string& a, const std::string& b) {
    const size_t n = std::max(a.size(), b.size());
    unsigned char diff = static_cast<unsigned char>(a.size() != b.size());
    for (size_t i = 0; i < n; ++i) {
        unsigned char ca = i < a.size() ? static_cast<unsigned char>(a[i]) : 0;
        unsigned char cb = i < b.size() ? static_cast<unsigned char>(b[i]) : 0;
        diff |= static_cast<unsigned char>(ca ^ cb);
    }
    return diff == 0;
}

// localhost, ::1, or a literal IPv4 address in 127.0.0.0/8 — never a name
// that merely starts with "127." (DNS rebinding).
bool isLoopbackHost(const std::string& host) {
    if (host == "localhost" || host == "::1") return true;
    int octets = 0, first = -1;
    size_t i = 0;
    while (i < host.size()) {
        size_t digits = 0;
        int value = 0;
        while (i < host.size() && host[i] >= '0' && host[i] <= '9' && digits < 3) {
            value = value * 10 + (host[i++] - '0');
            ++digits;
        }
        if (digits == 0 || value > 255) return false;
        if (++octets == 1) first = value;
        if (i == host.size()) break;
        if (host[i++] != '.' || i == host.size()) return false;
    }
    return octets == 4 && first == 127;
}

// Hostname part of a Host header: "localhost:8200" -> "localhost", "[::1]:80" -> "::1".
std::string hostHeaderName(const std::string& hostHeader) {
    if (!hostHeader.empty() && hostHeader[0] == '[') {
        auto close = hostHeader.find(']');
        return close == std::string::npos ? hostHeader : hostHeader.substr(1, close - 1);
    }
    return hostHeader.substr(0, hostHeader.find(':'));
}

// Agent signals "already running" only through these messages (src/agent.cpp):
// InFlightGuard in processQuery and the guard in setHistory.
bool isAgentBusyError(const std::exception& e) {
    const std::string what = e.what();
    return what.find("not re-entrant") != std::string::npos ||
           what.find("while processQuery() is running") != std::string::npos;
}

/// A client error that maps to an HTTP 4xx response.
struct RequestError : std::runtime_error {
    int status;
    RequestError(int s, const std::string& msg) : std::runtime_error(msg), status(s) {}
};

std::vector<std::uint8_t> base64Decode(const std::string& in) {
    auto val = [](unsigned char c) -> int {
        if (c >= 'A' && c <= 'Z') return c - 'A';
        if (c >= 'a' && c <= 'z') return c - 'a' + 26;
        if (c >= '0' && c <= '9') return c - '0' + 52;
        if (c == '+' || c == '-') return 62;
        if (c == '/' || c == '_') return 63;
        return -1;
    };
    std::vector<std::uint8_t> out;
    out.reserve(in.size() * 3 / 4);
    uint32_t buf = 0;
    int bits = 0;
    bool padding = false;
    for (unsigned char c : in) {
        if (c == '=') { padding = true; continue; }
        if (c == '\r' || c == '\n') continue;
        int v = val(c);
        if (v < 0 || padding) throw RequestError(400, "image data URI is not valid base64");
        buf = (buf << 6) | static_cast<uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<std::uint8_t>((buf >> bits) & 0xFF));
        }
    }
    return out;
}

Image imageFromPart(const json& part) {
    std::string url;
    const json& iu = part.contains("image_url") ? part["image_url"] : json();
    if (iu.is_string()) url = iu.get<std::string>();
    else if (iu.is_object() && iu.contains("url") && iu["url"].is_string())
        url = iu["url"].get<std::string>();
    else throw RequestError(400, "image_url content part has no url");

    // Only inline images: fetching remote URLs would make the server an SSRF proxy.
    if (url.rfind("data:", 0) != 0) {
        throw RequestError(400, "only data: URIs are supported for image_url; "
                                "send the image inline as base64");
    }
    auto comma = url.find(',');
    if (comma == std::string::npos) throw RequestError(400, "malformed image data URI");
    std::string meta = url.substr(5, comma - 5);
    const std::string suffix = ";base64";
    if (meta.size() < suffix.size() ||
        meta.compare(meta.size() - suffix.size(), suffix.size(), suffix) != 0) {
        throw RequestError(400, "image data URI must be base64-encoded");
    }
    std::string mime = meta.substr(0, meta.size() - suffix.size());
    auto bytes = base64Decode(url.substr(comma + 1));
    if (bytes.size() > GAIA_MAX_IMAGE_BYTES) {
        throw RequestError(413, "image exceeds " + std::to_string(GAIA_MAX_IMAGE_BYTES) +
                                    " bytes");
    }
    try {
        return Image::fromBytes(std::move(bytes), mime).fitWithin();
    } catch (const std::invalid_argument& e) {
        throw RequestError(400, std::string("invalid image: ") + e.what());
    }
}

/// Text and images of one OpenAI message `content`.
void parseContent(const json& content, bool allowImages, std::string& text,
                  std::vector<Image>& images, const std::string& imagesOff = "") {
    if (content.is_string()) { text = content.get<std::string>(); return; }
    if (content.is_null()) return;
    if (!content.is_array()) throw RequestError(400, "message content must be a string or array");
    for (const auto& part : content) {
        const std::string type = part.is_object() ? part.value("type", "") : "";
        if (type == "text") {
            if (!text.empty()) text += "\n";
            text += part.value("text", "");
        } else if (type == "image_url" && allowImages && !imagesOff.empty()) {
            throw RequestError(400, imagesOff);
        } else if (type == "image_url" && allowImages) {
            images.push_back(imageFromPart(part));
        } else {
            throw RequestError(400, "unsupported content part type '" + type + "'");
        }
    }
}

struct Conversation {
    std::vector<Message> history;
    Message finalTurn;
};

/// OpenAI `messages` -> prior history + the final user turn.
Conversation parseConversation(const json& messages, bool rejectSystem, const std::string& imagesOff) {
    if (!messages.is_array() || messages.empty()) {
        throw RequestError(400, "'messages' is required and must be a non-empty array");
    }
    Conversation conv;
    for (size_t i = 0; i < messages.size(); ++i) {
        const json& m = messages[i];
        if (!m.is_object() || !m.contains("role") || !m["role"].is_string()) {
            throw RequestError(400, "messages[" + std::to_string(i) + "] has no role");
        }
        const std::string role = m["role"].get<std::string>();
        const json content = m.contains("content") ? m["content"] : json();
        const bool last = i + 1 == messages.size();

        if (role == "system" || role == "developer") {
            if (rejectSystem) {
                throw RequestError(400, "system messages are not accepted: the agent owns "
                                        "its system prompt");
            }
            continue;
        }
        if (role == "user") {
            std::string text;
            std::vector<Image> images;
            parseContent(content, true, text, images, imagesOff);
            Message msg = Message::fromUser(text, images);
            if (last) conv.finalTurn = std::move(msg);
            else conv.history.push_back(std::move(msg));
            continue;
        }
        if (role == "assistant") {
            if (m.contains("tool_calls") && !m["tool_calls"].empty()) {
                throw RequestError(400, "client-side tool_calls are not supported; "
                                        "the agent runs its own tools");
            }
            std::string text;
            std::vector<Image> none;
            parseContent(content, false, text, none);
            Message msg;
            msg.role = MessageRole::ASSISTANT;
            msg.content = text;
            conv.history.push_back(std::move(msg));
            if (last) break;
            continue;
        }
        throw RequestError(400, "unsupported message role '" + role + "'");
    }
    if (messages.back().value("role", "") != "user") {
        throw RequestError(400, "the last message must have role 'user'");
    }
    return conv;
}

json chunkJson(const std::string& id, int64_t created, const std::string& model,
               json delta, json finishReason) {
    return {{"id", id},
            {"object", "chat.completion.chunk"},
            {"created", created},
            {"model", model},
            {"choices", json::array({{{"index", 0},
                                      {"delta", std::move(delta)},
                                      {"finish_reason", std::move(finishReason)}}})}};
}

std::string sseFrame(const json& j) { return "data: " + j.dump(-1, ' ', false, json::error_handler_t::replace) + "\n\n"; }

std::string truncateForEvent(const std::string& s, size_t max = 4096) {
    if (s.size() <= max) return s;
    while (max > 0 && (static_cast<unsigned char>(s[max]) & 0xC0) == 0x80) --max;
    return s.substr(0, max) + "...[truncated]";
}

// ---------------------------------------------------------------------------
// Streaming plumbing
// ---------------------------------------------------------------------------

/// One streaming completion: agent-thread producer, HTTP-thread consumer.
class StreamSession {
public:
    /// `holdAnswer`: an answer check may send the answer back, so reply text waits until the
    /// reply turns out to be a step (a tool starts) and the accepted answer is sent at the end.
    StreamSession(std::string id, int64_t created, std::string model, bool holdAnswer)
        : id_(std::move(id)), created_(created), model_(std::move(model)), holdAnswer_(holdAnswer) {}

    // ---- producer side (agent thread) ----

    void token(const std::string& tok) {
        std::lock_guard<std::mutex> lk(mu_);
        std::string out;
        for (char c : tok) {
            if (gate_ == Gate::Hold) break;
            if (gate_ == Gate::Undecided) {
                if (std::isspace(static_cast<unsigned char>(c))) continue;
                turnStart_ = contentSent_.size();
                // A JSON envelope or fenced block is a tool call / planning
                // reply, not answer prose.
                if (c == '{' || c == '`') { gate_ = Gate::Hold; break; }
                gate_ = Gate::Pass;
                atLineStart_ = false;
                if (!contentSent_.empty() || !held_.empty()) out += "\n\n";
            } else if (atLineStart_ && c == '{') {
                // Prose that turns into a JSON tool call: stop before the JSON.
                gate_ = Gate::Hold;
                break;
            }
            out += c;
            if (c == '\n') atLineStart_ = true;
            else if (!std::isspace(static_cast<unsigned char>(c))) atLineStart_ = false;
        }
        if (out.empty()) return;
        if (holdAnswer_) held_ += out;
        else pushContentLocked(out);
    }

    /// A tool started, so the held text was a step's preamble, not an answer.
    void releaseHeld() {
        std::lock_guard<std::mutex> lk(mu_);
        if (held_.empty()) return;
        pushContentLocked(held_);
        held_.clear();
    }

    /// The answer check sent the held answer back; it never reaches the client.
    void dropHeld() {
        std::lock_guard<std::mutex> lk(mu_);
        held_.clear();
    }

    void turnEnd() {
        std::lock_guard<std::mutex> lk(mu_);
        gate_ = Gate::Undecided;
        atLineStart_ = true;
    }

    void event(json ev) {
        std::lock_guard<std::mutex> lk(mu_);
        json c = chunkJson(id_, created_, model_, json::object(), nullptr);
        c["gaia"] = std::move(ev);
        frames_.push_back(sseFrame(c));
        cv_.notify_all();
    }

    void finish() {
        std::lock_guard<std::mutex> lk(mu_);
        finished_ = true;
        cv_.notify_all();
    }

    // ---- consumer side (HTTP thread) ----

    /// Waits up to `wait` for frames; returns them and whether the producer finished.
    std::deque<std::string> take(std::chrono::milliseconds wait, bool& finished) {
        std::unique_lock<std::mutex> lk(mu_);
        cv_.wait_for(lk, wait, [this] { return !frames_.empty() || finished_; });
        std::deque<std::string> out;
        out.swap(frames_);
        finished = finished_ && out.empty();
        return out;
    }

    /// What must still be sent so the streamed content ends with `answer`.
    std::string reconcile(const std::string& answer) {
        std::lock_guard<std::mutex> lk(mu_);
        held_.clear();  // the result carries the accepted answer
        const std::string want = detail::trim(answer);
        const std::string sent = detail::trim(contentSent_);
        if (want.empty()) return "";
        if (sent.size() >= want.size() &&
            sent.compare(sent.size() - want.size(), want.size(), want) == 0) {
            return "";
        }
        // This reply's prose went out as it arrived and stopped where it looked like JSON.
        size_t from = contentSent_.find_first_not_of(" \t\r\n", turnStart_);
        if (from != std::string::npos) {
            std::string started = contentSent_.substr(from);
            if (want.compare(0, started.size(), started) != 0) started = detail::trim(started);
            if (want.compare(0, started.size(), started) == 0) return want.substr(started.size());
        }
        return contentSent_.empty() ? want : "\n\n" + want;
    }

    const std::string& id() const { return id_; }
    int64_t created() const { return created_; }
    const std::string& model() const { return model_; }

private:
    enum class Gate { Undecided, Pass, Hold };

    void pushContentLocked(const std::string& text) {
        contentSent_ += text;
        frames_.push_back(sseFrame(chunkJson(id_, created_, model_,
                                             {{"content", text}}, nullptr)));
        cv_.notify_all();
    }

    std::string id_;
    int64_t created_;
    std::string model_;

    std::mutex mu_;
    std::condition_variable cv_;
    std::deque<std::string> frames_;
    bool finished_ = false;
    Gate gate_ = Gate::Undecided;
    bool atLineStart_ = true;
    std::string contentSent_;
    size_t turnStart_ = 0;  // where this reply's text starts in contentSent_
    const bool holdAnswer_;
    std::string held_;
};

/// The agent's OutputHandler while served: forwards to the active stream, if any.
class ServerOutputHandler : public OutputHandler {
public:
    void attach(std::shared_ptr<StreamSession> s) {
        std::lock_guard<std::mutex> lk(mu_);
        session_ = std::move(s);
        pendingTool_.clear();
    }
    void detach() { attach(nullptr); }

    void printProcessingStart(const std::string&, int, const std::string&) override {}
    void printStepHeader(int step, int limit) override {
        emit({{"type", "step"}, {"step", step}, {"limit", limit}});
    }
    void printStateInfo(const std::string& m) override { emit({{"type", "state"}, {"message", m}}); }
    void printThought(const std::string& t) override {
        if (!t.empty()) emit({{"type", "thought"}, {"content", t}});
    }
    void printGoal(const std::string& g) override {
        if (!g.empty()) emit({{"type", "goal"}, {"content", g}});
    }
    void printPlan(const json& plan, int) override { emit({{"type", "plan"}, {"plan", plan}}); }
    void printToolUsage(const std::string& name) override {
        std::shared_ptr<StreamSession> s;
        {
            std::lock_guard<std::mutex> lk(mu_);
            pendingTool_ = name;
            s = session_;
        }
        if (s) s->releaseHeld();
    }
    void printToolComplete() override {}
    void prettyPrintJson(const json& data, const std::string& title) override {
        std::string tool;
        {
            std::lock_guard<std::mutex> lk(mu_);
            tool = pendingTool_;
        }
        if (title == "Tool Args") {
            emit({{"type", "tool_start"}, {"tool", tool}, {"args", data}});
        } else if (title == "Tool Result") {
            emit({{"type", "tool_end"}, {"tool", tool}, {"result", truncateForEvent(data.dump(-1, ' ', false, json::error_handler_t::replace))}});
        }
    }
    void printError(const std::string& m) override { emit({{"type", "error"}, {"message", m}}); }
    void printWarning(const std::string& m) override { emit({{"type", "warning"}, {"message", m}}); }
    // The review note is the model's, not the client's: only that a check runs is sent.
    void printAnswerRetracted(const std::string&) override {
        if (auto s = current()) {
            s->dropHeld();
            s->event({{"type", "answer_check"}, {"message", "Checking the answer"}});
        }
    }
    void printInfo(const std::string&) override {}
    void startProgress(const std::string&) override {}
    void stopProgress() override {}
    void printFinalAnswer(const std::string&, const UsageStats&) override {}
    void printCompletion(int, int) override {}

    void printStreamToken(const std::string& token) override {
        if (auto s = current()) s->token(token);
    }
    void printStreamEnd() override {
        if (auto s = current()) s->turnEnd();
    }

private:
    std::shared_ptr<StreamSession> current() {
        std::lock_guard<std::mutex> lk(mu_);
        return session_;
    }
    void emit(json ev) {
        if (auto s = current()) s->event(std::move(ev));
    }

    std::mutex mu_;
    std::shared_ptr<StreamSession> session_;
    std::string pendingTool_;
};

} // namespace

// ---------------------------------------------------------------------------
// Impl
// ---------------------------------------------------------------------------

// A connection that has shown no key holds a worker for at most kReadTimeout at
// a time: idle, part-way through its request line and headers, or sending a
// body that was refused. kMaxWorkers is how many can wait at once.
constexpr size_t kWorkers = 8;
constexpr size_t kMaxWorkers = 128;
constexpr size_t kMaxPoolWorkers = 64;
constexpr size_t kMaxQueuedRequests = 256;
constexpr std::chrono::seconds kReadTimeout{5};

struct ApiServer::Impl {
    struct WorkerSlot {
        size_t id = 0;
        Agent* agent = nullptr;
        ServerOutputHandler* handler = nullptr;  // owned by the agent
        std::atomic<bool> inUse{false};
        std::atomic<uint64_t> requests{0};
        std::atomic<uint64_t> errors{0};
        std::atomic<uint64_t> totalTokens{0};
        std::atomic<int64_t> lastDurationMs{0};
    };

    enum class AcquireStatus {
        Acquired,
        Busy,
        QueueFull,
        Stopping,
        Disconnected,
    };

    std::vector<std::unique_ptr<WorkerSlot>> workers;
    ServerOptions opts;
    httplib::Server server;
    std::shared_ptr<SessionStore> sessionStore;
    std::atomic<size_t> activeWorkers{0};
    std::atomic<size_t> queuedCount{0};
    std::mutex poolMu;
    std::condition_variable poolCv;
    std::deque<uint64_t> waitQueue;
    uint64_t nextTicket = 0;
    std::atomic<bool> stopping{false};
    std::atomic<int> boundPort{0};
    int64_t startedAt = unixTimestamp();

    /// Holds one checked-out worker slot; releases it and wakes waiters on destruction.
    struct SlotLease {
        Impl& impl;
        WorkerSlot* slot = nullptr;
        SlotLease(Impl& i, WorkerSlot* s) : impl(i), slot(s) {}
        SlotLease(const SlotLease&) = delete;
        SlotLease& operator=(const SlotLease&) = delete;
        ~SlotLease() {
            if (!slot) return;
            {
                std::lock_guard<std::mutex> lk(impl.poolMu);
                slot->inUse.store(false);
                impl.activeWorkers.fetch_sub(1);
            }
            impl.poolCv.notify_all();
        }
    };

    Impl(std::vector<Agent*> agents, ServerOptions o) : opts(std::move(o)) {
        if (agents.empty()) {
            throw std::invalid_argument("ApiServer needs at least one agent worker");
        }
        if (agents.size() > kMaxPoolWorkers) {
            throw std::invalid_argument("ApiServer accepts at most " + std::to_string(kMaxPoolWorkers) +
                                        " workers, got " + std::to_string(agents.size()));
        }
        std::unordered_set<Agent*> seen;
        for (Agent* a : agents) {
            if (!a) {
                throw std::invalid_argument("ApiServer worker agent pointer must not be null");
            }
            if (!seen.insert(a).second) {
                throw std::invalid_argument("ApiServer worker list contains duplicate agent pointers");
            }
        }
        // Allocate all slots and handlers before mutating any agent.
        std::vector<std::unique_ptr<WorkerSlot>> newSlots;
        std::vector<std::unique_ptr<ServerOutputHandler>> newHandlers;
        newSlots.reserve(agents.size());
        newHandlers.reserve(agents.size());
        for (size_t i = 0; i < agents.size(); ++i) {
            auto slot = std::make_unique<WorkerSlot>();
            slot->id = i;
            slot->agent = agents[i];
            auto h = std::make_unique<ServerOutputHandler>();
            slot->handler = h.get();
            newSlots.push_back(std::move(slot));
            newHandlers.push_back(std::move(h));
        }
        for (size_t i = 0; i < agents.size(); ++i) {
            agents[i]->setOutputHandler(std::move(newHandlers[i]));
        }
        workers = std::move(newSlots);
    }

    Agent& primaryAgent() const { return *workers.front()->agent; }

    WorkerSlot* findFreeSlotLocked() {
        for (const auto& w : workers) {
            if (!w->inUse.load()) {
                w->inUse.store(true);
                activeWorkers.fetch_add(1);
                return w.get();
            }
        }
        return nullptr;
    }

    std::shared_ptr<SlotLease> makeLeaseLocked(WorkerSlot* s) {
        try {
            return std::make_shared<SlotLease>(*this, s);
        } catch (...) {
            s->inUse.store(false);
            activeWorkers.fetch_sub(1);
            throw;
        }
    }

    std::shared_ptr<SlotLease> tryAcquireSlot() {
        std::lock_guard<std::mutex> lk(poolMu);
        if (stopping.load() || !waitQueue.empty()) return nullptr;
        if (WorkerSlot* s = findFreeSlotLocked()) {
            return makeLeaseLocked(s);
        }
        return nullptr;
    }

    AcquireStatus acquireSlot(const httplib::Request& req, std::shared_ptr<SlotLease>& out) {
        std::unique_lock<std::mutex> lk(poolMu);
        if (stopping.load()) return AcquireStatus::Stopping;
        if (waitQueue.empty()) {
            if (WorkerSlot* s = findFreeSlotLocked()) {
                out = makeLeaseLocked(s);
                return AcquireStatus::Acquired;
            }
        }
        if (opts.maxQueuedRequests == 0) return AcquireStatus::Busy;
        if (waitQueue.size() >= opts.maxQueuedRequests) return AcquireStatus::QueueFull;

        const uint64_t ticket = nextTicket++;
        waitQueue.push_back(ticket);
        queuedCount.store(waitQueue.size());
        auto leaveQueue = [this, ticket] {
            auto it = std::find(waitQueue.begin(), waitQueue.end(), ticket);
            if (it != waitQueue.end()) waitQueue.erase(it);
            queuedCount.store(waitQueue.size());
        };

        for (;;) {
            if (stopping.load()) {
                leaveQueue();
                poolCv.notify_all();
                return AcquireStatus::Stopping;
            }
            if (!waitQueue.empty() && waitQueue.front() == ticket) {
                if (WorkerSlot* s = findFreeSlotLocked()) {
                    try {
                        out = makeLeaseLocked(s);
                    } catch (...) {
                        leaveQueue();
                        poolCv.notify_all();
                        throw;
                    }
                    leaveQueue();
                    poolCv.notify_all();
                    return AcquireStatus::Acquired;
                }
            }
            poolCv.wait_for(lk, std::chrono::milliseconds(50));
            // Check disconnect outside poolMu so a slow poll/MSG_PEEK cannot stall other workers.
            lk.unlock();
            const bool closed = req.is_connection_closed();
            lk.lock();
            if (closed) {
                leaveQueue();
                poolCv.notify_all();
                return AcquireStatus::Disconnected;
            }
        }
    }

    std::string modelName() const {
        return opts.modelName.empty() ? primaryAgent().config().modelId : opts.modelName;
    }

    bool originAllowed(const std::string& origin) const {
        return std::find(opts.allowedOrigins.begin(), opts.allowedOrigins.end(), origin) !=
               opts.allowedOrigins.end();
    }

    void addCors(const std::string& origin, httplib::Response& res) const {
        res.set_header("Access-Control-Allow-Origin", origin);
        res.set_header("Vary", "Origin");
        res.set_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
        res.set_header("Access-Control-Allow-Headers", "Content-Type, Authorization");
    }

    // ---- Gatekeeping (runs before every route) ----

    httplib::Server::HandlerResponse gate(const httplib::Request& req, httplib::Response& res) {
        using HR = httplib::Server::HandlerResponse;

        // DNS-rebinding guard: a loopback server only answers to loopback names.
        if (isLoopbackHost(opts.host)) {
            std::string name = detail::lowerAscii(hostHeaderName(req.get_header_value("Host")));
            if (!isLoopbackHost(name)) {
                sendError(res, 403, "Host '" + req.get_header_value("Host") +
                                        "' is not allowed; this server only answers "
                                        "loopback requests",
                          "permission_error", "host_not_allowed");
                return HR::Handled;
            }
        }

        // Browsers always send Origin cross-site; only listed origins get in.
        if (req.has_header("Origin")) {
            std::string origin = req.get_header_value("Origin");
            if (!originAllowed(origin)) {
                sendError(res, 403, "Origin '" + origin + "' is not allowed. To permit browser access, start "
                                    "gaiacpp serve with --allow-origin " + origin + " (in your own program, add it to "
                                    "ServerOptions::allowedOrigins).",
                          "permission_error", "origin_not_allowed");
                return HR::Handled;
            }
            addCors(origin, res);
            if (req.method == "OPTIONS") {
                res.status = 204;
                return HR::Handled;
            }
        }

        if (req.method == "GET" && req.path == "/health") return HR::Unhandled;

        if (!opts.apiKey.empty()) {
            const std::string auth = req.get_header_value("Authorization");
            const std::string prefix = "Bearer ";
            const bool ok = auth.size() > prefix.size() &&
                            detail::lowerAscii(auth.substr(0, prefix.size())) == "bearer " &&
                            constantTimeEquals(auth.substr(prefix.size()), opts.apiKey);
            if (!ok) {
                res.set_header("WWW-Authenticate", "Bearer");
                sendError(res, 401, "Missing or invalid API key. Send 'Authorization: "
                                    "Bearer <key>'.",
                          "authentication_error", "invalid_api_key");
                return HR::Handled;
            }
        }

        // JSON-only POSTs force a CORS preflight on any cross-site attempt.
        if (req.method == "POST") {
            std::string ct = detail::lowerAscii(req.get_header_value("Content-Type"));
            if (ct.rfind("application/json", 0) != 0) {
                sendError(res, 415, "Content-Type must be application/json",
                          "invalid_request_error", "unsupported_media_type");
                return HR::Handled;
            }
        }
        return HR::Unhandled;
    }

    // ---- Routes ----

    void setupRoutes() {
        auto addSat = [](size_t a, size_t b) {
            return a > (std::numeric_limits<size_t>::max)() - b ? (std::numeric_limits<size_t>::max)() : a + b;
        };
        const size_t clampedQueue = std::min(opts.maxQueuedRequests, kMaxQueuedRequests);
        const size_t minThreads = std::max(kWorkers, std::min(kMaxWorkers, addSat(workers.size(), kWorkers)));
        const size_t maxThreads = std::max(kMaxWorkers, addSat(addSat(workers.size(), clampedQueue), kWorkers));
        server.new_task_queue = [minThreads, maxThreads] { return new httplib::ThreadPool(minThreads, maxThreads); };
        server.set_read_timeout(kReadTimeout);
        server.set_keep_alive_timeout(kReadTimeout);
        server.set_payload_max_length(opts.maxRequestBytes);
        // httplib refuses an oversized body itself, with an empty reply; say why.
        server.set_error_handler([this](const httplib::Request&, httplib::Response& res) {
            if (res.status != 413 || !res.body.empty()) return;
            sendError(res, 413,
                      "The request body is larger than this server accepts (" +
                          std::to_string(opts.maxRequestBytes) + " bytes). Send a shorter conversation or smaller images.",
                      "invalid_request_error", "request_too_large");
        });
        // A POST or DELETE with a body is gated by its route, which also takes
        // the body off the socket: closing a socket with a body unread resets
        // the connection, and the client loses the status it was just sent.
        server.set_pre_routing_handler([this](const httplib::Request& req, httplib::Response& res) {
            return gatedByRoute(req) ? httplib::Server::HandlerResponse::Unhandled : gate(req, res);
        });

        server.Post("/v1/chat/completions",
                    gatedBody([this](const httplib::Request& req, const std::string& body, httplib::Response& res) {
                        handleChatCompletions(req, body, res);
                    }));
        server.Get("/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            json data = {{"object", "list"},
                         {"data", json::array({{{"id", modelName()},
                                                {"object", "model"},
                                                {"created", startedAt},
                                                {"owned_by", "gaia"}}})}};
            res.set_content(data.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
        });
        server.Get("/v1/tools", [this](const httplib::Request&, httplib::Response& res) {
            handleListTools(res);
        });
        if (opts.exposeToolRoutes) {
            server.Post(R"(/v1/tools/([^/]+))",
                        gatedBody([this](const httplib::Request& req, const std::string& body, httplib::Response& res) {
                            handleExecuteTool(req, body, res);
                        }));
        }
        server.Get("/health", [this](const httplib::Request&, httplib::Response& res) {
            size_t busyWorkers = 0;
            size_t queued = 0;
            json workerStats = json::array();
            {
                std::lock_guard<std::mutex> lk(poolMu);
                busyWorkers = activeWorkers.load();
                queued = waitQueue.size();
                for (const auto& w : workers) {
                    workerStats.push_back({{"id", w->id},
                                           {"busy", w->inUse.load()},
                                           {"requests", w->requests.load()},
                                           {"errors", w->errors.load()},
                                           {"total_tokens", w->totalTokens.load()},
                                           {"last_duration_ms", w->lastDurationMs.load()}});
                }
            }
            const size_t workerCount = workers.size();
            json body = {{"status", "ok"},
                         {"version", GAIA_CORE_VERSION},
                         {"model", modelName()},
                         {"tools", static_cast<int>(primaryAgent().tools().allTools().size())},
                         {"busy", busyWorkers >= workerCount},
                         {"workers", workerCount},
                         {"busy_workers", busyWorkers},
                         {"queued", queued},
                         {"worker_stats", std::move(workerStats)}};
            if (!opts.agentVersion.empty()) body["agent_version"] = opts.agentVersion;
            res.set_content(body.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
        });
        server.Get("/sessions", [this](const httplib::Request&, httplib::Response& res) {
            handleListSessions(res);
        });
        server.Delete(R"(/sessions/([^/]+))",
                      gatedBody([this](const httplib::Request& req, const std::string&, httplib::Response& res) {
                          handleDeleteSession(req, res);
                      }));
    }

    static bool carriesBody(const httplib::Request& req) {
        if (req.has_header("Transfer-Encoding")) return true;
        const std::string length = req.get_header_value("Content-Length");
        return !length.empty() && length.find_first_not_of('0') != std::string::npos;
    }

    /// True for the requests the pre-routing gate leaves to gatedBody().
    static bool gatedByRoute(const httplib::Request& req) {
        return carriesBody(req) && (req.method == "POST" || req.method == "DELETE");
    }

    using BodyRoute = std::function<void(const httplib::Request&, const std::string&, httplib::Response&)>;

    /// Every POST and DELETE route goes through this: the gate runs on the
    /// headers, so only a request it lets in has its body kept.
    httplib::Server::HandlerWithContentReader gatedBody(BodyRoute route) {
        return [this, route = std::move(route)](const httplib::Request& req, httplib::Response& res,
                                                const httplib::ContentReader& read) {
            if (gatedByRoute(req) && gate(req, res) == httplib::Server::HandlerResponse::Handled) {
                dropBody(read, res);
                return;
            }
            std::string body;
            const bool whole = read([&body](const char* data, size_t n) {
                body.append(data, n);
                return true;
            });
            if (!whole) return;  // httplib set the status: 413 past the size limit, else 400
            route(req, body, res);
        };
    }

    /// Read a refused request's body without keeping it, so the refusal reaches
    /// the client; a body still arriving after kReadTimeout is left unread.
    static void dropBody(const httplib::ContentReader& read, httplib::Response& res) {
        const int refusal = res.status;
        const auto deadline = std::chrono::steady_clock::now() + kReadTimeout;
        read([deadline](const char*, size_t) { return std::chrono::steady_clock::now() < deadline; });
        // A read that stops early sets its own status; only "too large" replaces the refusal.
        if (res.status != 413) res.status = refusal;
    }

    // ---- POST /v1/chat/completions ----

    void handleChatCompletions(const httplib::Request& req, const std::string& text, httplib::Response& res) {
        json body;
        try {
            body = parseBoundedJson(text);
        } catch (const std::exception& e) {
            sendError(res, 400, "Invalid JSON: " + std::string(e.what()), "invalid_request_error");
            return;
        }
        if (!body.is_object()) {
            sendError(res, 400, "request body must be a JSON object", "invalid_request_error");
            return;
        }
        if (body.contains("tools") && !body["tools"].is_null() && !body["tools"].empty()) {
            sendError(res, 400, "client-side 'tools' are not supported; the agent runs its "
                                "own tools",
                      "invalid_request_error");
            return;
        }

        Conversation conv;
        bool stream = false;
        bool includeUsage = false;
        try {
            conv = parseConversation(body.contains("messages") ? body["messages"] : json(),
                                     opts.rejectSystemMessages, opts.imagesOffNotice);
            stream = body.value("stream", false);
            includeUsage = body.contains("stream_options") &&
                           body["stream_options"].is_object() &&
                           body["stream_options"].value("include_usage", false);
        } catch (const RequestError& e) {
            sendError(res, e.status, e.what(), "invalid_request_error");
            return;
        } catch (const json::exception& e) {
            sendError(res, 400,
                      std::string("A request field has the wrong JSON type: ") + e.what(),
                      "invalid_request_error");
            return;
        }

        if (stopping.load()) {
            sendError(res, 503, "Server is shutting down", "server_error", "shutting_down");
            return;
        }
        std::shared_ptr<SlotLease> lease;
        switch (acquireSlot(req, lease)) {
            case AcquireStatus::Acquired:
                break;
            case AcquireStatus::Busy:
                sendBusy(res);
                return;
            case AcquireStatus::QueueFull:
                sendQueueFull(res);
                return;
            case AcquireStatus::Stopping:
                sendError(res, 503, "Server is shutting down", "server_error", "shutting_down");
                return;
            case AcquireStatus::Disconnected:
                return;
        }

        if (stream) {
            startStream(res, std::move(conv), includeUsage, std::move(lease));
        } else {
            runNonStreaming(req, res, std::move(conv), *lease->slot);
        }
    }

    void sendBusy(httplib::Response& res) {
        const std::string msg =
            workers.size() == 1
                ? "Agent is busy with another request; this server runs one completion at a time. Retry when it finishes."
                : "All " + std::to_string(workers.size()) + " agent workers are busy. Retry when one finishes.";
        sendError(res, 409, msg, "conflict", "agent_busy");
    }

    void sendQueueFull(httplib::Response& res) {
        sendError(res, 429,
                  "All " + std::to_string(workers.size()) + " agent workers are busy and the queue (" +
                      std::to_string(opts.maxQueuedRequests) + ") is full. Retry later.",
                  "rate_limit_error", "server_busy");
    }

    static json runAgent(WorkerSlot& slot, Conversation& conv) {
        slot.agent->setHistory(std::move(conv.history));
        return slot.agent->processQuery(std::vector<Message>{std::move(conv.finalTurn)});
    }

    static json usageOf(const json& result) {
        if (result.contains("usage") && result["usage"].is_object()) return result["usage"];
        return UsageStats{}.toJson();
    }

    static int64_t durationMs(std::chrono::steady_clock::time_point started) {
        return std::chrono::duration_cast<std::chrono::milliseconds>(
                   std::chrono::steady_clock::now() - started)
            .count();
    }

    static void recordStats(WorkerSlot& slot, int64_t elapsedMs, bool isError, const json& usage) {
        slot.requests.fetch_add(1);
        if (isError) slot.errors.fetch_add(1);
        slot.lastDurationMs.store(elapsedMs);
        if (usage.is_object() && usage.contains("total_tokens") && usage["total_tokens"].is_number_integer()) {
            const int64_t tok = usage["total_tokens"].get<int64_t>();
            if (tok > 0) slot.totalTokens.fetch_add(static_cast<uint64_t>(tok));
        }
    }

    void runNonStreaming(const httplib::Request& req, httplib::Response& res, Conversation conv, WorkerSlot& slot) {
        if (stopping.load()) {
            sendError(res, 503, "Server is shutting down", "server_error", "shutting_down");
            return;
        }
        const auto started = std::chrono::steady_clock::now();
        json result;
        try {
            auto run = std::async(std::launch::async, [&slot, &conv] { return runAgent(slot, conv); });
            while (run.wait_for(std::chrono::milliseconds(100)) != std::future_status::ready) {
                // Re-assert every pass: processQuery clears the flag when it starts.
                if (stopping.load() || req.is_connection_closed()) slot.agent->requestCancel();
            }
            result = run.get();
        } catch (const std::invalid_argument& e) {
            recordStats(slot, durationMs(started), true, json::object());
            json err = errorJson(e.what(), "invalid_request_error");
            err["gaia"] = {{"status", "error"}, {"worker", slot.id}, {"duration_ms", durationMs(started)}};
            res.status = 400;
            res.set_content(err.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
            return;
        } catch (const std::runtime_error& e) {
            if (isAgentBusyError(e)) { sendBusy(res); return; }
            const int64_t elapsed = durationMs(started);
            recordStats(slot, elapsed, true, json::object());
            json err = errorJson(std::string("Agent error: ") + e.what(), "server_error");
            err["gaia"] = {{"status", "error"}, {"worker", slot.id}, {"duration_ms", elapsed}};
            res.status = 500;
            res.set_content(err.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
            return;
        } catch (const std::exception& e) {
            const int64_t elapsed = durationMs(started);
            recordStats(slot, elapsed, true, json::object());
            json err = errorJson(std::string("Internal error: ") + e.what(), "server_error");
            err["gaia"] = {{"status", "error"}, {"worker", slot.id}, {"duration_ms", elapsed}};
            res.status = 500;
            res.set_content(err.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
            return;
        }

        const int64_t elapsedMs = durationMs(started);
        const json usage = usageOf(result);

        // A run that failed, ran out of steps or was cancelled is not a completion.
        const std::string status = result.value("status", "success");
        if (status != "success") {
            recordStats(slot, elapsedMs, true, usage);
            json err = errorJson(result.value("result", ""), "agent_error", status);
            err["gaia"] = {{"status", status},
                           {"worker", slot.id},
                           {"duration_ms", elapsedMs},
                           {"steps_taken", result.value("steps_taken", 0)},
                           {"usage", usage}};
            res.status = 500;
            res.set_content(err.dump(-1, ' ', false, json::error_handler_t::replace),
                            "application/json");
            return;
        }

        recordStats(slot, elapsedMs, false, usage);
        json response = {
            {"id", generateCompletionId()},
            {"object", "chat.completion"},
            {"created", unixTimestamp()},
            {"model", modelName()},
            {"choices", json::array({{{"index", 0},
                                      {"message", {{"role", "assistant"},
                                                   {"content", result.value("result", "")}}},
                                      {"finish_reason", "stop"}}})},
            {"usage", usage},
            {"gaia", {{"status", "success"},
                      {"worker", slot.id},
                      {"duration_ms", elapsedMs},
                      {"steps_taken", result.value("steps_taken", 0)},
                      {"steps_limit", result.value("steps_limit", 0)}}}};
        res.set_content(response.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
    }

    void startStream(httplib::Response& res, Conversation conv, bool includeUsage,
                     std::shared_ptr<SlotLease> lease) {
        auto session = std::make_shared<StreamSession>(generateCompletionId(), unixTimestamp(),
                                                       modelName(), lease->slot->agent->reviewsAnswers());
        auto convPtr = std::make_shared<Conversation>(std::move(conv));
        res.set_header("Cache-Control", "no-cache");
        res.set_header("X-Accel-Buffering", "no");
        res.set_chunked_content_provider(
            "text/event-stream",
            [this, session, convPtr, includeUsage, lease](size_t, httplib::DataSink& sink) {
                return streamCompletion(sink, *session, *convPtr, includeUsage, session, *lease->slot);
            });
    }

    bool streamCompletion(httplib::DataSink& sink, StreamSession& s, Conversation& conv,
                          bool includeUsage, const std::shared_ptr<StreamSession>& sp, WorkerSlot& slot) {
        auto write = [&sink](const std::string& frame) {
            return sink.is_writable() && sink.write(frame.data(), frame.size());
        };
        bool connected = write(sseFrame(chunkJson(s.id(), s.created(), s.model(),
                                                  {{"role", "assistant"}, {"content", ""}},
                                                  nullptr)));
        if (!connected) return false;

        if (stopping.load()) {
            json err = errorJson("Server is shutting down", "server_error", "shutting_down");
            err["gaia"] = {{"status", "shutting_down"}, {"worker", slot.id}, {"duration_ms", 0}};
            write(sseFrame(err));
            sink.done();
            return true;
        }

        const auto started = std::chrono::steady_clock::now();
        slot.handler->attach(sp);
        json result;
        std::string error;
        std::string errorCode;
        std::thread worker;
        try {
            worker = std::thread([&] {
                try {
                    result = runAgent(slot, conv);
                } catch (const std::runtime_error& e) {
                    error = e.what();
                    if (isAgentBusyError(e)) errorCode = "agent_busy";
                } catch (const std::exception& e) {
                    error = e.what();
                }
                s.finish();
            });
        } catch (const std::exception& e) {
            slot.handler->detach();
            const int64_t elapsedMs = durationMs(started);
            recordStats(slot, elapsedMs, true, json::object());
            json err = errorJson(std::string("Failed to start worker thread: ") + e.what(), "server_error");
            err["gaia"] = {{"status", "error"}, {"worker", slot.id}, {"duration_ms", elapsedMs}};
            write(sseFrame(err));
            sink.done();
            return true;
        }

        for (;;) {
            bool finished = false;
            auto frames = s.take(std::chrono::milliseconds(100), finished);
            for (const auto& f : frames) {
                if (connected && !write(f)) connected = false;
            }
            if (connected && !sink.is_writable()) connected = false;
            // Re-assert every pass: processQuery clears the flag when it starts.
            if (!connected || stopping.load()) slot.agent->requestCancel();
            if (finished) break;
        }
        worker.join();
        slot.handler->detach();

        const int64_t elapsedMs = durationMs(started);
        if (!connected) {
            recordStats(slot, elapsedMs, true, usageOf(result));
            return false;
        }

        if (!error.empty()) {
            recordStats(slot, elapsedMs, true, json::object());
            json err = errorJson("Agent error: " + error, "server_error", errorCode);
            err["gaia"] = {{"status", errorCode.empty() ? "error" : errorCode},
                           {"worker", slot.id},
                           {"duration_ms", elapsedMs}};
            write(sseFrame(err));
            sink.done();
            return true;
        }

        const json usage = usageOf(result);
        const std::string status = result.value("status", "success");
        if (status != "success") {
            recordStats(slot, elapsedMs, true, usage);
            json err = errorJson(result.value("result", ""), "agent_error", status);
            err["gaia"] = {{"status", status},
                           {"worker", slot.id},
                           {"duration_ms", elapsedMs},
                           {"steps_taken", result.value("steps_taken", 0)},
                           {"usage", usage}};
            write(sseFrame(err));
            sink.done();
            return true;
        }

        recordStats(slot, elapsedMs, false, usage);
        const std::string rest = s.reconcile(result.value("result", ""));
        if (!rest.empty()) {
            write(sseFrame(chunkJson(s.id(), s.created(), s.model(), {{"content", rest}}, nullptr)));
        }
        json stopChunk = chunkJson(s.id(), s.created(), s.model(), json::object(), "stop");
        stopChunk["gaia"] = {{"status", "success"},
                             {"worker", slot.id},
                             {"duration_ms", elapsedMs},
                             {"steps_taken", result.value("steps_taken", 0)},
                             {"steps_limit", result.value("steps_limit", 0)}};
        write(sseFrame(stopChunk));
        if (includeUsage) {
            json u = {{"id", s.id()},
                      {"object", "chat.completion.chunk"},
                      {"created", s.created()},
                      {"model", s.model()},
                      {"choices", json::array()},
                      {"usage", usage}};
            write(sseFrame(u));
        }
        write("data: [DONE]\n\n");
        sink.done();
        return true;
    }

    // ---- GET /v1/tools ----

    void handleListTools(httplib::Response& res) {
        json tools = json::array();
        for (const auto& [name, info] : primaryAgent().tools().allTools()) {
            if (!info.enabled) continue;
            json params = json::array();
            for (const auto& p : info.parameters) {
                params.push_back({{"name", p.name},
                                  {"type", paramTypeToString(p.type)},
                                  {"required", p.required},
                                  {"description", p.description}});
            }
            tools.push_back({{"name", info.name},
                             {"description", info.description},
                             {"parameters", params}});
        }
        res.set_content(json({{"tools", tools}}).dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
    }

    // ---- POST /v1/tools/:name (opt-in) ----

    void handleExecuteTool(const httplib::Request& req, const std::string& body, httplib::Response& res) {
        std::string toolName = req.matches[1].str();
        json args = json::object();
        if (!body.empty()) {
            try {
                args = parseBoundedJson(body);
            } catch (const std::exception& e) {
                sendError(res, 400, "Invalid JSON body: " + std::string(e.what()),
                          "invalid_request_error");
                return;
            }
        }
        if (stopping.load()) {
            sendError(res, 503, "Server is shutting down", "server_error", "shutting_down");
            return;
        }
        // Each worker's tools and shell are one set: check out an idle worker and
        // resolve/run against that same worker rather than racing another one.
        auto lease = tryAcquireSlot();
        if (!lease) {
            if (stopping.load()) {
                sendError(res, 503, "Server is shutting down", "server_error", "shutting_down");
            } else {
                sendBusy(res);
            }
            return;
        }
        Agent& target = *lease->slot->agent;
        if (const std::string off = target.tools().offNotice(toolName); !off.empty()) {
            sendError(res, 403, off, "tool_off");
            return;
        }
        if (!target.tools().hasTool(toolName)) {
            std::string resolved = target.tools().resolveName(toolName);
            if (resolved.empty()) {
                sendError(res, 404, "Tool not found: " + toolName, "not_found");
                return;
            }
            toolName = resolved;
        }
        json result;
        try {
            result = target.toolRegistry().executeTool(toolName, args);
        } catch (const std::exception& e) {
            const auto why = detail::maskedToolError(e.what());
            sendError(res, 500, why ? "Tool execution error: " + *why : std::string(detail::kToolErrorWithheld),
                      "server_error");
            return;
        }
        const auto masked = detail::maskedToolResult(toolName, std::move(result));
        if (!masked) {
            sendError(res, 500, detail::kToolOutputWithheld, "server_error");
            return;
        }
        res.set_content(json({{"tool", toolName}, {"result", *masked}}).dump(-1, ' ', false, json::error_handler_t::replace),
                        "application/json");
    }

    // ---- Sessions ----

    void handleListSessions(httplib::Response& res) {
        json arr = json::array();
        if (sessionStore) {
            for (const auto& s : sessionStore->list()) {
                json item = {{"id", s.id},
                             {"timestamp", s.timestamp},
                             {"preview", s.preview},
                             {"message_count", s.messageCount}};
                if (!s.problem.empty()) item["problem"] = s.problem;
                arr.push_back(std::move(item));
            }
        }
        res.set_content(arr.dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
    }

    void handleDeleteSession(const httplib::Request& req, httplib::Response& res) {
        std::string sessionId = req.matches[1].str();
        if (!sessionStore) {
            sendError(res, 404, "Session store not configured", "not_found");
            return;
        }
        bool removed = false;
        try {
            removed = sessionStore->remove(sessionId);
        } catch (const std::invalid_argument& e) {
            sendError(res, 400, e.what(), "invalid_request_error");
            return;
        }
        if (!removed) {
            sendError(res, 404, "Session not found: " + sessionId, "not_found");
            return;
        }
        res.set_content(json({{"deleted", true}, {"id", sessionId}}).dump(-1, ' ', false, json::error_handler_t::replace), "application/json");
    }
};

// ---------------------------------------------------------------------------
// Public interface
// ---------------------------------------------------------------------------

ApiServer::ApiServer(Agent& agent, ServerOptions options)
    : ApiServer(std::vector<Agent*>{&agent}, std::move(options)) {}

ApiServer::ApiServer(std::vector<Agent*> workers, ServerOptions options)
    : impl_(std::make_unique<Impl>(std::move(workers), std::move(options))) {
    impl_->setupRoutes();
}

ApiServer::ApiServer(Agent& agent, int port)
    : ApiServer(agent, [port] {
          ServerOptions o;
          o.port = port;
          return o;
      }()) {}

ApiServer::~ApiServer() {
    stop();
}

void ApiServer::setSessionStore(std::shared_ptr<SessionStore> store) {
    impl_->sessionStore = std::move(store);
}

void ApiServer::run() {
    const auto& o = impl_->opts;
    if (!isLoopbackHost(o.host) && o.apiKey.empty()) {
        throw std::runtime_error(
            "ApiServer refuses to bind non-loopback host '" + o.host +
            "' without an API key: anyone on the network could run the agent's tools. "
            "Set ServerOptions::apiKey or bind 127.0.0.1.");
    }
    if (o.maxRequestBytes == 0) {
        throw std::runtime_error(
            "ApiServer needs a request size limit: ServerOptions::maxRequestBytes is 0. "
            "Set it to the largest request body to accept, in bytes (the default is 32 MB).");
    }
    if (o.maxQueuedRequests > kMaxQueuedRequests) {
        throw std::runtime_error(
            "ApiServer ServerOptions::maxQueuedRequests (" + std::to_string(o.maxQueuedRequests) +
            ") exceeds the limit (" + std::to_string(kMaxQueuedRequests) + ").");
    }

    int port = o.port;
    if (port == 0) {
        port = impl_->server.bind_to_any_port(o.host);
        if (port <= 0) {
            throw std::runtime_error("ApiServer failed to bind any port on " + o.host);
        }
    } else if (!impl_->server.bind_to_port(o.host, port)) {
        throw std::runtime_error("ApiServer failed to bind " + o.host + ":" +
                                 std::to_string(port) +
                                 ". Check that the port is free or pick another with --port.");
    }
    impl_->boundPort = port;
    if (impl_->stopping.load()) return;

    std::cerr << "[ApiServer] Listening on http://" << o.host << ":" << port
              << (o.apiKey.empty() ? " (no API key)" : " (API key required)")
              << ", workers=" << impl_->workers.size()
              << (o.maxQueuedRequests > 0 ? ", max_queue=" + std::to_string(o.maxQueuedRequests) : "")
              << (o.exposeToolRoutes ? ", direct tool routes ON" : "") << std::endl;

    if (!impl_->server.listen_after_bind()) {
        if (impl_->stopping.load()) return;
        throw std::runtime_error("ApiServer stopped unexpectedly on " + o.host + ":" +
                                 std::to_string(port));
    }
}

void ApiServer::stop() {
    // Only set an atomic and close the listening socket so stop() stays safe
    // from a signal handler; running workers notice stopping and cancel.
    impl_->stopping.store(true);
    impl_->server.stop();
}

bool ApiServer::isRunning() const {
    return impl_->server.is_running();
}

int ApiServer::port() const {
    return impl_->boundPort.load();
}

const char* ApiServer::version() {
    return GAIA_CORE_VERSION;
}

} // namespace gaia
