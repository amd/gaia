// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A terminal session kept on disk, in the files the Python agent keeps
// (gaiapy/session_index.py and gaia.agents.base.history.SessionHistory), so a
// host lists and reopens a session whichever program ran it:
//   <id>.sqlite3  what the model replays: one row a turn, its messages as JSON
//   <id>.json     title, kind, status, timestamps and the owning pid
//   <id>.jsonl    one line per finished turn, for the host to redraw
//   <id>.lock     held while the session is open
// The layout is pinned by tests/fixtures/stdio/gaia_stdio_wire.json.

#pragma once

#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/database.h"
#include "gaia/types.h"

namespace gaia {

/// The session is open in another window: its lock is held.
struct SessionOpenElsewhere : std::runtime_error {
    using std::runtime_error::runtime_error;
};

/// The first non-blank line of `query`, at most 80 characters.
std::string sessionTitle(const std::string& query);

/// One message from the OpenAI-style JSON a turn is saved as.
Message messageFromJson(const json& j);

/// Removes the oldest whole turns until what is left is about `maxTokens` tokens (a third of
/// its bytes, more than any tokenizer makes of it). The newest turn always stays. Returns how
/// many turns were removed.
std::size_t dropOldestTurnsToFit(std::vector<Message>& messages, std::size_t maxTokens);

/// `<id>.sqlite3`: the turns the model replays when a session is reopened.
class SessionHistoryFile {
public:
    explicit SessionHistoryFile(const std::string& path);

    /// Every saved turn's messages, oldest first.
    std::vector<Message> load();
    /// Saves one finished turn.
    void record(const std::vector<Message>& turn);
    /// `/clear`: nothing of the conversation is kept.
    void clear();

private:
    std::unique_ptr<Database> db_;
    std::mutex mutex_;
};

/// `<id>.json` and `<id>.jsonl`, written only when the host asks for a listed session.
class SessionIndex {
public:
    /// Claims the session beside `historyPath` (`<hex id>.sqlite3`). Throws
    /// std::invalid_argument for a bad id or kind, SessionOpenElsewhere when
    /// another window holds it.
    SessionIndex(const std::string& historyPath, const std::string& kind);
    ~SessionIndex();
    SessionIndex(const SessionIndex&) = delete;
    SessionIndex& operator=(const SessionIndex&) = delete;

    const std::string& sessionId() const { return id_; }
    json meta() const;

    /// A real question is about to run.
    void turnStarted(const std::string& query);
    /// One event the turn is about to write: its state is read off it.
    void observe(const json& event);
    /// `/clear` emptied the conversation: so is its listing.
    void cleared();
    /// The process is exiting: the session is given up.
    void closed();

private:
    void save();
    void finish(const std::string& status, const json& outcome);

    std::string id_, metaPath_, transcriptPath_;
    mutable std::mutex mutex_;
    json meta_;
    std::string query_;
    bool inTurn_ = false;
#ifdef _WIN32
    void* lock_ = nullptr;
#else
    int lock_ = -1;
#endif
};

} // namespace gaia
