// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Per-turn skill hints: name the installed skills that clearly fit a request.
// A small local model often skims the skill list and loads nothing, so GAIA
// does the narrowing: the request is scored against each skill's description,
// and when one clearly fits the user's message gains one line naming it. The
// model still decides; nothing is loaded for it.
//
// A port of the Python agent's gaia.agents.base.skill_suggester, with its
// prompts, thresholds and wording. The scores are EmbeddingGemma's, so the
// thresholds hold only for that embedder
// (tests/fixtures/skills/skill_suggestion_cases.json is the calibration set).

#pragma once

#include <chrono>
#include <functional>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace gaia {

/// One skill as the suggester sees it.
struct SuggestableSkill {
    std::string description;
    std::vector<std::string> pairsWith;  // metadata.gaia.pairs_with, in the author's order
};

/// The embedder the thresholds were measured with.
extern const char* const kSkillHintEmbedder;

/// "What is RSS?", "How do mortgages work?": a lone question about a topic,
/// which a skill on that topic scores as high as a real request does.
bool asksAboutATopic(const std::string& query);

/// The line added to the user's message, or "" for no names.
std::string renderSkillSuggestion(const std::vector<std::string>& names);

class SkillSuggester {
public:
    /// Embeds texts; one vector per text, any length. Throws on failure.
    using Embed = std::function<std::vector<std::vector<float>>(const std::vector<std::string>&)>;

    explicit SkillSuggester(Embed embed);

    /// Names to suggest for `query`: clear matches, then their companions.
    /// Empty when nothing clearly fits, the request is blank or a question
    /// about a topic, or the embedder failed (then nothing is tried again for
    /// a minute). `loaded` skills count toward the best score and are never
    /// suggested.
    std::vector<std::string> suggest(const std::string& query, const std::map<std::string, SuggestableSkill>& skills,
                                     const std::set<std::string>& loaded = {});

    /// The cosine score of `query` against every skill. Throws what the embedder throws.
    std::map<std::string, double> scores(const std::string& query, const std::map<std::string, SuggestableSkill>& skills);

    double threshold = 0.37;           // inclusive floor for a suggestion
    double margin = 0.02;              // how far below the best a suggestion may sit
    double lead = 0.02;                // the best must lead every skill it does not pair with
    double companionThreshold = 0.40;  // a paired skill joins only at this score
    std::size_t topK = 3;
    /// Told why hints paused, each time the embedder fails.
    std::function<void(const std::string&)> onFailure;

private:
    Embed embed_;
    std::mutex mutex_;
    std::map<std::pair<std::string, std::string>, std::vector<float>> cache_;  // (name, text) -> vector
    std::chrono::steady_clock::time_point pausedUntil_{};
};

} // namespace gaia
