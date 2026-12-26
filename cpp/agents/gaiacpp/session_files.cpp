// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "session_files.h"

#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <regex>
#include <thread>

#include <gaia/history_summary.h>
#include <gaia/secure_random.h>
#include <gaia/security.h>

#include "wire_util.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace gaia {

namespace fs = std::filesystem;

namespace {

// A host reading <id>.json, or probing <id>.lock, holds it for an instant: wait that out.
constexpr int kAttempts = 10;
constexpr std::chrono::milliseconds kPause{20};
constexpr int kIndexVersion = 1;
constexpr size_t kTitleMax = 80;

long long processId() {
#ifdef _WIN32
    return static_cast<long long>(GetCurrentProcessId());
#else
    return static_cast<long long>(getpid());
#endif
}

// A process that exists but cannot be looked at counts as alive: leaving a row for
// later is harmless, replaying a turn that is still running is not.
bool processAlive(long long pid) {
    if (pid <= 0) return false;
#ifdef _WIN32
    HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!h) return GetLastError() == ERROR_ACCESS_DENIED;
    DWORD code = 0;
    const bool alive = !GetExitCodeProcess(h, &code) || code == STILL_ACTIVE;
    CloseHandle(h);
    return alive;
#else
    return kill(static_cast<pid_t>(pid), 0) == 0 || errno == EPERM;
#endif
}

double nowSeconds() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

fs::path withSuffix(const std::string& historyPath, const char* suffix) {
    fs::path p = fs::u8path(historyPath);
    p.replace_extension(suffix);
    return p;
}

// Replaces `path` with `data` in one step; the file is readable by its owner only.
void writePrivate(const fs::path& path, const std::string& data) {
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    const fs::path tmp = path.parent_path() / fs::u8path("." + path.filename().u8string() + "." + secureRandomHex(8) + ".tmp");
    makePrivateFile(tmp.u8string());
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        out << data;
        out.flush();
        if (!out) {
            fs::remove(tmp, ec);
            throw std::runtime_error("could not write " + tmp.u8string());
        }
    }
    for (int attempt = 0;; ++attempt) {
        fs::rename(tmp, path, ec);
        if (!ec) return;
        if (attempt + 1 == kAttempts) {
            const std::string why = ec.message();
            fs::remove(tmp, ec);
            throw std::runtime_error("could not replace " + path.u8string() + ": " + why);
        }
        std::this_thread::sleep_for(kPause);
    }
}

std::string collapseSpaces(const std::string& line) {
    std::string out;
    bool gap = false;
    for (const char c : line) {
        if (c == ' ' || (c >= '\t' && c <= '\r')) {
            gap = !out.empty();
            continue;
        }
        if (gap) out += ' ';
        gap = false;
        out += c;
    }
    return out;
}

// `text` cut to `limit` characters, the last of them a mark that more followed.
std::string cutTo(const std::string& text, size_t limit) {
    size_t characters = 0;
    size_t cut = std::string::npos;
    for (size_t at = 0; at < text.size(); ++at) {
        if ((static_cast<unsigned char>(text[at]) & 0xC0) == 0x80) continue;
        if (characters == limit - 1) cut = at;
        if (++characters > limit) return text.substr(0, cut) + "\xE2\x80\xA6";
    }
    return text;
}

}  // namespace

// Session replay can outlive the worker and the window. Keep labels and observations
// for comparisons, but don't present old control handles as actionable again.
static void expireDesktopHandles(std::string& payload) {
    if (payload.find(" [") == std::string::npos) return;
    auto data = json::parse(payload, nullptr, false);
    if (!data.is_object()) return;
    bool changed = false;
    auto expire = [&](json& item, const char* key) {
        if (!item.contains(key) || !item[key].is_string()) return;
        auto& label = item[key].get_ref<std::string&>();
        static const std::regex handle(R"( \[[0-9a-f]{12}\]$)");
        std::smatch suffix;
        if (std::regex_search(label, suffix, handle)) {
            label.resize(static_cast<size_t>(suffix.position()));
            changed = true;
        }
    };
    expire(data, "control");
    expire(data, "address");
    if (data.contains("results") && data["results"].is_array()) {
        for (auto& row : data["results"]) expire(row, "address");
    }
    if (changed) payload = data.dump();
}

Message messageFromJson(const json& m) {
    if (!m.is_object()) throw std::invalid_argument("a message must be an object");
    Message msg;
    const std::string role = m.value("role", "");
    if (role == "user") msg.role = MessageRole::USER;
    else if (role == "assistant") msg.role = MessageRole::ASSISTANT;
    else if (role == "tool") msg.role = MessageRole::TOOL;
    else if (role == "system") msg.role = MessageRole::SYSTEM;
    else throw std::invalid_argument("message role must be user, assistant, system or tool, got '" + role + "'");
    if (m.contains("content") && m["content"].is_string()) {
        msg.content = m["content"].get<std::string>();
    } else if (m.contains("content") && m["content"].is_array()) {
        for (const auto& part : m["content"]) {
            if (!part.is_object() || !part.contains("text") || !part["text"].is_string()) continue;
            // The resize summary is its own part. Its closing marker
            // already carries the blank line before the user's question.
            if (!msg.content.empty() && history_summary::blockOf(msg.content) != msg.content) msg.content += "\n";
            msg.content += part["text"].get<std::string>();
        }
    }
    if (m.contains("name") && m["name"].is_string()) msg.name = m["name"].get<std::string>();
    if (m.contains("tool_call_id") && m["tool_call_id"].is_string()) msg.toolCallId = m["tool_call_id"].get<std::string>();
    if (m.contains("tool_calls") && m["tool_calls"].is_array()) {
        for (const auto& tc : m["tool_calls"]) {
            auto call = ToolCall::fromJson(tc);
            if (call.name == "pc_app") expireDesktopHandles(call.arguments);
            msg.toolCalls.push_back(std::move(call));
        }
    }
    if (msg.role == MessageRole::TOOL && msg.name == "pc_app") expireDesktopHandles(msg.content);
    return msg;
}

// ---- the transcript ----

namespace {
Database openTranscript(const std::string& path) {
    const fs::path file = fs::u8path(path);
    std::error_code ec;
    if (!file.parent_path().empty()) fs::create_directories(file.parent_path(), ec);
    // Transcripts hold the contents of local files.
    makePrivateFile(path);
    Database::Options options;
    options.walMode = false;  // one file, as the Python agent leaves it
    options.foreignKeys = false;
    return Database(path, options);
}
}  // namespace

SessionTranscript::SessionTranscript(const std::string& path)
    : path_(path), db_(openTranscript(path)), owner_(std::to_string(processId()) + ":0:gaiacpp-" + secureRandomHex(16)) {
    db_.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, messages TEXT NOT NULL, owner TEXT)");
    bool hasOwner = false;
    auto columns = db_.prepare("PRAGMA table_info(turns)");
    while (columns.step()) hasOwner = hasOwner || columns.columnText(1) == "owner";
    if (!hasOwner) db_.execute("ALTER TABLE turns ADD COLUMN owner TEXT");
}

std::vector<std::vector<Message>> SessionTranscript::turns() {
    std::vector<std::vector<Message>> all;
    auto rows = db_.prepare("SELECT id, messages, owner FROM turns ORDER BY id");
    while (rows.step()) {
        const long long id = rows.columnInt64(0);
        if (id == pending_) continue;
        if (!rows.isNull(2)) {
            const std::string owner = rows.columnText(2);
            long long pid = 0;
            try {
                pid = std::stoll(owner.substr(0, owner.find(':')));
            } catch (const std::exception&) {
                pid = 0;  // not an owner anyone could be: the turn never finished
            }
            if (owner != owner_ && pid != processId() && processAlive(pid)) continue;
        }
        const std::string where = "turn " + std::to_string(id) + " of " + path_;
        json messages;
        try {
            messages = json::parse(rows.columnText(1));
        } catch (const json::exception& e) {
            throw std::runtime_error("cannot reopen this session: " + where + " is not readable (" + e.what() + ")");
        }
        if (!messages.is_array()) throw std::runtime_error("cannot reopen this session: " + where + " is not a list of messages");
        std::vector<Message> turn;
        for (const auto& m : messages) {
            try {
                turn.push_back(messageFromJson(m));
            } catch (const std::exception& e) {
                throw std::runtime_error("cannot reopen this session: " + where + " holds a message GAIA cannot read (" +
                                         e.what() + ")");
            }
        }
        if (!turn.empty()) all.push_back(std::move(turn));
    }
    return all;
}

namespace {
std::string turnJson(const std::vector<Message>& turn) {
    json messages = json::array();
    for (const auto& m : turn) messages.push_back(m.toJson());
    return wire::dumps(messages);
}
}  // namespace

void SessionTranscript::begin(const std::vector<Message>& question) {
    db_.prepare("INSERT INTO turns(messages, owner) VALUES (?, ?)").bindAll(turnJson(question), owner_).execute();
    pending_ = db_.lastInsertRowId();
}

void SessionTranscript::record(const std::vector<Message>& turn) {
    const std::string payload = turnJson(turn);
    bool replaced = false;
    if (pending_ != 0) {
        db_.prepare("UPDATE turns SET messages = ?, owner = NULL WHERE id = ?").bindAll(payload, pending_).execute();
        replaced = db_.changes() > 0;
    }
    // No begin(), or the session was cleared since.
    if (!replaced) db_.prepare("INSERT INTO turns(messages) VALUES (?)").bindAll(payload).execute();
    pending_ = 0;
}

void SessionTranscript::discardPending() {
    if (pending_ == 0) return;
    db_.prepare("DELETE FROM turns WHERE id = ?").bindAll(pending_).execute();
    pending_ = 0;
}

void SessionTranscript::clear() {
    db_.execute("DELETE FROM turns");
    pending_ = 0;
}

// ---- the listing ----

struct SessionIndex::Lock {
#ifdef _WIN32
    HANDLE handle = INVALID_HANDLE_VALUE;
    ~Lock() {
        if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
    }
#else
    int fd = -1;
    ~Lock() {
        if (fd >= 0) close(fd);
    }
#endif
};

namespace {
// One byte at offset 0, the range the terminal app's own try-lock tests. The lock, not the
// pid, says the session is open: it ends with the process however that ends.
template <typename LockT>
std::unique_ptr<LockT> holdLock(const fs::path& path) {
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    auto lock = std::make_unique<LockT>();
#ifdef _WIN32
    lock->handle = CreateFileW(path.wstring().c_str(), GENERIC_READ | GENERIC_WRITE,
                               FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_ALWAYS,
                               FILE_ATTRIBUTE_NORMAL, nullptr);
    if (lock->handle == INVALID_HANDLE_VALUE) {
        throw std::runtime_error("could not open the session lock " + path.u8string());
    }
    for (int attempt = 0; attempt < kAttempts; ++attempt) {
        OVERLAPPED at{};
        if (LockFileEx(lock->handle, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &at)) return lock;
        std::this_thread::sleep_for(kPause);
    }
#else
    lock->fd = open(path.c_str(), O_RDWR | O_CREAT | O_APPEND, 0600);
    if (lock->fd < 0) throw std::runtime_error("could not open the session lock " + path.u8string());
    for (int attempt = 0; attempt < kAttempts; ++attempt) {
        if (flock(lock->fd, LOCK_EX | LOCK_NB) == 0) return lock;
        std::this_thread::sleep_for(kPause);
    }
#endif
    return nullptr;
}
}  // namespace

void SessionIndex::checkKind(const std::string& kind) {
    static const std::regex ok("^[a-z][a-z0-9_-]{0,31}$");
    if (!std::regex_match(kind, ok)) {
        throw std::invalid_argument("invalid --session-kind '" + kind +
                                    "': use a short lowercase word such as 'chat', 'eval' or 'scheduled'");
    }
}

std::string SessionIndex::titleFrom(const std::string& query) {
    size_t at = 0;
    while (at <= query.size()) {
        size_t end = query.find_first_of("\r\n", at);
        if (end == std::string::npos) end = query.size();
        const std::string line = collapseSpaces(query.substr(at, end - at));
        if (!line.empty()) return cutTo(line, kTitleMax);
        at = end + 1;
    }
    return "";
}

SessionIndex::SessionIndex(const std::string& historyPath, const std::string& kind) {
    const fs::path history = fs::u8path(historyPath);
    sessionId_ = history.stem().u8string();
    static const std::regex hexId("^[0-9a-f]{8,64}$");
    if (!std::regex_match(sessionId_, hexId) || history.extension() != ".sqlite3") {
        throw std::invalid_argument("--session-kind needs a --history-file named <id>.sqlite3 with a hex id, so a host "
                                    "can list and reopen it; got '" + history.filename().u8string() + "'");
    }
    checkKind(kind);
    metaPath_ = withSuffix(historyPath, ".json").u8string();
    transcriptPath_ = withSuffix(historyPath, ".jsonl").u8string();
    lock_ = holdLock<Lock>(withSuffix(historyPath, ".lock"));
    if (!lock_) {
        throw SessionOpenElsewhere("session " + sessionId_ +
                                   " is open in another GAIA window. Close it there first, then reopen it here.");
    }
    const double now = nowSeconds();
    meta_ = {{"version", kIndexVersion}, {"id", sessionId_}, {"title", ""}, {"kind", kind}, {"status", "done"},
             {"created_at", now},        {"updated_at", now}, {"pid", processId()}, {"turns", 0}};
    std::error_code ec;
    if (!fs::exists(fs::u8path(metaPath_), ec)) return;
    json saved;
    try {
        std::ifstream in(fs::u8path(metaPath_), std::ios::binary);
        if (!in) throw std::runtime_error("it could not be opened");
        saved = json::parse(in);
        if (!saved.is_object()) throw std::runtime_error("it is not an object");
    } catch (const std::exception& e) {
        release();
        throw std::runtime_error("cannot reopen session " + sessionId_ + ": its index " + metaPath_ + " is unreadable (" +
                                 e.what() + "). Delete it to start the session's listing over; the transcript itself "
                                 "is untouched.");
    }
    for (const char* key : {"title", "kind", "created_at", "turns"}) {
        if (saved.contains(key)) meta_[key] = saved[key];
    }
    // A turn still marked in progress ended with its process.
    save({{"status", saved.value("status", "") == "done" ? "done" : "failed"}});
}

SessionIndex::~SessionIndex() = default;

json SessionIndex::meta() const {
    std::lock_guard<std::mutex> lock(mu_);
    return meta_;
}

void SessionIndex::release() { lock_.reset(); }

void SessionIndex::save(const json& changes, bool clearPid) {
    for (const auto& [key, value] : changes.items()) meta_[key] = value;
    meta_["updated_at"] = nowSeconds();
    meta_["pid"] = clearPid ? 0 : processId();
    writePrivate(fs::u8path(metaPath_), wire::dumps(meta_));
}

void SessionIndex::turnStarted(const std::string& query) {
    std::lock_guard<std::mutex> lock(mu_);
    query_ = query;
    inTurn_ = true;
    json changes = {{"status", "running"}};
    if (meta_.value("title", "").empty()) changes["title"] = titleFrom(query);
    save(changes);
}

void SessionIndex::observe(const json& event) {
    const std::string type = event.value("type", "");
    std::lock_guard<std::mutex> lock(mu_);
    if (!inTurn_) return;
    const auto text = [&event](const char* key) {
        return event.contains(key) && event[key].is_string() ? event[key].get<std::string>() : std::string();
    };
    if (type == "needs_confirmation") {
        save({{"status", "waiting"}});
    } else if (type == "final") {
        finish("done", {{"answer", text("answer")}});
    } else if (type == "error") {
        finish("failed", {{"error", text("detail")}});
    } else if (meta_.value("status", "") == "waiting") {
        save({{"status", "running"}});
    }
}

void SessionIndex::finish(const std::string& status, const json& outcome) {
    inTurn_ = false;
    json line = {{"user", query_}};
    line.update(outcome);
    const fs::path path = fs::u8path(transcriptPath_);
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    makePrivateFile(transcriptPath_);
    {
        std::ofstream out(path, std::ios::binary | std::ios::app);
        out << wire::dumps(line) << "\n";
        out.flush();
        if (!out) throw std::runtime_error("could not write " + transcriptPath_);
    }
    save({{"status", status}, {"turns", meta_.value("turns", 0) + 1}});
}

void SessionIndex::cleared() {
    std::lock_guard<std::mutex> lock(mu_);
    inTurn_ = false;
    writePrivate(fs::u8path(transcriptPath_), "");
    save({{"title", ""}, {"turns", 0}, {"status", "done"}});
}

void SessionIndex::closed() {
    std::lock_guard<std::mutex> lock(mu_);
    struct Release {
        SessionIndex& self;
        ~Release() { self.release(); }
    } letGo{*this};
    std::error_code ec;
    // Nothing is written for a session with no turns.
    if (fs::exists(fs::u8path(metaPath_), ec)) save({}, true);
}

}  // namespace gaia
