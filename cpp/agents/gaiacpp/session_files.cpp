// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "session_files.h"

#include <cctype>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <random>
#include <thread>

#ifdef _WIN32
#include <process.h>
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace gaia {

namespace {

constexpr int kIndexVersion = 1;
constexpr std::size_t kTitleMax = 80;
// A host reading the listing, or probing the lock, holds it for an instant.
constexpr int kAttempts = 10;
constexpr auto kPause = std::chrono::milliseconds(20);

double now() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

long processId() {
#ifdef _WIN32
    return static_cast<long>(_getpid());
#else
    return static_cast<long>(getpid());
#endif
}

// Written beside, then renamed: a reader never sees half a file.
void writePrivate(const std::string& path, const std::string& data) {
    const fs::path target = fs::u8path(path);
    std::error_code ec;
    fs::create_directories(target.parent_path(), ec);
    static thread_local std::mt19937_64 rng(std::random_device{}());
    const fs::path tmp = target.parent_path() / ("." + target.filename().u8string() + "." + std::to_string(rng()) + ".tmp");
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << data;
        out.close();
        if (!out) {
            fs::remove(tmp, ec);
            throw std::runtime_error("can't write " + tmp.u8string());
        }
    }
    fs::permissions(tmp, fs::perms::owner_read | fs::perms::owner_write, fs::perm_options::replace, ec);
    for (int attempt = 0; attempt < kAttempts; ++attempt) {
        fs::rename(tmp, target, ec);
        if (!ec) return;
        std::this_thread::sleep_for(kPause);
    }
    const std::string why = ec.message();
    fs::remove(tmp, ec);
    throw std::runtime_error("can't replace " + path + ": " + why);
}

bool isSessionId(const std::string& id) {
    if (id.size() < 8 || id.size() > 64) return false;
    for (const char c : id) {
        if (!(std::isdigit(static_cast<unsigned char>(c)) || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

bool isKind(const std::string& kind) {
    if (kind.empty() || kind.size() > 32 || !(kind[0] >= 'a' && kind[0] <= 'z')) return false;
    for (const char c : kind) {
        if (!((c >= 'a' && c <= 'z') || std::isdigit(static_cast<unsigned char>(c)) || c == '_' || c == '-')) return false;
    }
    return true;
}

MessageRole roleOf(const std::string& role) {
    if (role == "system") return MessageRole::SYSTEM;
    if (role == "assistant") return MessageRole::ASSISTANT;
    if (role == "tool") return MessageRole::TOOL;
    return MessageRole::USER;
}

}  // namespace

std::string sessionTitle(const std::string& query) {
    std::size_t at = 0;
    while (at <= query.size()) {
        const std::size_t end = query.find('\n', at);
        const std::string raw = query.substr(at, end == std::string::npos ? std::string::npos : end - at);
        std::string line;
        bool gap = false;
        for (const unsigned char c : raw) {
            if (std::isspace(c)) {
                gap = !line.empty();
                continue;
            }
            if (gap) line += ' ';
            gap = false;
            line += static_cast<char>(c);
        }
        if (!line.empty()) {
            // Characters, not bytes.
            std::size_t chars = 0, cut = 0, lastFit = 0;
            while (cut < line.size()) {
                if (chars == kTitleMax - 1) lastFit = cut;
                ++cut;
                while (cut < line.size() && (static_cast<unsigned char>(line[cut]) & 0xC0) == 0x80) ++cut;
                ++chars;
            }
            return chars <= kTitleMax ? line : line.substr(0, lastFit) + "\xE2\x80\xA6";
        }
        if (end == std::string::npos) break;
        at = end + 1;
    }
    return "";
}

Message messageFromJson(const json& j) {
    Message m;
    m.role = roleOf(j.value("role", "user"));
    if (j.contains("content") && j["content"].is_string()) {
        m.content = j["content"].get<std::string>();
    } else if (j.contains("content") && j["content"].is_array()) {
        // Text parts only: an image sent in an earlier turn is not sent again.
        for (const auto& part : j["content"]) {
            if (part.is_object() && part.value("type", "") == "text") m.content += part.value("text", "");
        }
    }
    if (j.contains("name") && j["name"].is_string()) m.name = j["name"].get<std::string>();
    if (j.contains("tool_call_id") && j["tool_call_id"].is_string()) m.toolCallId = j["tool_call_id"].get<std::string>();
    if (m.role == MessageRole::ASSISTANT && j.contains("tool_calls") && j["tool_calls"].is_array()) {
        for (const auto& call : j["tool_calls"]) m.toolCalls.push_back(ToolCall::fromJson(call));
    }
    return m;
}

std::size_t dropOldestTurnsToFit(std::vector<Message>& messages, std::size_t maxTokens) {
    const auto bytesOf = [](const Message& m) {
        std::size_t n = m.content.size() + 16;
        for (const auto& call : m.toolCalls) n += call.name.size() + call.arguments.size();
        return n;
    };
    // A turn starts at a message the user typed.
    std::vector<std::size_t> starts;
    std::size_t total = 0;
    for (std::size_t i = 0; i < messages.size(); ++i) {
        total += bytesOf(messages[i]);
        if (messages[i].role == MessageRole::USER && messages[i].content.rfind("[Result from ", 0) != 0) starts.push_back(i);
    }
    std::size_t cut = 0, dropped = 0;
    for (std::size_t t = 1; t < starts.size() && total / 3 > maxTokens; ++t) {
        for (std::size_t i = cut; i < starts[t]; ++i) total -= bytesOf(messages[i]);
        cut = starts[t];
        ++dropped;
    }
    messages.erase(messages.begin(), messages.begin() + static_cast<std::ptrdiff_t>(cut));
    return dropped;
}

// ---- SessionHistoryFile ----

SessionHistoryFile::SessionHistoryFile(const std::string& path) {
    std::error_code ec;
    fs::create_directories(fs::u8path(path).parent_path(), ec);
    if (!fs::exists(fs::u8path(path), ec)) {
        // What was said is the user's alone.
        std::ofstream(fs::u8path(path), std::ios::binary | std::ios::app).close();
        fs::permissions(fs::u8path(path), fs::perms::owner_read | fs::perms::owner_write, fs::perm_options::replace, ec);
    }
    db_ = std::make_unique<Database>(path);
    // The Python agent's table, so either program reopens a session the other saved.
    db_->execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, messages TEXT NOT NULL, owner TEXT)");
}

std::vector<Message> SessionHistoryFile::load() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<Message> out;
    // A row with an owner is a turn another process is still running.
    auto rows = db_->prepare("SELECT messages FROM turns WHERE owner IS NULL ORDER BY id");
    while (rows.step()) {
        const json turn = json::parse(rows.columnText(0), nullptr, false);
        if (!turn.is_array()) throw std::runtime_error("a saved turn is not a list of messages");
        for (const auto& message : turn) {
            if (!message.is_object()) continue;
            if (message.value("role", "") == "system") continue;  // the prompt is rebuilt, never replayed
            out.push_back(messageFromJson(message));
        }
    }
    return out;
}

void SessionHistoryFile::record(const std::vector<Message>& turn) {
    if (turn.empty()) return;
    json messages = json::array();
    for (const Message& m : turn) {
        json j = m.toJson();
        j.erase("reasoning_content");  // a turn's working memory, not part of the conversation
        messages.push_back(std::move(j));
    }
    std::lock_guard<std::mutex> lock(mutex_);
    db_->prepare("INSERT INTO turns(messages) VALUES (?)")
        .bindAll(messages.dump(-1, ' ', false, json::error_handler_t::replace))
        .execute();
}

void SessionHistoryFile::clear() {
    std::lock_guard<std::mutex> lock(mutex_);
    db_->prepare("PRAGMA secure_delete=ON").step();
    db_->execute("DELETE FROM turns");
}

// ---- SessionIndex ----

SessionIndex::SessionIndex(const std::string& historyPath, const std::string& kind) {
    const fs::path history = fs::u8path(historyPath);
    id_ = history.stem().u8string();
    if (!isSessionId(id_)) {
        throw std::invalid_argument("--session-kind needs a --history-file named <id>.sqlite3 with a hex id, so a host "
                                    "can list and reopen it; got '" + history.filename().u8string() + "'");
    }
    if (!isKind(kind)) {
        throw std::invalid_argument("invalid --session-kind '" + kind +
                                    "': use a short lowercase word such as 'chat', 'eval' or 'scheduled'");
    }
    fs::path base = history;
    metaPath_ = base.replace_extension(".json").u8string();
    transcriptPath_ = base.replace_extension(".jsonl").u8string();
    const std::string lockPath = base.replace_extension(".lock").u8string();
    std::error_code ec;
    fs::create_directories(history.parent_path(), ec);
    bool held = false;
#ifdef _WIN32
    HANDLE h = CreateFileW(fs::u8path(lockPath).wstring().c_str(), GENERIC_READ | GENERIC_WRITE,
                           FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE) {
        for (int attempt = 0; attempt < kAttempts && !held; ++attempt) {
            OVERLAPPED at{};
            held = LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &at) != 0;
            if (!held) std::this_thread::sleep_for(kPause);
        }
        if (held) lock_ = h;
        else CloseHandle(h);
    }
#else
    // Not inherited: a command left running in the background must not keep the session locked.
    const int fd = ::open(lockPath.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    if (fd >= 0) {
        for (int attempt = 0; attempt < kAttempts && !held; ++attempt) {
            held = ::flock(fd, LOCK_EX | LOCK_NB) == 0;
            if (!held) std::this_thread::sleep_for(kPause);
        }
        if (held) lock_ = fd;
        else ::close(fd);
    }
#endif
    if (!held) {
        throw SessionOpenElsewhere("session " + id_ + " is open in another GAIA window. Close it there first, then "
                                   "reopen it here.");
    }
    const double t = now();
    meta_ = {{"version", kIndexVersion}, {"id", id_},        {"title", ""},     {"kind", kind}, {"status", "done"},
             {"created_at", t},          {"updated_at", t},  {"pid", processId()}, {"turns", 0}};
    if (fs::exists(fs::u8path(metaPath_), ec)) {
        json saved;
        {
            // Closed before save(): Windows won't replace a file that is still open.
            std::ifstream in(fs::u8path(metaPath_), std::ios::binary);
            saved = json::parse(in, nullptr, false);
        }
        if (!saved.is_object()) {
            closed();
            throw std::runtime_error("cannot reopen session " + id_ + ": its index " + metaPath_ +
                                     " is unreadable. Delete it to start the session's listing over; the "
                                     "transcript itself is untouched.");
        }
        for (const char* key : {"title", "kind", "created_at", "turns"}) {
            if (saved.contains(key)) meta_[key] = saved[key];
        }
        // A session that was mid-turn when its process ended did not finish that turn.
        meta_["status"] = saved.value("status", "") == "done" ? "done" : "failed";
        save();
    }
}

SessionIndex::~SessionIndex() {
    try {
        closed();
    } catch (const std::exception&) {
        // Exiting: the lock is released either way, and that is what marks the session closed.
    }
}

json SessionIndex::meta() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return meta_;
}

void SessionIndex::save() {
    meta_["updated_at"] = now();
    writePrivate(metaPath_, meta_.dump(-1, ' ', false, json::error_handler_t::replace));
}

void SessionIndex::turnStarted(const std::string& query) {
    std::lock_guard<std::mutex> lock(mutex_);
    query_ = query;
    inTurn_ = true;
    meta_["status"] = "running";
    meta_["pid"] = processId();
    if (meta_.value("title", "").empty()) meta_["title"] = sessionTitle(query);
    save();
}

void SessionIndex::finish(const std::string& status, const json& outcome) {
    inTurn_ = false;
    json line = {{"user", query_}};
    line.update(outcome);
    std::error_code ec;
    const bool fresh = !fs::exists(fs::u8path(transcriptPath_), ec);
    {
        std::ofstream out(fs::u8path(transcriptPath_), std::ios::binary | std::ios::app);
        out << line.dump(-1, ' ', false, json::error_handler_t::replace) << "\n";
        out.close();
        if (!out) throw std::runtime_error("can't append to " + transcriptPath_);
    }
    if (fresh) {
        fs::permissions(fs::u8path(transcriptPath_), fs::perms::owner_read | fs::perms::owner_write,
                        fs::perm_options::replace, ec);
    }
    meta_["status"] = status;
    meta_["turns"] = meta_.value("turns", 0) + 1;
    save();
}

void SessionIndex::observe(const json& event) {
    const std::string type = event.value("type", "");
    std::lock_guard<std::mutex> lock(mutex_);
    if (!inTurn_) return;
    if (type == "needs_confirmation") {
        meta_["status"] = "waiting";
        save();
    } else if (type == "final") {
        finish("done", {{"answer", event.value("answer", "")}});
    } else if (type == "error") {
        finish("failed", {{"error", event.value("detail", "")}});
    } else if (meta_.value("status", "") == "waiting") {
        meta_["status"] = "running";
        save();
    }
}

void SessionIndex::cleared() {
    std::lock_guard<std::mutex> lock(mutex_);
    inTurn_ = false;
    writePrivate(transcriptPath_, "");
    meta_["title"] = "";
    meta_["turns"] = 0;
    meta_["status"] = "done";
    save();
}

void SessionIndex::closed() {
    std::lock_guard<std::mutex> lock(mutex_);
#ifdef _WIN32
    if (!lock_) return;
#else
    if (lock_ < 0) return;
#endif
    std::error_code ec;
    try {
        // Nothing is written for a session with no turns.
        if (fs::exists(fs::u8path(metaPath_), ec)) {
            meta_["pid"] = 0;
            save();
        }
    } catch (...) {
#ifdef _WIN32
        CloseHandle(static_cast<HANDLE>(lock_));
        lock_ = nullptr;
#else
        ::close(lock_);
        lock_ = -1;
#endif
        throw;
    }
#ifdef _WIN32
    CloseHandle(static_cast<HANDLE>(lock_));
    lock_ = nullptr;
#else
    ::close(lock_);
    lock_ = -1;
#endif
}

} // namespace gaia
