// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/types.h>

#include <map>
#include <set>
#include <string>
#include <vector>

namespace gaia {
class DocumentIndex;

namespace document_history {

std::vector<std::string> passagesSeen(const std::vector<Message>& history, const std::string& file);

struct Changes {
    Changes(const std::string& folder, const std::set<std::string>& detached,
            const std::set<std::string>& unreadable, const std::set<std::string>& refreshed);
    std::string key(const std::string& file) const;
    bool affects(const std::string& file) const;

    std::string base;
    std::set<std::string> gone, lost, changed;
};

/// The UI replays the original transcript, including invalidated results.
/// Remember only fingerprints for sources still present in the replay.
struct Replay {
    std::map<size_t, std::set<size_t>> removed;
};

/// Remove stale tool output without deleting unrelated results or breaking call/result pairs.
bool prune(std::vector<Message>& history, const DocumentIndex* docs, const Changes& changes,
           const std::set<int>& invalidOutputs, Replay* replay = nullptr);

}  // namespace document_history
}  // namespace gaia
