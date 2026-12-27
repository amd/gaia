// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <chrono>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include <gaia/skill_library.h>
#include <gaia/types.h>

namespace gaia {

class LemonadeClient;

// Launch setting shared by the native agent and sidecar capabilities.
bool fastModeEnabled();

struct SkillMatchSettings {
    bool fast = false;
    bool discovery = true;
    bool enabled = true;
    bool dynamic = true;
    bool dynamicRequested = false;
    double bodyFloor = 0.20;
    bool requested = false;
    bool autoload = false;
    double floor = 0.37;
    double loadFloor = 0.40;
    double lead = 0.03;
    static SkillMatchSettings read();
};

struct SkillMatches {
    std::vector<std::string> suggested;
    std::vector<std::string> load;
};

/// Select only a local embedding recipe. An ambiguous alias or a model
/// advertised by a cloud provider must never receive the user's message.
std::string localEmbeddingModel(LemonadeClient& client, const std::string& url,
                                const std::string& model);

/// Only catalogue descriptions are cached as vectors.
class SkillSuggester {
public:
    static bool topicQuestion(const std::string& text);
    static SkillMatches select(const SkillMatchSettings& settings,
                               const std::map<std::string, Skill>& skills,
                               const std::map<std::string, double>& scores,
                               const std::set<std::string>& active, int window);

    /// Returns the optional note for the current turn. A missing or unhealthy
    /// embedder leaves the ordinary catalogue and loaded bodies intact, with a bounded retry.
    /// Only roleBodies may be omitted. Prior user context never affects automatic loads.
    std::string match(const std::string& request, SkillLibrary& library, const AgentConfig& cfg,
                      const std::string& model, bool fullAccess, bool memoryAvailable,
                      const std::function<bool()>& cancelled,
                      const std::set<std::string>& roleBodies = {}, const std::string& previous = {});

    // Consume the previous eligible request once, even on a private or skipped turn.
    std::string takePrevious(const std::vector<Message>& history);
    void warnInactive(const std::string& why);
    const SkillMatchSettings settings = SkillMatchSettings::read();

private:
    std::string url_, model_;
    std::string previousRequest_;
    std::map<std::string, std::vector<float>> descriptions_;
    std::chrono::steady_clock::time_point retryAfter_{};
    bool warnedInactive_ = false;
};

}  // namespace gaia
