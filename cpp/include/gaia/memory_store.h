// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// MemoryStore: facts, preferences, reminders and past conversations the agent
// keeps across sessions — the native side of the Python agent's remember /
// recall / update_memory / forget / forget_everything /
// search_past_conversations tools.
//
// It reads and writes the Python agent's own database (memory.db, found as the
// Python store finds it), so both agents share one memory. The Python store
// owns the schema version; this one only creates the tables it uses, in the
// Python store's exact shape, when they are missing.

#pragma once

#include <chrono>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include "gaia/database.h"
#include "gaia/export.h"
#include "gaia/skill_overlay.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

struct GAIA_API MemoryEntry {
    std::string id;
    std::string category;  // fact | preference | error | skill | note | reminder | profile | system | permission
    std::string content;
    std::string domain;
    std::string entity;
    std::string context;   // "global" unless the Python agent scoped it
    std::string source;    // tool, user, discovery, ...: who saved it
    std::string dueAt;     // "" when it has no due date
    bool sensitive = false;
    std::string createdAt;
    std::string updatedAt;
};

/// Rows one clearAll() deleted from each table, as Python's clear_all returns.
struct GAIA_API MemoryClearCounts {
    std::int64_t knowledge = 0;
    std::int64_t toolHistory = 0;
    std::int64_t conversations = 0;
};

/// One stored conversation turn.
struct GAIA_API ConversationTurn {
    std::int64_t id = 0;
    std::string sessionId;
    std::string role;  // user | assistant
    std::string content;
    std::string timestamp;
};

class GAIA_API MemoryStore {
public:
    /// The shared database path: GAIA_MEMORY_DB, else $GAIA_HOME/memory.db, else ~/.gaia/memory.db.
    static std::string defaultPath();

    /// Opens (creating) the store. ":memory:" gives a throwaway one. Facts a
    /// gaiacpp before the shared store kept in memory-cpp.db beside it are
    /// copied in once, minus any with a credential in domain or entity.
    explicit MemoryStore(const std::string& path = defaultPath());

    /// The categories a chat may write; the profile categories are the user's own, from Memory.
    static const std::vector<std::string>& categories();

    /// Why `content` must not be stored (credential-shaped), or "".
    static std::string refusalFor(const std::string& content);

    /// Whether a chat's step must not quote `content`. Wider than refusalFor: also a link that carries a
    /// login or key, which may be saved and recalled.
    static bool holdsCredential(const std::string& content);

    /// Stores a fact and returns its id. Throws std::invalid_argument for an
    /// unknown category, empty content, a credential-shaped content, domain or entity, content
    /// carrying model tool-call markup, or a due date that is not an ISO 8601 date.
    /// With `correction` set (the user's message corrects a stored fact), the live entries
    /// about the same subject that the new fact overlaps most are retired in the same
    /// transaction: `superseded_by` points at the new id, so recall, listings and the prompt
    /// skip them while forget still reaches them. `replaced` receives the retired entries.
    std::string remember(const std::string& content, const std::string& category = "fact",
                         const std::string& domain = "", const std::string& entity = "",
                         bool sensitive = false, const std::string& dueAt = "", bool correction = false,
                         std::vector<MemoryEntry>* replaced = nullptr);

    /// Whether the chat's remember call would refresh a private entry. Does not count as a recall.
    bool repeatsPrivateFact(const std::string& content, const std::string& category);

    /// Keyword search when `query` is set, else the newest entries; filters optional.
    /// When `countAsUse` is true, each returned row bumps use_count, confidence (+0.02,
    /// max 1.0) and last_used, matching Python's MemoryStore.recall(count_as_use=True).
    std::vector<MemoryEntry> recall(const std::string& query = "", const std::string& category = "",
                                    int limit = 10, bool includeSensitive = false,
                                    bool countAsUse = false);

    /// false when there is no such memory. Throws std::invalid_argument for a
    /// credential, model tool-call markup, or a memory the user set up under Memory › Profile setup.
    bool update(const std::string& id, const std::string& content);
    /// Opaque comparisons for tools in this turn, keyed by the exact deletion.
    /// Cleared at turn end. Never sent to the model or written to the database.
    struct TurnProvider;
    using TurnProviders = std::map<std::int64_t, std::shared_ptr<const TurnProvider>>;

    /// The memory as it was before it was deleted; nullopt when there is no such memory.
    /// Supply the chat that ran the tool, or leave it empty for a deletion outside a chat.
    std::optional<MemoryEntry> forget(const std::string& id, const std::string& sessionId = {},
                                      TurnProviders* providers = nullptr, const std::string& request = {});
    /// Erases all of memory as Python's clear_all does: every knowledge row
    /// (sensitive and profile included), tool history and conversations, the
    /// forgotten list, staged skill deltas and synthesis goals; approved
    /// lessons stay. Bumps the erase counter, then vacuums and truncates the
    /// WAL so nothing deleted reads back from disk. Throws std::runtime_error
    /// when that scrub cannot finish after the rows already went.
    MemoryClearCounts clearAll();
    size_t count();

    /// Keeps one turn of a chat for search_past_conversations. Empty text, and
    /// a chat the user has deleted, keep nothing. Chat deletion matches both messages by end time.
    /// Only the forget filter needs the time the request began.
    void storeTurn(const std::string& sessionId, const std::string& role, const std::string& content,
                   std::chrono::system_clock::time_point endedAt = std::chrono::system_clock::now(),
                   std::optional<std::chrono::system_clock::time_point> askedAt = std::nullopt);

    /// Records one non-memory tool call in the shared `tool_history` table for
    /// Memory › Advanced stats. Skips deleted sessions and drops writes if all
    /// memory was erased since `eraseCount`.
    void logToolCall(const std::string& sessionId, const std::string& toolName, const json& args,
                     const std::string& resultSummary, bool success, bool executed = true,
                     const std::string& error = "", std::optional<int> durationMs = std::nullopt,
                     std::optional<std::int64_t> eraseCount = std::nullopt);

    /// Highest deletion id at the start of a turn, or zero if none.
    std::int64_t latestForgetId();

    /// Keep forgotten facts out of the model's copy of earlier messages, including tool calls
    /// and their replies. Does not change the stored chat, message positions or call IDs.
    // When present, askedAt[i] dates the request that produced history[i], including in a private chat.
    // Only the current request can retain unrelated instructions from a matching message.
    // A later tool may see an already-redacted request. Use only names confirmed during this turn.
    void filterForgottenHistory(const std::string& sessionId, std::vector<Message>& history,
                                const std::vector<std::string>& askedAt = {}, std::int64_t afterForgetId = 0,
                                std::optional<size_t> currentRequest = std::nullopt,
                                const TurnProviders& providers = {});

    /// Turns matching every word of `query` (else any word), newest-first
    /// when there is no query; `days` and the ISO bounds narrow by time. Turns that repeat
    /// something the user has since forgotten are left out, unless the user told GAIA again;
    /// `forgottenHidden` counts those matches. Ordinary searches also
    /// leave out turns that repeat a saved private fact.
    std::vector<ConversationTurn> searchConversations(const std::string& query, int days, int limit,
                                                      const std::string& timeFrom = "",
                                                      const std::string& timeTo = "",
                                                      size_t* forgottenHidden = nullptr);

    // ---- learned skill changes: the skill_deltas table, shared with the Python agent ----

    /// Stores `delta` staged (inert until approveDelta) and returns its new id.
    /// With `eraseCount` (eraseCount() as read when the work behind the delta
    /// began), nothing is stored and "" comes back if memory was erased since.
    /// Throws std::invalid_argument when it names no skill, scope or section.
    std::string putDelta(const SkillDelta& delta, const std::string& baseRoot = "",
                         const std::string& baseVersion = "",
                         std::optional<std::int64_t> eraseCount = std::nullopt);

    /// How many times the user has erased all of memory.
    std::int64_t eraseCount();
    /// Whether the user deleted this chat.
    bool sessionDeleted(const std::string& sessionId);

    /// Rows oldest first, the order they resolve in. Empty filters match everything.
    std::vector<SkillDelta> searchDeltas(const std::string& baseName, const std::vector<std::string>& scopes,
                                         const std::string& status = "", bool includeSuperseded = false);

    std::optional<SkillDelta> findDelta(const std::string& id);

    /// staged -> active, retiring the active rows in `revises` in its favour (they are
    /// kept). All or nothing. false when the row is not a live staged one.
    bool approveDelta(const std::string& id, const std::vector<std::string>& revises = {});
    /// Removes a row that was never approved, text and all. false when `id` is not a staged row.
    bool deleteStagedDelta(const std::string& id);
    /// Stops a row applying without a replacement; the row is kept. false when nothing changed.
    bool archiveDelta(const std::string& id);

    /// A short block of what the user told GAIA about themselves, for the system prompt ("" when none); one line per entry.
    /// An entry that looks like a credential is replaced by a notice.
    std::string promptBlock(int limit = 10);
    /// Keep saved facts, but advertise only retrieval tools available in this run.
    std::string promptBlock(int limit, bool canRecall, bool canSearchChats);

    /// remember, recall, update_memory, forget, forget_everything,
    /// search_past_conversations. update_memory, forget and forget_everything ask first,
    /// unless `userText` (the user's own message this turn) asked for them.
    /// As the Python agent's tools do, remember and update_memory refuse a secret `userText`
    /// states, a detail it said to leave out, model tool-call markup, and text that restates
    /// `material` (what this session's tools returned) when `userText` asked to keep nothing;
    /// recall lists entries marked sensitive only when `userText` asks for them, and shows a
    /// notice in place of an entry that looks like a credential. Without `userText` nothing
    /// sensitive is listed. When `writesAllowed` returns false (e.g. a private chat), `recall`
    /// still reads memories without incrementing their retrieval counters. Resolve
    /// `sessionId` at tool invocation, since the active chat may have changed.
    void registerTools(ToolRegistry& registry, std::function<std::string()> userText = {},
                       std::function<std::string()> material = {},
                       std::function<bool()> writesAllowed = {},
                       std::function<std::string()> sessionId = {}, TurnProviders* providers = nullptr);

    /// Whether the user's message asks to keep something ("remember that...", "note this down").
    static bool asksToStore(const std::string& userText);
    /// Whether `fact` restates `material` rather than what the user said: two or more of its
    /// words come only from the material, and they outnumber the user's own two to one. The
    /// words of `prior` (the memory an update replaces) count on neither side.
    static bool copiedFromMaterial(const std::string& fact, const std::string& userText,
                                   const std::string& material, const std::string& prior = "");

    /// Whether the user's message asks for memories marked sensitive, by that name or to forget one.
    static bool asksForSensitive(const std::string& userText);
    /// Gate tier for sensitive rows: 2 explicit (sensitive words or a forget
    /// ask, opens every recall path), 1 owner (a direct question about their
    /// own fact, opens query recall only), 0 none.
    static int asksForSensitiveTier(const std::string& userText);
    /// Whether saving `fact` would keep a detail `userText` said to leave out ("...leave it out").
    static bool userDeclined(const std::string& fact, const std::string& userText);
    /// Why `content` may not be stored when it carries a model's chat-template tokens outside
    /// code ("<|tool_call>"), or "". `unrunToolCalls` gets how many tool calls sit inside it.
    static std::string modelMarkupRefusal(const std::string& content, int* unrunToolCalls = nullptr);
    /// "" when a chat may file a memory under `label`; else the sentence remember answers with
    /// after saving it as a fact instead (an unknown label, or a profile category).
    static std::string chatCategoryNote(const std::string& label);

    /// Whether a call is to one of the tools registerTools() adds, in any letter case, or is a
    /// call_tool call that names one. Its arguments and result hold the user's memories, so no
    /// log keeps them.
    static bool isMemoryCall(const std::string& tool, const json& args);

    /// Whether the user's message asks to forget something ("forget my old address").
    static bool asksToForget(const std::string& userText);
    /// Whether the user's message asks to wipe all of memory ("forget everything about me",
    /// "delete all my data"), not one fact: the test that also waives its approval card.
    static bool asksToForgetEverything(const std::string& userText);
    /// Whether the user's message asks to change something or states that it changed.
    static bool asksToChangeMemory(const std::string& userText);

    /// `iso` as the Python store writes a due date: with a time and the local
    /// offset. Throws std::invalid_argument when it is not an ISO 8601 date.
    static std::string normalizeDueAt(const std::string& iso);

private:
    std::vector<ConversationTurn> searchConversationsFor(const std::string& userText, const std::string& query,
                                                        int days, int limit, const std::string& timeFrom,
                                                        const std::string& timeTo, size_t* forgottenHidden,
                                                        size_t& sensitiveWithheld);
    void importOldStore(const std::string& path);
    size_t sensitiveCount(const std::string& category);
    size_t sensitiveCount(const std::string& query, const std::string& category);
    std::optional<MemoryEntry> entryById(const std::string& id);
    std::unique_ptr<Database> db_;
    std::mutex mutex_;
};

} // namespace gaia
