// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <memory>
#include <string>

namespace gaia {

struct AgentConfig;
class Workspace;

// The selected model and the folder can change between requests. Retain
// one bounded snapshot of guidance per chat while both remain eligible.
class ProjectContext {
public:
    ProjectContext();
    bool refresh(const AgentConfig& model, const std::string& cwd, const std::shared_ptr<Workspace>& workspace,
                 bool mayRead);
    const std::string& prompt() const { return prompt_; }
    bool allowsIndex() const { return setting_ != "off" && !folder_.empty(); }
    bool listSkills() const { return limit_ > 0; }
    const std::string& folder() const { return folder_; }

private:
    std::string setting_;
    std::string folder_;
    std::string prompt_;
    size_t limit_ = 0;
};

}  // namespace gaia
