// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
// ConversationStore: what was said in earlier turns and chats, kept so the
// agent can find it again after it has dropped out of the model's view. The
// native counterpart of the Python agent's conversation log and its
// search_past_conversations tool.
// It has its own database file (default $GAIA_HOME/conversations-cpp.db, else
// ~/.gaia/conversations-cpp.db), so an older gaiacpp that knows nothing of it
// still opens its memory.

#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "gaia/database.h"
#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

struct GAIA_API ConversationTurn {
    std::int64_t id = 0;
    std::string sessionId;
    std::string role;       // user | assistant
    std::string content;
    std::string timestamp;  // UTC, 2026-11-28T23:02:15Z
};

class GAIA_API ConversationStore {
public:
    /// Longest text kept for one message, in characters. Longer text is cut:
    /// a long generated answer would bloat the index without helping a search.
    static constexpr std::size_t kMaxTurnChars = 4000;

    /// The default database path for this user.
    static std::string defaultPath();

    /// Opens (creating) the store. ":memory:" gives a throwaway one.
    explicit ConversationStore(const std::string& path = defaultPath());

    /// Keeps one message of a turn and returns whether it was kept. Not kept:
    /// empty text, text that looks like a credential, and anything for a
    /// session that was deleted (a turn still finishing must not bring it back).
    bool storeTurn(const std::string& sessionId, const std::string& role, const std::string& content);

    /// Keyword search, best match first: every word first, then any word.
    /// `since` and `until` are UTC timestamps as stored ("" for no bound).
    std::vector<ConversationTurn> search(const std::string& query, int limit = 10, const std::string& since = "",
                                         const std::string& until = "");

    /// The newest messages first, inside the same optional bounds.
    std::vector<ConversationTurn> recent(int limit = 10, const std::string& since = "", const std::string& until = "");

    /// How many messages are kept, leaving out one session's ("" for all).
    std::size_t count(const std::string& exceptSession = "");

    /// Removes a session's messages and refuses later ones for it. Returns how many were removed.
    std::size_t deleteSession(const std::string& sessionId);

    /// Removes every message that repeats a fact the user asked to forget, so
    /// a search can't hand it back. Returns how many were removed.
    std::size_t forgetMentions(const std::string& forgottenFact);

    /// Removes everything. Returns how many messages were removed.
    std::size_t eraseAll();

    /// The file the app lists deleted chats in, one session id a line ("*" for
    /// everything), for a store at `dbPath`. The app may delete a chat while
    /// no agent is running, so the list is applied before every read or write.
    static std::string pendingDeletesPath(const std::string& dbPath);

    /// Applies and empties that list. Returns how many messages were removed.
    std::size_t applyPendingDeletes();

    /// A UTC timestamp `days` days before now, in the stored form.
    static std::string daysAgo(int days);

    /// A bound the model wrote (a date, or a date and time with or without a
    /// zone) in the stored form; `endOfDay` picks the last second of a bare date.
    /// "" when it isn't a date.
    static std::string normalizeBound(const std::string& text, bool endOfDay);

    /// search_past_conversations, with the Python agent's arguments and result fields.
    void registerTools(ToolRegistry& registry);

private:
    std::vector<ConversationTurn> select(const std::string& ftsQuery, int limit, const std::string& since,
                                         const std::string& until);

    std::size_t deleteSessionLocked(const std::string& sessionId);
    std::size_t eraseAllLocked();
    void scrubLocked();

    std::string pending_;  // "" for a throwaway store
    std::unique_ptr<Database> db_;
    std::mutex mutex_;
};

} // namespace gaia
