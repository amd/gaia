// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Naming the installed skills that fit a request, at the start of a turn.
//
// The skill catalog lists every installed skill. A small local model often skims a long
// list and loads nothing. This scores the request against each skill's description with
// an embedding model and, when one clearly fits, the turn gains one line naming it. It
// suggests; the model decides. A host may ask for the clearest matches to be loaded
// before the turn (auto-load), which is off unless asked for.
//
// A port of gaiapy's skill_suggester.py: the same floors, leads and wording. The scores
// are specific to the embedding model the floors were chosen on (EmbeddingGemma).

#pragma once

#include <chrono>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "gaia/document_index.h"
#include "gaia/export.h"
#include "gaia/skill.h"

namespace gaia {

/// One turn's matches: skills to load before the turn, and skills to suggest.
struct GAIA_API SkillMatches {
    std::vector<std::string> autoLoad;
    std::vector<std::string> suggest;
};

/// The floors and leads a SkillSuggester works to.
struct GAIA_API SkillSuggesterOptions {
    /// Lowest score a skill is suggested at.
    double threshold = 0.37;
    /// How far below the best score a suggestion may sit.
    double margin = 0.02;
    /// How far the best match must lead every skill it does not pair with.
    double lead = 0.02;
    /// Most skills suggested by score; companions come on top.
    size_t topK = 3;
    /// Lowest score a paired skill joins the line at.
    double companionThreshold = 0.40;
    /// Lowest score a skill is loaded before the turn at. Unset = never.
    std::optional<double> autoloadThreshold;
    /// How far an auto-load must lead every skill it does not pair with.
    double autoloadMargin = 0.03;
    /// Most skills auto-loaded on one turn.
    size_t maxAutoloads = 2;
};

class GAIA_API SkillSuggester {
public:
    using Options = SkillSuggesterOptions;

    static constexpr double kDefaultAutoloadThreshold = 0.40;
    /// Paired skills named on one catalog line, and added to one suggestion.
    static constexpr size_t kPairsShown = 3;
    /// The request is cut to this many characters before it is embedded.
    static constexpr size_t kQueryChars = 4000;
    /// Seconds without suggestions after the embedding model failed.
    static constexpr int kRetryCooldownSeconds = 60;
    /// EmbeddingGemma's prompts for a document with no title and a text to classify.
    static constexpr const char* kDocPrompt = "title: none | text: ";
    static constexpr const char* kQueryPrompt = "task: classification | query: ";

    /// Throws std::invalid_argument when options.topK is 0.
    explicit SkillSuggester(EmbedFunction embed, Options options = {});

    /// True for a lone question about what something is or how it works ("What is RSS?"),
    /// which a skill on that topic scores as high as a real request does.
    static bool asksAboutATopic(const std::string& query);

    /// The text embedded for a skill: the first line of its description, else its name.
    static std::string matchText(const Skill& skill);

    /// The skills that pair with `name`: those its `pairs_with` lists, in that order, then
    /// the skills that list it, sorted. Only names in `skills` count.
    static std::vector<std::string> companions(const std::map<std::string, Skill>& skills, const std::string& name);

    /// The turn-context line naming `names`, or "". With `afterAutoload` the best match is
    /// already loaded, so every name is only an offer.
    static std::string renderSuggestion(const std::vector<std::string>& names, bool afterAutoload = false);
    /// The turn-context line naming skills loaded for this request, or "".
    static std::string renderAutoloaded(const std::vector<std::string>& names);

    /// The score of `query` against every skill in `skills`. Throws what the embedder throws.
    std::map<std::string, double> scores(const std::string& query, const std::map<std::string, Skill>& skills);

    /// Names to suggest: clear matches, then the skills they pair with. Never a name in
    /// `loaded`. Empty when nothing fits, or the embedding model failed (see lastFailure()).
    std::vector<std::string> suggest(const std::string& query, const std::map<std::string, Skill>& skills,
                                     const std::set<std::string>& loaded = {});

    /// What suggest() returns, split into skills to load before the turn and the rest.
    SkillMatches select(const std::string& query, const std::map<std::string, Skill>& skills,
                        const std::set<std::string>& loaded = {});

    /// True while a failed embedding call has suggestions paused.
    bool coolingDown() const;
    /// Why the last embedding call failed. Cleared by takeFailure().
    std::string takeFailure();

    const Options& options() const { return options_; }

private:
    std::pair<std::vector<std::string>, std::map<std::string, double>> match(
        const std::string& query, const std::map<std::string, Skill>& skills, const std::set<std::string>& loaded);
    std::vector<std::string> autoLoads(const std::vector<std::string>& matched,
                                       const std::map<std::string, double>& scored,
                                       const std::map<std::string, Skill>& skills) const;

    EmbedFunction embed_;
    Options options_;
    /// (name, embedded text) -> unit vector. The text only changes when a skill is edited.
    std::map<std::pair<std::string, std::string>, std::vector<float>> cache_;
    std::chrono::steady_clock::time_point disabledUntil_{};
    std::string failure_;
};

}  // namespace gaia
