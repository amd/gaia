// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The record of the files one turn changes, so the turn can be undone.
//
// Written in the format of the Python agent's file_snapshots module
// (<GAIA home>/snapshots/<session>/<turn>/manifest.json, with the copies under
// blobs/), because the Agent UI's own backend lists, diffs and restores turns
// straight from those files: this program only has to record them.

#pragma once

#include <map>
#include <mutex>
#include <string>
#include <vector>

#include "gaia/types.h"

namespace gaia {

class TurnRecorder {
public:
    /// A turn's end state is copied only up to this size; a larger file keeps its checksum.
    static constexpr std::uintmax_t kMaxAfterCopyBytes = 8 * 1024 * 1024;

    /// <GAIA home>/snapshots. Throws std::runtime_error when no home is set.
    static std::string defaultRoot();

    /// Throws std::invalid_argument for an id that isn't 1-128 of [A-Za-z0-9_.-].
    TurnRecorder(std::string sessionId, std::string turnId, std::string root = defaultRoot());

    /// Save the file at `path` as it is now, or note that it doesn't exist yet. The first call for a
    /// path in a turn does the work; later ones do nothing. Throws std::runtime_error, saying the
    /// file was left unchanged, when the copy can't be made: the caller must then not change it.
    void beforeChange(const std::string& path, const std::string& tool);

    /// Work that may have changed files this record can't list: a shell command, a script.
    /// The turn is then shown as "undo may be incomplete".
    void noteUntracked(const std::string& kind, const std::string& detail);

    /// Save the state the turn left each file in. A turn that changed nothing leaves no record.
    /// Throws std::runtime_error when the record can't be completed.
    void finish();

    /// A file was captured, or untracked work was noted.
    bool hasChanges() const;

    /// The turn's folder: <root>/<session>/<turn>.
    const std::string& directory() const { return dir_; }

private:
    void save();

    std::string dir_;
    mutable std::mutex mutex_;
    json manifest_;
    std::map<std::string, std::size_t> index_;  // file key -> position in manifest_["files"]
    bool closed_ = false;
};

} // namespace gaia
