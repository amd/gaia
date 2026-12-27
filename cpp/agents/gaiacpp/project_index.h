// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <functional>
#include <memory>
#include <mutex>
#include <string>

#include <gaia/document_index.h>
#include <gaia/types.h>

namespace gaia {
class Workspace;

// One code index per chat. An explicit index supersedes a background
// build. Only the latter is tied to a trusted project and local endpoint.
class ProjectIndex {
public:
    enum class Trigger { Turn, Search, Inspect };
    struct View {
        std::shared_ptr<DocumentIndex> index;
        json background;
        std::vector<DocumentHit> query(const std::string& text, size_t k, const std::string& filter,
                                       const AgentConfig& cfg, const std::function<bool()>& cancelled) const;
    };

    ProjectIndex(EmbedFunction embed, const std::string& model, size_t maxFiles, size_t maxChunks,
                 std::function<bool()> privateChat);
    ~ProjectIndex();
    bool needed(Trigger trigger) const;
    View select(Trigger trigger, const std::string& trustedRoot, const AgentConfig& cfg,
                const std::shared_ptr<const Workspace>& scope);
    void cancelBackground();
    std::shared_ptr<DocumentIndex> manual();
    size_t clear();

private:
    struct Build;
    const bool eager_;
    const size_t maxFiles_, maxChunks_;
    const std::function<bool()> privateChat_;
    std::shared_ptr<DocumentIndex> manual_;
    mutable std::mutex mutex_;
    std::unique_ptr<Build> build_;
    bool cleared_ = false;
};

}  // namespace gaia
