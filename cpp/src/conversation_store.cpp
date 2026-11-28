// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/conversation_store.h"

#include <algorithm>
#include <chrono>
#include <cctype>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <random>
#include <set>
#include <tuple>

#include "gaia/memory_store.h"
#include "gaia/types.h"

namespace fs = std::filesystem;

namespace gaia {

namespace {

std::string isoUtc(std::time_t t) {
    std::tm tm{};
#ifdef _WIN32
    gmtime_s(&tm, &t);
#else
    gmtime_r(&t, &tm);
#endif
    char buf[32];
    std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &tm);
    return buf;
}

// The words of free text, lower-cased; punctuation never reaches FTS as syntax.
std::vector<std::string> wordsOf(const std::string& text) {
    std::vector<std::string> words;
    std::string word;
    for (unsigned char c : text) {
        if (std::isalnum(c) || c >= 0x80) {
            word.push_back(static_cast<char>(c < 0x80 ? std::tolower(c) : c));
        } else if (!word.empty()) {
            words.push_back(std::move(word));
            word.clear();
        }
    }
    if (!word.empty()) words.push_back(std::move(word));
    return words;
}

std::string ftsOf(const std::vector<std::string>& words, const char* joiner) {
    std::string out;
    for (const auto& w : words) {
        if (!out.empty()) out += joiner;
        out += "\"" + w + "\"";
    }
    return out;
}

// Content words cut to a four-letter stem, so "prefers themes" meets "prefer a theme". A token
// with a digit, or ending in + or #, is kept whole: -5 is not 5 and C++ is not C. The rule is the
// Python agent's `content_stems`.
std::set<std::string> factStems(const std::string& text) {
    static const std::set<std::string> common = {
        "the",  "and",   "for",   "are",  "was",    "were",  "has",   "have", "had",   "not",  "but",  "with",
        "this", "that",  "from",  "they", "their",  "them",  "you",   "your", "yours", "our",  "its",  "his",
        "her",  "she",   "him",   "who",  "what",   "when",  "where", "which", "why",  "how",  "all",  "any",
        "can",  "could", "would", "should", "will", "about", "into",  "than", "then",  "there", "here", "also",
        "just", "like",  "user",  "users", "user's"};
    const auto isWord = [](unsigned char c) { return std::isalnum(c) || c == '\'' || c >= 0x80; };
    std::set<std::string> stems;
    const std::size_t n = text.size();
    for (std::size_t i = 0; i < n;) {
        const unsigned char c = static_cast<unsigned char>(text[i]);
        std::string token;
        const bool signedNumber = (c == '+' || c == '-') && i + 1 < n && std::isdigit(static_cast<unsigned char>(text[i + 1])) &&
                                  (i == 0 || !(std::isalnum(static_cast<unsigned char>(text[i - 1])) || text[i - 1] == '_'));
        if (signedNumber) {
            token.push_back(static_cast<char>(c));
            for (++i; i < n && std::isdigit(static_cast<unsigned char>(text[i])); ++i) token.push_back(text[i]);
        } else if (isWord(c)) {
            for (; i < n && isWord(static_cast<unsigned char>(text[i])); ++i) {
                const unsigned char w = static_cast<unsigned char>(text[i]);
                token.push_back(static_cast<char>(w < 0x80 ? std::tolower(w) : w));
            }
            // C++ and C#: the suffix is part of the name.
            std::size_t symbols = i;
            while (symbols < n && (text[symbols] == '+' || text[symbols] == '#')) ++symbols;
            const bool named = symbols > i && std::isalpha(static_cast<unsigned char>(token[0])) &&
                               (symbols == n || !(std::isalnum(static_cast<unsigned char>(text[symbols])) || text[symbols] == '_'));
            if (named) {
                token.append(text, i, symbols - i);
                i = symbols;
            }
        } else {
            ++i;
            continue;
        }
        const bool whole = token.back() == '+' || token.back() == '#' ||
                           std::any_of(token.begin(), token.end(), [](unsigned char ch) { return std::isdigit(ch); });
        if (whole) {
            stems.insert(token);
        } else if (token.size() >= 3 && !common.count(token)) {
            // Four characters, not four bytes.
            std::size_t at = 0;
            for (int chars = 0; at < token.size() && chars < 4; ++chars) {
                ++at;
                while (at < token.size() && (static_cast<unsigned char>(token[at]) & 0xC0) == 0x80) ++at;
            }
            stems.insert(token.substr(0, at));
        }
    }
    return stems;
}

// At most `maxChars` characters of UTF-8 text, never half a character.
std::string clipChars(const std::string& text, std::size_t maxChars) {
    std::size_t chars = 0, at = 0;
    while (at < text.size() && chars < maxChars) {
        ++at;
        while (at < text.size() && (static_cast<unsigned char>(text[at]) & 0xC0) == 0x80) ++at;
        ++chars;
    }
    return text.substr(0, at);
}

ConversationTurn rowToTurn(Statement& s) {
    ConversationTurn t;
    t.id = s.columnInt64(0);
    t.sessionId = s.columnText(1);
    t.role = s.columnText(2);
    t.content = s.columnText(3);
    t.timestamp = s.columnText(4);
    return t;
}

json turnJson(const ConversationTurn& t) {
    return {{"id", t.id}, {"session_id", t.sessionId}, {"role", t.role}, {"content", t.content}, {"timestamp", t.timestamp}};
}

bool allDigits(const std::string& text, std::size_t from, std::size_t count) {
    if (text.size() < from + count) return false;
    for (std::size_t i = from; i < from + count; ++i) {
        if (!std::isdigit(static_cast<unsigned char>(text[i]))) return false;
    }
    return true;
}

}  // namespace

std::string ConversationStore::defaultPath() {
    std::string base = getEnvVar("GAIA_HOME");
    if (base.empty()) {
#ifdef _WIN32
        const std::string home = getEnvVar("USERPROFILE");
#else
        const std::string home = getEnvVar("HOME");
#endif
        if (home.empty()) throw std::runtime_error("Can't place the conversation store: HOME is not set");
        base = (fs::path(home) / ".gaia").string();
    }
    return (fs::path(base) / "conversations-cpp.db").string();
}

ConversationStore::ConversationStore(const std::string& path) {
    if (path == ":memory:") {
        db_ = std::make_unique<Database>(Database::inMemory());
    } else {
        std::error_code ec;
        fs::create_directories(fs::path(path).parent_path(), ec);
        // What people said is theirs alone: the file is made readable by its owner only, and
        // SQLite gives its journal files the same permissions.
        if (!fs::exists(fs::u8path(path), ec)) {
            std::ofstream(fs::u8path(path), std::ios::binary | std::ios::app).close();
            fs::permissions(fs::u8path(path), fs::perms::owner_read | fs::perms::owner_write, fs::perm_options::replace, ec);
        }
        db_ = std::make_unique<Database>(path);
        pending_ = pendingDeletesPath(path);
        // Deleted text is overwritten in the file, not left in free pages.
        db_->prepare("PRAGMA secure_delete=ON").step();
    }
    db_->migrate({Migration::fromSql(1, "conversations + fts", R"(
CREATE TABLE conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, timestamp TEXT NOT NULL);
CREATE INDEX idx_conv_session ON conversations(session_id);
CREATE INDEX idx_conv_ts ON conversations(timestamp DESC);
CREATE VIRTUAL TABLE conversations_fts USING fts5(content, tokenize='porter unicode61');
CREATE TABLE deleted_sessions (session_id TEXT PRIMARY KEY, deleted_at TEXT NOT NULL);
)")});
}

// After a delete: the search index is rewritten without the removed text, and the journal emptied.
void ConversationStore::scrubLocked() {
    db_->execute("INSERT INTO conversations_fts(conversations_fts) VALUES('optimize')");
    if (pending_.empty()) return;
    try {
        db_->prepare("PRAGMA wal_checkpoint(TRUNCATE)").step();
    } catch (const std::exception&) {
        // Another agent has the file open mid-read: SQLite empties the journal at its next checkpoint.
    }
}

std::string ConversationStore::pendingDeletesPath(const std::string& dbPath) {
    return (fs::u8path(dbPath).parent_path() / "conversations-cpp.deleted").u8string();
}

std::size_t ConversationStore::applyPendingDeletes() {
    if (pending_.empty()) return 0;
    std::error_code ec;
    const fs::path list = fs::u8path(pending_);
    // Taken aside first, so an id the app adds meanwhile lands in a new list and isn't lost.
    std::vector<fs::path> taken;
    if (fs::exists(list, ec)) {
        // Unique across processes: another agent's list taken this second must not be replaced.
        static thread_local std::mt19937_64 rng(std::random_device{}());
        const fs::path aside = fs::u8path(pending_ + "." + std::to_string(std::time(nullptr)) + "-" +
                                          std::to_string(rng()) + ".applying");
        fs::rename(list, aside, ec);
        if (!ec) taken.push_back(aside);  // else another agent took it this instant and applies it
    }
    // A list taken aside by an agent that stopped before applying it is still owed.
    const std::string prefix = list.filename().u8string() + ".";
    for (fs::directory_iterator it(list.parent_path(), ec), end; !ec && it != end; it.increment(ec)) {
        const std::string name = it->path().filename().u8string();
        if (name.rfind(prefix, 0) != 0 || it->path().extension() != ".applying") continue;
        if (std::find(taken.begin(), taken.end(), it->path()) != taken.end()) continue;
        const auto age = fs::file_time_type::clock::now() - fs::last_write_time(it->path(), ec);
        if (!ec && age > std::chrono::seconds(30)) taken.push_back(it->path());
    }
    std::size_t removed = 0;
    for (const fs::path& file : taken) {
        std::vector<std::string> ids;
        {
            std::ifstream in(file, std::ios::binary);
            if (!in) continue;  // applied and removed by another agent meanwhile
            std::string line;
            while (std::getline(in, line)) {
                while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
                if (!line.empty()) ids.push_back(line);
            }
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            Transaction txn(*db_, Transaction::Behavior::Immediate);
            for (const auto& id : ids) removed += id == "*" ? eraseAllLocked() : deleteSessionLocked(id);
            txn.commit();
            if (!ids.empty()) scrubLocked();
        }
        fs::remove(file, ec);
    }
    return removed;
}

std::string ConversationStore::daysAgo(int days) {
    return isoUtc(std::time(nullptr) - static_cast<std::time_t>(days) * 86400);
}

std::string ConversationStore::normalizeBound(const std::string& text, bool endOfDay) {
    const std::size_t first = text.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return "";
    const std::string t = text.substr(first);
    // 2026-11-28, optionally followed by T or a space and 23:02[:15], then Z or an offset.
    if (!allDigits(t, 0, 4) || t.size() < 10 || t[4] != '-' || !allDigits(t, 5, 2) || t[7] != '-' || !allDigits(t, 8, 2)) {
        return "";
    }
    std::tm tm{};
    tm.tm_year = std::stoi(t.substr(0, 4)) - 1900;
    tm.tm_mon = std::stoi(t.substr(5, 2)) - 1;
    tm.tm_mday = std::stoi(t.substr(8, 2));
    tm.tm_hour = endOfDay ? 23 : 0;
    tm.tm_min = tm.tm_sec = endOfDay ? 59 : 0;
    std::size_t at = 10;
    if (t.size() >= 16 && (t[10] == 'T' || t[10] == ' ') && allDigits(t, 11, 2) && t[13] == ':' && allDigits(t, 14, 2)) {
        tm.tm_hour = std::stoi(t.substr(11, 2));
        tm.tm_min = std::stoi(t.substr(14, 2));
        at = 16;
        if (t.size() >= 19 && t[16] == ':' && allDigits(t, 17, 2)) {
            tm.tm_sec = std::stoi(t.substr(17, 2));
            at = 19;
        }
        while (at < t.size() && (t[at] == '.' || std::isdigit(static_cast<unsigned char>(t[at])))) ++at;  // fractions
    }
#ifdef _WIN32
    std::time_t when = _mkgmtime(&tm);
#else
    std::time_t when = timegm(&tm);
#endif
    if (when == static_cast<std::time_t>(-1)) return "";
    // +02:00 is two hours ahead of UTC, so the same moment in UTC is two hours earlier.
    if (at + 5 < t.size() && (t[at] == '+' || t[at] == '-') && allDigits(t, at + 1, 2) && t[at + 3] == ':' &&
        allDigits(t, at + 4, 2)) {
        const long offset = std::stol(t.substr(at + 1, 2)) * 3600 + std::stol(t.substr(at + 4, 2)) * 60;
        when -= t[at] == '+' ? offset : -offset;
    }
    return isoUtc(when);
}

bool ConversationStore::storeTurn(const std::string& sessionId, const std::string& role, const std::string& content) {
    if (sessionId.empty() || content.find_first_not_of(" \t\r\n") == std::string::npos) return false;
    // A password pasted into a chat is not kept where a later search would repeat it.
    if (!MemoryStore::refusalFor(content).empty()) return false;
    const std::string kept = clipChars(content, kMaxTurnChars);
    applyPendingDeletes();
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction txn(*db_, Transaction::Behavior::Immediate);
    {
        auto gone = db_->prepare("SELECT 1 FROM deleted_sessions WHERE session_id = ?");
        gone.bindAll(sessionId);
        if (gone.step()) return false;
    }
    db_->prepare("INSERT INTO conversations (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)")
        .bindAll(sessionId, role, kept, isoUtc(std::time(nullptr)))
        .execute();
    std::int64_t id = 0;
    {
        auto last = db_->prepare("SELECT last_insert_rowid()");
        last.step();
        id = last.columnInt64(0);
    }
    db_->prepare("INSERT INTO conversations_fts (rowid, content) VALUES (?, ?)").bindAll(id, kept).execute();
    txn.commit();
    return true;
}

std::vector<ConversationTurn> ConversationStore::select(const std::string& ftsQuery, int limit, const std::string& since,
                                                        const std::string& until) {
    std::string where = "1=1";
    if (!since.empty()) where += " AND c.timestamp >= ?";
    if (!until.empty()) where += " AND c.timestamp <= ?";
    const std::string cols = "c.id, c.session_id, c.role, c.content, c.timestamp";
    std::vector<ConversationTurn> out;
    auto s = ftsQuery.empty()
                 ? db_->prepare("SELECT " + cols + " FROM conversations c WHERE " + where +
                                " ORDER BY c.timestamp DESC, c.id DESC LIMIT ?")
                 : db_->prepare("SELECT " + cols +
                                " FROM conversations_fts f JOIN conversations c ON c.id = f.rowid"
                                " WHERE conversations_fts MATCH ? AND " + where +
                                " ORDER BY bm25(conversations_fts) LIMIT ?");
    int i = 1;
    if (!ftsQuery.empty()) s.bindText(i++, ftsQuery);
    if (!since.empty()) s.bindText(i++, since);
    if (!until.empty()) s.bindText(i++, until);
    s.bindInt64(i, limit);
    while (s.step()) out.push_back(rowToTurn(s));
    return out;
}

std::vector<ConversationTurn> ConversationStore::search(const std::string& query, int limit, const std::string& since,
                                                        const std::string& until) {
    limit = std::clamp(limit, 1, 50);
    const std::vector<std::string> words = wordsOf(query);
    if (words.empty()) return {};
    applyPendingDeletes();
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<ConversationTurn> out = select(ftsOf(words, " AND "), limit, since, until);
    if (out.empty() && words.size() > 1) out = select(ftsOf(words, " OR "), limit, since, until);
    return out;
}

std::vector<ConversationTurn> ConversationStore::recent(int limit, const std::string& since, const std::string& until) {
    limit = std::clamp(limit, 1, 50);
    applyPendingDeletes();
    std::lock_guard<std::mutex> lock(mutex_);
    return select("", limit, since, until);
}

std::size_t ConversationStore::count(const std::string& exceptSession) {
    applyPendingDeletes();
    std::lock_guard<std::mutex> lock(mutex_);
    auto s = db_->prepare("SELECT COUNT(*) FROM conversations WHERE session_id != ?");
    s.bindAll(exceptSession);
    s.step();
    return static_cast<std::size_t>(s.columnInt64(0));
}

std::size_t ConversationStore::deleteSessionLocked(const std::string& sessionId) {
    db_->prepare("DELETE FROM conversations_fts WHERE rowid IN (SELECT id FROM conversations WHERE session_id = ?)")
        .bindAll(sessionId)
        .execute();
    db_->prepare("DELETE FROM conversations WHERE session_id = ?").bindAll(sessionId).execute();
    const std::size_t removed = static_cast<std::size_t>(db_->changes());
    db_->prepare("INSERT OR IGNORE INTO deleted_sessions (session_id, deleted_at) VALUES (?, ?)")
        .bindAll(sessionId, isoUtc(std::time(nullptr)))
        .execute();
    return removed;
}

std::size_t ConversationStore::deleteSession(const std::string& sessionId) {
    if (sessionId.empty()) return 0;
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction txn(*db_, Transaction::Behavior::Immediate);
    const std::size_t removed = deleteSessionLocked(sessionId);
    txn.commit();
    if (removed > 0) scrubLocked();
    return removed;
}

std::size_t ConversationStore::forgetMentions(const std::string& forgottenFact) {
    const std::set<std::string> fact = factStems(forgottenFact);
    if (fact.empty()) return 0;
    applyPendingDeletes();
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<std::int64_t> ids;
    {
        Transaction txn(*db_, Transaction::Behavior::Immediate);
        auto all = db_->prepare("SELECT id, content FROM conversations");
        while (all.step()) {
            const std::set<std::string> said = factStems(all.columnText(1));
            std::size_t shared = 0;
            for (const auto& w : fact) shared += said.count(w);
            // The Python agent's rule: at least two of the fact's words (one, for a one-word fact),
            // and three quarters of them.
            if (shared >= std::min<std::size_t>(2, fact.size()) && shared * 4 >= fact.size() * 3) {
                ids.push_back(all.columnInt64(0));
            }
        }
        for (const std::int64_t id : ids) {
            db_->prepare("DELETE FROM conversations_fts WHERE rowid = ?").bindAll(id).execute();
            db_->prepare("DELETE FROM conversations WHERE id = ?").bindAll(id).execute();
        }
        txn.commit();
    }
    if (!ids.empty()) scrubLocked();
    return ids.size();
}

std::size_t ConversationStore::eraseAllLocked() {
    db_->execute("DELETE FROM conversations_fts");
    db_->execute("DELETE FROM conversations");
    return static_cast<std::size_t>(db_->changes());
}

std::size_t ConversationStore::eraseAll() {
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction txn(*db_, Transaction::Behavior::Immediate);
    const std::size_t removed = eraseAllLocked();
    txn.commit();
    scrubLocked();
    return removed;
}

void ConversationStore::registerTools(ToolRegistry& registry) {
    ToolInfo search;
    search.name = "search_past_conversations";
    search.description =
        "Search what was said earlier, in this chat or older ones: turns that have dropped out of view are kept "
        "here. Use query for keywords, days for a time range, time_from/time_to for dates (UTC), or a mix.";
    search.parameters = {
        {"query", ToolParamType::STRING, false, "Keywords to look for."},
        {"days", ToolParamType::INTEGER, false, "Only the last this many days (1 to 365)."},
        {"limit", ToolParamType::INTEGER, false, "Most messages to return (default 10, max 50)."},
        {"time_from", ToolParamType::STRING, false, "Earliest date or date-time, e.g. 2026-11-01."},
        {"time_to", ToolParamType::STRING, false, "Latest date or date-time, e.g. 2026-11-28T18:00."},
    };
    search.policy = ToolPolicy::ALLOW;
    search.callback = [this](const json& a) -> json {
        const auto text = [&a](const char* key) {
            return a.contains(key) && a[key].is_string() ? a[key].get<std::string>() : std::string();
        };
        const auto number = [&a](const char* key, long long fallback) {
            return a.contains(key) && a[key].is_number() ? a[key].get<long long>() : fallback;
        };
        const std::string query = text("query");
        const long long days = number("days", 0);
        const std::string fromText = text("time_from"), toText = text("time_to");
        if (wordsOf(query).empty() && days <= 0 && fromText.empty() && toText.empty()) {
            const std::string why = "Provide query (keywords), days (time range), or time_from/time_to.";
            return {{"status", "error"}, {"error", why}, {"message", why}};
        }
        std::string since = normalizeBound(fromText, false), until = normalizeBound(toText, true);
        for (const auto& [given, read, name] :
             {std::tuple{fromText, since, "time_from"}, std::tuple{toText, until, "time_to"}}) {
            if (!given.empty() && read.empty()) {
                const std::string why = std::string("Invalid '") + name + "': expected a date such as 2026-11-28 or "
                                        "2026-11-28T18:00, got '" + given + "'.";
                return {{"status", "error"}, {"error", why}, {"message", why}};
            }
        }
        if (days > 0) since = std::max(since, daysAgo(static_cast<int>(std::clamp<long long>(days, 1, 365))));
        const int limit = static_cast<int>(std::clamp<long long>(number("limit", 10), 1, 50));
        const std::vector<ConversationTurn> found =
            wordsOf(query).empty() ? this->recent(limit, since, until) : this->search(query, limit, since, until);
        if (!found.empty()) {
            json results = json::array();
            for (const auto& t : found) results.push_back(turnJson(t));
            return {{"status", "found"}, {"count", found.size()}, {"results", std::move(results)}};
        }
        const std::size_t kept = this->count();
        return {{"status", "empty"},
                {"count", 0},
                {"results", json::array()},
                {"past_conversation_turns", kept},
                {"message", kept == 0 ? "No past conversations are stored yet, so no search can find one."
                                      : "No stored conversation matched. " + std::to_string(kept) +
                                            " messages from earlier turns are stored."}};
    };
    registry.registerTool(std::move(search));
}

} // namespace gaia
