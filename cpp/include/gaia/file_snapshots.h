// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Copies of the files a turn changes, so the turn can be undone. The format is the
// Python agent's (gaia.agents.base.file_snapshots): <gaia_home>/snapshots/<session>/<turn>/
// holds manifest.json and blobs/, and the Agent UI's undo reads and restores it.
//
// While a turn is recorded (RecordingScope), every tool that writes, creates or deletes a
// file calls beforeChange() first; the first call for a path copies it, or notes that it
// did not exist. Work that can't be accounted for (a shell command that may write) is
// noted with noteUntracked(), and the turn's undo is then reported as incomplete.

#pragma once

#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/export.h"

namespace gaia {

/// A copy could not be taken or saved. The caller must not make the change.
class GAIA_API SnapshotError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

/// Records the prior state of every file one turn changes.
class GAIA_API TurnRecorder {
public:
    /// Throws SnapshotError for an id that is not 1-128 of [A-Za-z0-9_.-].
    TurnRecorder(const std::string& sessionId, const std::string& turnId, const std::string& root);

    /// <gaia_home>/snapshots. Throws SnapshotError when no GAIA home can be found.
    static std::string defaultRoot();

    /// Copy `path` as it is now, unless this turn already did. Throws SnapshotError.
    void capture(const std::string& path, const std::string& tool);

    /// Note work done without a copy. Unless `mayWrite` is false, undo is marked incomplete.
    void noteUntracked(const std::string& kind, const std::string& detail,
                       const std::vector<std::string>& paths = {}, bool mayWrite = true);

    /// Save the state the turn left each file in. A turn that changed nothing leaves no
    /// folder. Throws SnapshotError; a call after one that succeeded does nothing.
    void finish();

    /// A folder a tool in another process copies files into before changing them
    /// (the Python tool host); adopt() takes its records.
    std::string stagingDirectory() const;

    /// Add what another process recorded: {"files": [{path, tool, existed, staged?,
    /// before_sha256?, before_size?, mode?, created_dirs?}], "untracked": [...]}. A path
    /// this turn already holds keeps its first copy. Throws SnapshotError.
    void adopt(const nlohmann::json& record);

    bool hasChanges() const;
    std::string directory() const { return dir_; }

private:
    void saveLocked();
    void noteLateLocked(const std::string& kind, const std::string& detail);
    bool hasChangesLocked() const;

    mutable std::mutex mu_;
    std::string dir_;
    nlohmann::json manifest_;
    std::vector<std::string> keys_;  // normalized paths already captured
    bool closed_ = false;
    bool finished_ = false;
};

/// Makes `recorder` the turn this thread's tools record into, until it goes out of scope.
class GAIA_API RecordingScope {
public:
    explicit RecordingScope(TurnRecorder& recorder);
    ~RecordingScope();
    RecordingScope(const RecordingScope&) = delete;
    RecordingScope& operator=(const RecordingScope&) = delete;

private:
    TurnRecorder* previous_;
};

/// Call before writing, replacing, creating or deleting `path`. Does nothing outside a
/// recorded turn; inside one, throws SnapshotError when the copy can't be saved.
GAIA_API void beforeChange(const std::string& path, const std::string& tool);

/// Note work in the current turn that kept no copy. Does nothing outside a recorded turn.
GAIA_API void noteUntracked(const std::string& kind, const std::string& detail,
                            const std::vector<std::string>& paths = {}, bool mayWrite = true);

/// Whether this thread is recording a turn.
GAIA_API bool recordingTurn();

/// The turn this thread records, or nullptr; a thread the turn starts records into it too.
GAIA_API TurnRecorder* activeRecorder();

/// The recording turn's staging folder, or "" when this thread records none.
GAIA_API std::string undoStagingDirectory();

/// Add another process's records to the recording turn; nothing when none is recorded.
GAIA_API void adoptUndoRecord(const nlohmann::json& record);

}  // namespace gaia
