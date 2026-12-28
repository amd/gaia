// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/session.h"
#include "gaia/history_summary.h"
#include "gaia/json_utils.h"

#include "gaia/security.h"
#include "replace_file.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <random>
#include <sstream>
#include <stdexcept>

namespace fs = std::filesystem;

namespace gaia {

// ---------------------------------------------------------------------------
// Internal helpers
// ---------------------------------------------------------------------------

namespace {

/// Convert a MessageRole enum to/from string for JSON serialization.
MessageRole roleFromString(const std::string& s) {
    if (s == "system")    return MessageRole::SYSTEM;
    if (s == "user")      return MessageRole::USER;
    if (s == "assistant") return MessageRole::ASSISTANT;
    if (s == "tool")      return MessageRole::TOOL;
    throw std::runtime_error("Unknown message role: " + s);
}

/// Get the current UTC time as an ISO 8601 string, to the microsecond: list() sorts by it, and
/// two short runs can save within one second.
std::string nowIso8601() {
    auto now = std::chrono::system_clock::now();
    auto time = std::chrono::system_clock::to_time_t(now);
    std::tm tm{};
#ifdef _WIN32
    gmtime_s(&tm, &time);
#else
    gmtime_r(&time, &tm);
#endif
    std::ostringstream oss;
    const auto micros =
        std::chrono::duration_cast<std::chrono::microseconds>(now - std::chrono::system_clock::from_time_t(time)).count();
    oss << std::put_time(&tm, "%Y-%m-%dT%H:%M:%S") << '.' << std::setw(6) << std::setfill('0') << micros << 'Z';
    return oss.str();
}

/// Get a timestamp string suitable for an ID (YYYYMMDD-HHMMSS).
std::string nowIdTimestamp() {
    auto now = std::chrono::system_clock::now();
    auto time = std::chrono::system_clock::to_time_t(now);
    std::tm tm{};
#ifdef _WIN32
    gmtime_s(&tm, &time);
#else
    gmtime_r(&time, &tm);
#endif
    std::ostringstream oss;
    oss << std::put_time(&tm, "%Y%m%d-%H%M%S");
    return oss.str();
}

} // anonymous namespace

// ---------------------------------------------------------------------------
// SessionStore — construction
// ---------------------------------------------------------------------------

std::string SessionStore::defaultDir() {
    const std::string home = gaiaHome();
    if (home.empty()) {
        // A shared folder such as /tmp would let another account read saved chats.
        throw std::runtime_error("Neither GAIA_HOME nor the home folder variable is set, so there is no private "
                                 "folder for saved sessions. Set GAIA_HOME, or pass a folder to SessionStore.");
    }
    return (fs::u8path(home) / "sessions").u8string();
}

SessionStore::SessionStore()
    : SessionStore(defaultDir()) {}

SessionStore::SessionStore(const std::string& dir)
    : dir_(dir) {}

// ---------------------------------------------------------------------------
// ID validation
// ---------------------------------------------------------------------------

void SessionStore::validateId(const std::string& id) {
    if (id.empty()) {
        throw std::invalid_argument("Session ID must not be empty");
    }
    for (char c : id) {
        if (!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '_') {
            throw std::invalid_argument(
                "Session ID contains invalid character '" + std::string(1, c) +
                "'. Only alphanumeric, hyphens, and underscores are allowed.");
        }
    }
}

// ---------------------------------------------------------------------------
// Path helper
// ---------------------------------------------------------------------------

std::string SessionStore::pathForId(const std::string& id) const {
    fs::path p = fs::u8path(dir_) / (id + ".json");
    return p.u8string();
}

// ---------------------------------------------------------------------------
// Message serialization
// ---------------------------------------------------------------------------

Message SessionStore::messageFromJson(const json& j) {
    Message m;

    // Role (required)
    if (!j.contains("role") || !j["role"].is_string()) {
        throw std::runtime_error("Message JSON missing 'role' string field");
    }
    m.role = roleFromString(j["role"].get<std::string>());

    // Preserve the wire representation, including ordered vision content parts.
    if (j.contains("content")) {
        if (j["content"].is_string()) {
            m.content = j["content"].get<std::string>();
        } else if (j["content"].is_array()) {
            m.parts.emplace();
            m.parts->reserve(j["content"].size());
            for (const auto& part : j["content"]) {
                if (!part.is_object() || !part.contains("type") ||
                    !part["type"].is_string()) {
                    throw std::runtime_error("Message content part missing 'type' string field");
                }
                const auto type = part["type"].get<std::string>();
                if (type == "text") {
                    if (!part.contains("text") || !part["text"].is_string()) {
                        throw std::runtime_error("Text content part missing 'text' string field");
                    }
                    const auto text = part["text"].get<std::string>();
                    m.parts->push_back(ContentPart::makeText(text));
                    // Keep the existing text view for callers that read content.
                    if (!m.content.empty()) m.content += "\n";
                    m.content += text;
                } else if (type == "image_url") {
                    if (!part.contains("image_url") || !part["image_url"].is_object() ||
                        !part["image_url"].contains("url") ||
                        !part["image_url"]["url"].is_string()) {
                        throw std::runtime_error("Image content part missing 'image_url.url' string field");
                    }
                    m.parts->push_back(ContentPart::makeImageUrl(
                        part["image_url"]["url"].get<std::string>()));
                } else {
                    throw std::runtime_error("Unsupported message content part type: " + type);
                }
            }
        }
    }

    // Optional fields
    if (j.contains("name") && j["name"].is_string()) {
        m.name = j["name"].get<std::string>();
    }
    if (j.contains("tool_call_id") && j["tool_call_id"].is_string()) {
        m.toolCallId = j["tool_call_id"].get<std::string>();
    }
    // Native tool_calls must round-trip, or a resumed session replays role=tool
    // messages whose originating assistant turn has lost its tool_calls array.
    if (j.contains("tool_calls") && j["tool_calls"].is_array()) {
        for (const auto& entry : j["tool_calls"]) {
            m.toolCalls.push_back(ToolCall::fromJson(entry));
        }
    }

    return m;
}

// ---------------------------------------------------------------------------
// save
// ---------------------------------------------------------------------------

void SessionStore::save(const std::string& id, const std::vector<Message>& history) {
    save(id, history, "");
}

void SessionStore::save(const std::string& id, const std::vector<Message>& history,
                        const std::string& workingDirectory) {
    validateId(id);

    // Owner-only: saved chats are the user's own words.
    std::error_code ec;
    makePrivateDir(dir_);

    // Build JSON envelope
    json j;
    j["version"] = 1;
    j["id"] = id;
    j["timestamp"] = nowIso8601();
    if (!workingDirectory.empty()) j["working_directory"] = workingDirectory;

    json messages = json::array();
    for (const auto& msg : history) {
        messages.push_back(msg.toJson());
    }
    j["messages"] = messages;

    // Written beside the session and renamed over it, so a failed write never
    // leaves a half-written session where the last good one was.
    const std::string path = pathForId(id);
    static const unsigned int processTag = std::random_device{}();
    static std::atomic<unsigned long long> saves{0};
    const std::string tmp =
        path + ".tmp-" + std::to_string(processTag) + "-" + std::to_string(saves.fetch_add(1));
    makePrivateFile(tmp);
    {
        std::ofstream f(fs::u8path(tmp));
        if (!f.is_open()) {
            throw std::runtime_error("Failed to open session file for writing: " + tmp);
        }
        f << j.dump(2, ' ', false, json::error_handler_t::replace) << "\n";
        f.close();
        if (f.fail()) {
            fs::remove(fs::u8path(tmp), ec);
            throw std::runtime_error("Failed to write session file: " + tmp);
        }
    }
    const std::string why = detail::replaceFile(fs::u8path(tmp), fs::u8path(path));
    if (!why.empty()) {
        throw std::runtime_error("Failed to move the saved session into place at '" + path + "': " + why);
    }
}

// ---------------------------------------------------------------------------
// load
// ---------------------------------------------------------------------------

std::vector<Message> SessionStore::load(const std::string& id) const {
    std::string saveId;
    return loadForResume(id, saveId);
}

std::vector<Message> SessionStore::loadForResume(const std::string& id, std::string& saveId) const {
    std::string folder;
    return loadForResume(id, saveId, folder);
}

std::vector<Message> SessionStore::loadForResume(const std::string& id, std::string& saveId,
                                                 std::string& workingDirectory) const {
    validateId(id);

    std::string path = pathForId(id);
    std::ifstream f(fs::u8path(path));
    if (!f.is_open()) {
        throw std::runtime_error("Session not found: " + id);
    }

    json j;
    try {
        j = parseBoundedJson(f);
    } catch (const json::parse_error& e) {
        throw std::runtime_error(
            "Failed to parse session file '" + path + "': " + e.what());
    }

    // Only import conversation text. A legacy file can include folder grants,
    // indexed documents and watched directories. None confers access on a new
    // native session. Do not pass through old system prompts or tool calls.
    if (!j.contains("messages") && j.contains("chat_history") && j["chat_history"].is_array()) {
        std::vector<Message> imported;
        for (const auto& entry : j["chat_history"]) {
            if (!entry.is_object() || !entry.contains("role") ||
                (entry["role"] != "user" && entry["role"] != "assistant") ||
                !entry.contains("content") || !entry["content"].is_string() ||
                entry.contains("tool_calls") || entry.contains("tool_call_id")) {
                throw std::runtime_error("Cannot resume legacy session '" + path +
                                         "'. Only user and assistant text can be imported. "
                                         "The original is unchanged. Start a new session to continue.");
            }
            imported.push_back(messageFromJson({{"role", entry["role"]}, {"content", entry["content"]}}));
        }
        if (imported.empty()) throw std::runtime_error("Legacy session '" + path + "' has no conversation to resume.");
        std::string next;
        do {
            next = generateId() + "-" + std::to_string(std::random_device{}());
        } while (exists(next));
        workingDirectory.clear();
        saveId = std::move(next);
        return imported;
    }
    if (!j.contains("messages") || !j["messages"].is_array()) {
        throw std::runtime_error(
            "Session file '" + path + "' is malformed: missing 'messages' array");
    }
    std::vector<Message> history;
    history.reserve(j["messages"].size());
    for (const auto& msgJson : j["messages"]) {
        history.push_back(messageFromJson(msgJson));
    }
    const auto folder = j.find("working_directory");
    workingDirectory = folder != j.end() && folder->is_string() ? folder->get<std::string>() : std::string();
    saveId = id;
    return history;
}

// ---------------------------------------------------------------------------
// exists
// ---------------------------------------------------------------------------

bool SessionStore::exists(const std::string& id) const {
    validateId(id);
    return fs::exists(fs::u8path(pathForId(id)));
}

// ---------------------------------------------------------------------------
// remove
// ---------------------------------------------------------------------------

bool SessionStore::remove(const std::string& id) {
    validateId(id);
    std::error_code ec;
    return fs::remove(fs::u8path(pathForId(id)), ec);
}

// ---------------------------------------------------------------------------
// list
// ---------------------------------------------------------------------------

std::vector<SessionInfo> SessionStore::list() const {
    std::vector<SessionInfo> sessions;

    if (!fs::exists(fs::u8path(dir_)) || !fs::is_directory(fs::u8path(dir_))) {
        return sessions;
    }

    for (const auto& entry : fs::directory_iterator(fs::u8path(dir_))) {
        if (!entry.is_regular_file()) continue;
        if (entry.path().extension() != ".json") continue;

        try {
            std::ifstream f(entry.path());
            if (!f.is_open()) throw std::runtime_error("the file could not be opened");

            json j = parseBoundedJson(f);

            SessionInfo info;
            info.id = j.value("id", entry.path().stem().u8string());
            info.timestamp = j.value("timestamp", "");
            info.file = entry.path().u8string();
            if (j.contains("working_directory") && j["working_directory"].is_string()) {
                info.workingDirectory = j["working_directory"].get<std::string>();
            }

            const bool legacy = !j.contains("messages") && j.contains("chat_history") && j["chat_history"].is_array();
            if (legacy) {
                info.id = entry.path().stem().u8string();
                info.timestamp = j.value("updated_at", "");
                info.workingDirectory.clear(); // Only an explicit resume can import a Python chat.
            }
            const char* key = legacy ? "chat_history" : "messages";
            if (j.contains(key) && j[key].is_array()) {
                info.messageCount = j[key].size();

                // Preview: first user message, truncated
                for (const auto& msg : j[key]) {
                    if (msg.value("role", "") == "user") {
                        std::string content;
                        if (msg.contains("content") && msg["content"].is_string()) {
                            // The user's words, not a summary banner a fold put in front of them.
                            content = history_summary::userWords(msg["content"].get<std::string>());
                        }
                        if (content.size() > 100) {
                            content = content.substr(0, 97) + "...";
                        }
                        info.preview = content;
                        break;
                    }
                }
            }

            sessions.push_back(std::move(info));
        } catch (const std::exception& e) {
            // Listed, not skipped: a session that vanished from the list looks deleted.
            SessionInfo broken;
            broken.id = entry.path().stem().u8string();
            broken.problem = e.what();
            broken.file = entry.path().u8string();
            broken.preview = "[unreadable session file " + entry.path().filename().u8string() + "]";
            sessions.push_back(std::move(broken));
        }
    }

    // Sort by timestamp, newest first
    std::sort(sessions.begin(), sessions.end(),
              [](const SessionInfo& a, const SessionInfo& b) {
                  return a.timestamp > b.timestamp;
              });

    return sessions;
}

// ---------------------------------------------------------------------------
// generateId
// ---------------------------------------------------------------------------

std::string SessionStore::generateId() {
    // Every id after the first carries its number, so two calls in one second differ.
    static std::atomic<unsigned long long> issued{0};
    const unsigned long long n = issued.fetch_add(1);
    const std::string base = "session-" + nowIdTimestamp();
    return n == 0 ? base : base + "-" + std::to_string(n);
}

} // namespace gaia
