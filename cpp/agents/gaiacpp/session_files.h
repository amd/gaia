// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A stdio session kept on disk (--history-file) and listed for a host (--session-kind).
// The files are the ones the Python agent writes, so a session made by either opens in the other:
//   <id>.sqlite3  the transcript the model replays: one row of messages a turn
//   <id>.json     title, kind, status, timestamps and pid, replaced whole on every change
//   <id>.jsonl    one line a finished turn, for the host to redraw
//   <id>.lock     held while the session is open in a process

#pragma once

#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include <gaia/database.h>
#include <gaia/types.h>

namespace gaia {

/// A message as a transcript row or an app's `turns` list holds it. Text parts of a
/// list content are joined; an image part is not kept. Throws on an unknown role.
Message messageFromJson(const json& m);

/// The conversation a session replays, in SQLite: `turns(id, messages, owner)`.
class SessionTranscript {
public:
    /// Opens or creates the file, readable by its owner only.
    explicit SessionTranscript(const std::string& path);

    /// Every turn that is not still running in another live process, oldest first.
    /// A row that is not a list of messages is an error naming the file.
    std::vector<std::vector<Message>> turns();

    /// Saves the question of the turn now starting, so it survives the process being ended.
    void begin(const std::vector<Message>& question);
    /// Saves a finished turn, in place of its begin() when there was one.
    void record(const std::vector<Message>& turn);
    /// Drops the begin() of a turn that ended with nothing to keep.
    void discardPending();
    /// Erases every turn (`/clear`).
    void clear();

    const std::string& path() const { return path_; }

private:
    std::string path_;
    Database db_;
    std::string owner_;
    long long pending_ = 0;
};

/// Another live process already holds this session.
class SessionOpenElsewhere : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// Keeps `<id>.json` and `<id>.jsonl` current for one session, and holds `<id>.lock`.
/// Reopening a session keeps its title, kind and creation time.
class SessionIndex {
public:
    /// `historyPath` must be named `<hex id>.sqlite3`. Throws std::invalid_argument for a
    /// bad name or kind, SessionOpenElsewhere when the lock is held, and
    /// std::runtime_error when an existing listing cannot be read.
    SessionIndex(const std::string& historyPath, const std::string& kind);
    ~SessionIndex();
    SessionIndex(const SessionIndex&) = delete;
    SessionIndex& operator=(const SessionIndex&) = delete;

    /// A real question is about to run.
    void turnStarted(const std::string& query);
    /// Follows the turn from one event about to be written.
    void observe(const json& event);
    /// `/clear` emptied the conversation, so its listing is emptied too.
    void cleared();
    /// The process is exiting: clears the pid and lets the lock go.
    void closed();

    json meta() const;
    const std::string& metaPath() const { return metaPath_; }

    /// The first non-blank line of `query`, cut to 80 characters.
    static std::string titleFrom(const std::string& query);
    /// Throws std::invalid_argument unless `kind` is a short lowercase word.
    static void checkKind(const std::string& kind);

private:
    void save(const json& changes, bool clearPid = false);
    void finish(const std::string& status, const json& outcome);
    void release();

    std::string sessionId_;
    std::string metaPath_;
    std::string transcriptPath_;
    mutable std::mutex mu_;
    json meta_;
    std::string query_;
    bool inTurn_ = false;
    struct Lock;
    std::unique_ptr<Lock> lock_;
};

}  // namespace gaia
