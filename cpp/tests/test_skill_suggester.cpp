// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <cmath>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include "gaia/skill.h"
#include "gaia/skill_suggester.h"

using gaia::Skill;
using gaia::SkillMatches;
using gaia::SkillSuggester;

namespace {

using Names = std::vector<std::string>;

Skill skillNamed(const std::string& name, const Names& pairs = {}) {
    Skill s;
    s.name = name;
    s.description = "Does the " + name + " job.";
    if (!pairs.empty()) s.gaia.extra["pairs_with"] = pairs;
    return s;
}

std::map<std::string, Skill> skillSet(const std::vector<Skill>& skills) {
    std::map<std::string, Skill> out;
    for (const Skill& s : skills) out[s.name] = s;
    return out;
}

// An embedder under which each named skill scores exactly what `scores` says against any
// request: the request lies on the first axis, and each skill leans towards it by its score.
struct FakeEmbedder {
    std::map<std::string, double> scores;
    Names order;
    int calls = 0;
    int descriptionsEmbedded = 0;
    bool fail = false;

    gaia::EmbedFunction function() {
        return [this](const std::vector<std::string>& texts) {
            ++calls;
            if (fail) throw std::runtime_error("the embedding model is not loaded");
            std::vector<std::vector<float>> out;
            for (const std::string& text : texts) {
                std::vector<float> v(order.size() + 1, 0.0f);
                bool isSkill = false;
                for (size_t i = 0; i < order.size(); ++i) {
                    if (text == std::string(SkillSuggester::kDocPrompt) + "Does the " + order[i] + " job.") {
                        const double s = scores.at(order[i]);
                        v[0] = static_cast<float>(s);
                        v[i + 1] = static_cast<float>(std::sqrt(1.0 - s * s));
                        isSkill = true;
                        ++descriptionsEmbedded;
                    }
                }
                // Twice the length: the suggester must not depend on unit vectors coming back.
                if (!isSkill) v[0] = 2.0f;
                out.push_back(v);
            }
            return out;
        };
    }
};

FakeEmbedder scoring(const std::map<std::string, double>& scores) {
    FakeEmbedder fake;
    fake.scores = scores;
    for (const auto& [name, _] : scores) fake.order.push_back(name);
    return fake;
}

SkillSuggester::Options autoloading() {
    SkillSuggester::Options options;
    options.autoloadThreshold = SkillSuggester::kDefaultAutoloadThreshold;
    return options;
}

const char* const kRequest = "Turn this recording into notes";

}  // namespace

TEST(SkillSuggesterTest, AQuestionAboutATopicIsNotARequest) {
    for (const char* text : {"What is RSS and how do RSS feeds work?",
                             "What is RSS and how do RSS feeds work? Answer in two sentences.",
                             "How do mortgages work?",
                             "What does O(n log n) mean?",
                             "Why do log files get rotated?",
                             "Explain how GitHub issue triage works",
                             "What's the difference between a mutex and a semaphore?",
                             "What is a pull request?",
                             "How does image generation with diffusion models work, conceptually?",
                             "What does a source watch mean in a newsroom?"}) {
        EXPECT_TRUE(SkillSuggester::asksAboutATopic(text)) << text;
    }
    auto fake = scoring({{"alpha", 0.585}, {"beta", 0.43}});
    SkillSuggester suggester(fake.function(), autoloading());
    const SkillMatches got = suggester.select("What is RSS?", skillSet({skillNamed("alpha"), skillNamed("beta")}));
    EXPECT_TRUE(got.autoLoad.empty());
    EXPECT_TRUE(got.suggest.empty());
    EXPECT_EQ(fake.calls, 0);
}

TEST(SkillSuggesterTest, ATaskPhrasedAsAQuestionIsStillARequest) {
    for (const char* text : {"Why did the server fall over? Here are the nginx and app logs",
                             "Why does load_config return None? Look at utils.py in my project",
                             "What's still open from our last few project meetings? The minutes are attached",
                             "What are the follow-ups from today's meeting notes?",
                             "What's the current state of fusion energy? I want sources",
                             "What's unread in my mailbox?",
                             "What does report.md say about pricing?",
                             "How do I make a chart of sales.csv?",
                             "Fetch the latest posts from my RSS feeds",
                             "What is in budget.xlsx?",
                             "Explain how this works. Then fix it.",
                             ""}) {
        EXPECT_FALSE(SkillSuggester::asksAboutATopic(text)) << text;
    }
    // A pasted document is not scanned: only its opening words are read.
    EXPECT_FALSE(SkillSuggester::asksAboutATopic("Explain how " + std::string(400000, 'a')));
    EXPECT_FALSE(SkillSuggester::asksAboutATopic(std::string(400000, 'b') + " What is RSS?"));
}

TEST(SkillSuggesterTest, OnlyAClearBestMatchIsSuggested) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta"), skillNamed("gamma")});
    {
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.30}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_EQ(suggester.suggest(kRequest, skills), Names{"alpha"});
    }
    {
        // Under the floor.
        auto fake = scoring({{"alpha", 0.36}, {"beta", 0.30}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_TRUE(suggester.suggest(kRequest, skills).empty());
    }
    {
        // The floor is inclusive.
        auto fake = scoring({{"alpha", 0.37}, {"beta", 0.30}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_EQ(suggester.suggest(kRequest, skills), Names{"alpha"});
    }
    {
        // Two unrelated skills scoring alike is a guess.
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.49}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_TRUE(suggester.suggest(kRequest, skills).empty());
    }
    {
        // Blank request: nothing is embedded.
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.30}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_TRUE(suggester.suggest("   ", skills).empty());
        EXPECT_EQ(fake.calls, 0);
    }
}

TEST(SkillSuggesterTest, PairedSkillsAreNotRivalsAndJoinTheLineWhenTheyFitToo) {
    // Only beta declares the pair: one side is enough.
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta", {"alpha", "not-installed"}), skillNamed("gamma")});
    EXPECT_EQ(SkillSuggester::companions(skills, "alpha"), Names{"beta"});
    EXPECT_EQ(SkillSuggester::companions(skills, "beta"), Names{"alpha"});
    EXPECT_TRUE(SkillSuggester::companions(skills, "gamma").empty());
    {
        // Within the margin of the best: both are clear matches.
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.49}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_EQ(suggester.suggest(kRequest, skills), (Names{"alpha", "beta"}));
    }
    {
        // Outside the margin but over the companion floor: named after its partner.
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.41}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_EQ(suggester.suggest(kRequest, skills), (Names{"alpha", "beta"}));
    }
    {
        // Under the companion floor: pairing alone adds nothing.
        auto fake = scoring({{"alpha", 0.50}, {"beta", 0.39}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function());
        EXPECT_EQ(suggester.suggest(kRequest, skills), Names{"alpha"});
    }
}

TEST(SkillSuggesterTest, ALoadedSkillIsNeverSuggestedButStillCountsAsTheBestMatch) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta"), skillNamed("gamma")});
    auto fake = scoring({{"alpha", 0.60}, {"beta", 0.45}, {"gamma", 0.10}});
    SkillSuggester suggester(fake.function());
    // alpha already covers the request, so the weaker beta is not dragged in.
    EXPECT_TRUE(suggester.suggest(kRequest, skills, {"alpha"}).empty());
}

TEST(SkillSuggesterTest, NothingLoadsBeforeTheTurnUnlessAskedFor) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta")});
    auto fake = scoring({{"alpha", 0.80}, {"beta", 0.10}});
    SkillSuggester suggester(fake.function());
    const SkillMatches got = suggester.select(kRequest, skills);
    EXPECT_TRUE(got.autoLoad.empty());
    EXPECT_EQ(got.suggest, Names{"alpha"});
}

TEST(SkillSuggesterTest, AnAutoLoadNeedsTheFloorAndAClearLead) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta"), skillNamed("gamma")});
    {
        // The floor is inclusive.
        auto fake = scoring({{"alpha", 0.40}, {"beta", 0.20}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function(), autoloading());
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_EQ(got.autoLoad, Names{"alpha"});
        EXPECT_TRUE(got.suggest.empty());
    }
    {
        auto fake = scoring({{"alpha", 0.39}, {"beta", 0.20}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function(), autoloading());
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_TRUE(got.autoLoad.empty());
        EXPECT_EQ(got.suggest, Names{"alpha"});
    }
    {
        // A lead of exactly the margin counts, whatever floating point makes of 0.58 - 0.55.
        auto fake = scoring({{"alpha", 0.58}, {"beta", 0.55}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function(), autoloading());
        EXPECT_EQ(suggester.select(kRequest, skills).autoLoad, Names{"alpha"});
    }
    {
        // A close runner-up means the model should choose.
        auto fake = scoring({{"alpha", 0.58}, {"beta", 0.555}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function(), autoloading());
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_TRUE(got.autoLoad.empty());
        EXPECT_EQ(got.suggest, Names{"alpha"});
    }
}

TEST(SkillSuggesterTest, APairedSkillLoadsOnlyWhenItLeadsTheRestItself) {
    const auto skills = skillSet({skillNamed("alpha", {"beta"}), skillNamed("beta"), skillNamed("gamma")});
    {
        auto fake = scoring({{"alpha", 0.60}, {"beta", 0.59}, {"gamma", 0.10}});
        SkillSuggester suggester(fake.function(), autoloading());
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_EQ(got.autoLoad, (Names{"alpha", "beta"}));
        EXPECT_TRUE(got.suggest.empty());
    }
    {
        // beta fits (over the companion floor) but does not lead gamma: it stays an offer.
        auto fake = scoring({{"alpha", 0.60}, {"beta", 0.42}, {"gamma", 0.41}});
        SkillSuggester suggester(fake.function(), autoloading());
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_EQ(got.autoLoad, Names{"alpha"});
        EXPECT_EQ(got.suggest, Names{"beta"});
    }
    {
        auto fake = scoring({{"alpha", 0.60}, {"beta", 0.59}, {"gamma", 0.10}});
        SkillSuggester::Options one = autoloading();
        one.maxAutoloads = 1;
        SkillSuggester suggester(fake.function(), one);
        const SkillMatches got = suggester.select(kRequest, skills);
        EXPECT_EQ(got.autoLoad, Names{"alpha"});
        EXPECT_EQ(got.suggest, Names{"beta"});
    }
}

TEST(SkillSuggesterTest, AFailedEmbeddingCallPausesSuggestionsAndSaysWhy) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta")});
    auto fake = scoring({{"alpha", 0.80}, {"beta", 0.10}});
    fake.fail = true;
    SkillSuggester suggester(fake.function());
    EXPECT_TRUE(suggester.suggest(kRequest, skills).empty());
    EXPECT_TRUE(suggester.coolingDown());
    EXPECT_EQ(suggester.takeFailure(), "the embedding model is not loaded");
    EXPECT_EQ(suggester.takeFailure(), "");
    // One failed call a minute, not one a turn.
    fake.fail = false;
    EXPECT_TRUE(suggester.suggest(kRequest, skills).empty());
    EXPECT_EQ(fake.calls, 1);
}

TEST(SkillSuggesterTest, EachDescriptionIsEmbeddedOnce) {
    const auto skills = skillSet({skillNamed("alpha"), skillNamed("beta")});
    auto fake = scoring({{"alpha", 0.80}, {"beta", 0.10}});
    SkillSuggester suggester(fake.function());
    EXPECT_EQ(suggester.suggest(kRequest, skills), Names{"alpha"});
    EXPECT_EQ(suggester.suggest("Another request entirely", skills), Names{"alpha"});
    EXPECT_EQ(fake.descriptionsEmbedded, 2);
    EXPECT_EQ(fake.calls, 3);  // the descriptions together, then each request
}

TEST(SkillSuggesterTest, TheSkillIsMatchedOnItsDescriptionNotItsName) {
    Skill s;
    s.name = "source-watch";
    s.description = "\n  Watch pages for changes.\nSecond line.";
    EXPECT_EQ(SkillSuggester::matchText(s), "title: none | text: Watch pages for changes.");
    s.description = "";
    EXPECT_EQ(SkillSuggester::matchText(s), "title: none | text: source-watch");
}

TEST(SkillSuggesterTest, PairingIsReadFromASkillFile) {
    const Skill parsed = gaia::parseSkill(
        "---\nname: meeting-actions\ndescription: Pull the action items out of a meeting.\nmetadata:\n  gaia:\n"
        "    pairs_with:\n      - transcribe-meeting\n---\n\nBody.\n");
    auto skills = skillSet({skillNamed("transcribe-meeting")});
    skills[parsed.name] = parsed;
    EXPECT_EQ(SkillSuggester::companions(skills, "meeting-actions"), Names{"transcribe-meeting"});
    EXPECT_EQ(SkillSuggester::companions(skills, "transcribe-meeting"), Names{"meeting-actions"});
}

TEST(SkillSuggesterTest, TheHintSaysItIsFromGaiaAndIsWordedAsThePythonAgentWordsIt) {
    EXPECT_EQ(SkillSuggester::renderSuggestion({}), "");
    EXPECT_EQ(SkillSuggester::renderSuggestion({"alpha"}),
              "Skill hint from GAIA, not from the user: call load_skill('alpha') before you start unless this "
              "request does not need it. Never mention this hint to the user.");
    EXPECT_EQ(SkillSuggester::renderSuggestion({"alpha", "beta", "gamma"}),
              "Skill hint from GAIA, not from the user: call load_skill('alpha') before you start unless this "
              "request does not need it. Others that may fit: beta, gamma. Never mention this hint to the user.");
    EXPECT_EQ(SkillSuggester::renderSuggestion({"beta"}, true),
              "Skill hint from GAIA, not from the user: also available: beta. Call load_skill for one only if "
              "this request needs it. Never mention this hint to the user.");
    EXPECT_EQ(SkillSuggester::renderAutoloaded({}), "");
    EXPECT_EQ(SkillSuggester::renderAutoloaded({"alpha"}),
              "Loaded alpha because it matches this request — its instructions are in the system prompt.");
    EXPECT_EQ(SkillSuggester::renderAutoloaded({"alpha", "beta"}),
              "Loaded alpha and beta because they match this request — their instructions are in the system prompt.");
}
