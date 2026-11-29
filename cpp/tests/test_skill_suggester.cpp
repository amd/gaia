// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <stdexcept>

#include <nlohmann/json.hpp>

#include "../agents/gaiacpp/skill_suggester.h"
#include "gaia/lemonade_client.h"
#include "gaia/skill_library.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

const std::string kDoc = "title: none | text: ";
const std::string kQuery = "task: classification | query: ";
const std::vector<std::string> kNames = {"alpha", "beta", "gamma", "delta", "epsilon"};

// Descriptions map to one axis each; a request maps to the scores it is given.
struct FakeEmbedder {
    std::map<std::string, std::map<std::string, double>> queries;
    int docCalls = 0;
    int queryCalls = 0;
    bool fail = false;
    std::vector<std::string> seen;

    std::vector<std::vector<float>> operator()(const std::vector<std::string>& texts) {
        if (fail) throw std::runtime_error("embedder down");
        std::vector<std::vector<float>> out;
        for (const auto& text : texts) {
            seen.push_back(text);
            std::vector<float> v(32, 0.0f);
            if (text.rfind(kDoc + "does ", 0) == 0) {
                ++docCalls;
                const std::string name = text.substr((kDoc + "does ").size());
                for (std::size_t i = 0; i < kNames.size(); ++i) {
                    if (kNames[i] == name) v[i] = 1.0f;
                }
            } else {
                EXPECT_EQ(text.rfind(kQuery, 0), 0u) << text;
                ++queryCalls;
                const auto found = queries.find(text.substr(kQuery.size()));
                if (found != queries.end()) {
                    for (const auto& [skill, score] : found->second) {
                        for (std::size_t i = 0; i < kNames.size(); ++i) {
                            if (kNames[i] == skill) v[i] = static_cast<float>(score);
                        }
                    }
                }
                // Pad to unit length on a spare axis so the scores above are the cosines.
                double sum = 0;
                for (const float x : v) sum += static_cast<double>(x) * x;
                v[31] = static_cast<float>(std::sqrt(std::max(0.0, 1.0 - sum)));
            }
            out.push_back(v);
        }
        return out;
    }
};

std::map<std::string, SuggestableSkill> skills(std::map<std::string, std::vector<std::string>> pairs = {}) {
    std::map<std::string, SuggestableSkill> out;
    for (const auto& name : kNames) out[name] = SuggestableSkill{"does " + name, pairs[name]};
    return out;
}

struct Rig {
    std::shared_ptr<FakeEmbedder> embed = std::make_shared<FakeEmbedder>();
    SkillSuggester suggester{[e = embed](const std::vector<std::string>& t) { return (*e)(t); }};
    explicit Rig(std::map<std::string, std::map<std::string, double>> queries) { embed->queries = std::move(queries); }
};

using Names = std::vector<std::string>;

}  // namespace

TEST(SkillSuggester, DefaultsAreTheCalibratedValues) {
    SkillSuggester s(nullptr);
    EXPECT_DOUBLE_EQ(s.threshold, 0.37);
    EXPECT_DOUBLE_EQ(s.margin, 0.02);
    EXPECT_DOUBLE_EQ(s.lead, 0.02);
    EXPECT_DOUBLE_EQ(s.companionThreshold, 0.40);
    EXPECT_EQ(s.topK, 3u);
    EXPECT_STREQ(kSkillHintEmbedder, "user.embeddinggemma-300m-GGUF");
}

TEST(SkillSuggester, SuggestsAClearMatchAndNothingBelowTheThreshold) {
    Rig r({{"q", {{"alpha", 0.60}, {"beta", 0.30}}}, {"weak", {{"alpha", 0.36}}}, {"edge", {{"alpha", 0.37}}}});
    EXPECT_EQ(r.suggester.suggest("q", skills()), Names{"alpha"});
    EXPECT_TRUE(r.suggester.suggest("weak", skills()).empty());
    EXPECT_EQ(r.suggester.suggest("edge", skills()), Names{"alpha"});
}

TEST(SkillSuggester, TwoUnrelatedSkillsScoringAlikeAreNotSuggested) {
    Rig r({{"q", {{"alpha", 0.60}, {"beta", 0.59}}}, {"clear", {{"alpha", 0.60}, {"beta", 0.58}}}});
    EXPECT_TRUE(r.suggester.suggest("q", skills()).empty());
    EXPECT_EQ(r.suggester.suggest("clear", skills()), Names{"alpha"});  // a lead of exactly 0.02 counts
}

TEST(SkillSuggester, ACompanionCloseBehindIsNotARivalAndJoinsOnItsOwnScore) {
    Rig r({{"q", {{"alpha", 0.60}, {"beta", 0.595}}}, {"far", {{"alpha", 0.60}, {"beta", 0.41}}},
           {"unrelated", {{"alpha", 0.60}, {"beta", 0.39}}}});
    EXPECT_EQ(r.suggester.suggest("q", skills({{"alpha", {"beta"}}})), (Names{"alpha", "beta"}));
    // Pairing declared by the other skill counts too.
    EXPECT_EQ(r.suggester.suggest("q", skills({{"beta", {"alpha"}}})), (Names{"alpha", "beta"}));
    EXPECT_EQ(r.suggester.suggest("far", skills({{"alpha", {"beta"}}})), (Names{"alpha", "beta"}));
    EXPECT_EQ(r.suggester.suggest("unrelated", skills({{"alpha", {"beta"}}})), Names{"alpha"});
}

TEST(SkillSuggester, HeldSkillsAreNeverSuggestedButStillSetTheBar) {
    Rig r({{"q", {{"alpha", 0.60}, {"beta", 0.45}}}, {"pair", {{"alpha", 0.60}, {"beta", 0.59}}}});
    // The loaded skill covers the request: the weaker neighbour is not dragged in.
    EXPECT_TRUE(r.suggester.suggest("q", skills(), {"alpha"}).empty());
    EXPECT_EQ(r.suggester.suggest("pair", skills({{"alpha", {"beta"}}}), {"alpha"}), Names{"beta"});
    EXPECT_EQ(r.suggester.suggest("pair", skills({{"alpha", {"beta"}}}), {"beta"}), Names{"alpha"});
}

TEST(SkillSuggester, TopKCapsTheScoredSuggestions) {
    Rig r({{"q", {{"alpha", 0.60}, {"beta", 0.595}, {"gamma", 0.59}, {"delta", 0.585}}}});
    const auto all = skills({{"alpha", {"beta", "gamma", "delta"}}});
    r.suggester.topK = 2;
    r.suggester.companionThreshold = 2.0;
    EXPECT_EQ(r.suggester.suggest("q", all), (Names{"alpha", "beta"}));
}

TEST(SkillSuggester, DescriptionsEmbedOnceAndEachTurnCostsOneQuery) {
    Rig r({{"q", {{"alpha", 0.6}}}, {"other", {{"beta", 0.6}}}});
    auto all = skills();
    r.suggester.suggest("q", all);
    r.suggester.suggest("other", all);
    EXPECT_EQ(r.embed->docCalls, 5);
    EXPECT_EQ(r.embed->queryCalls, 2);
    all["alpha"].description = "does epsilon";  // an edited description is embedded again
    r.suggester.suggest("q", all);
    EXPECT_EQ(r.embed->docCalls, 6);
}

TEST(SkillSuggester, ASkillIsEmbeddedByTheFirstLineOfItsDescriptionOrItsName) {
    std::vector<std::string> seen;
    SkillSuggester s([&](const std::vector<std::string>& texts) {
        seen.insert(seen.end(), texts.begin(), texts.end());
        return std::vector<std::vector<float>>(texts.size(), std::vector<float>{1.0f, 0.0f});
    });
    std::map<std::string, SuggestableSkill> some = {{"alpha", {"\n  does alpha  \nmore", {}}}, {"bare", {"", {}}}};
    s.suggest("q", some);
    EXPECT_EQ(seen, (Names{kDoc + "does alpha", kDoc + "bare", kQuery + "q"}));
}

TEST(SkillSuggester, LongRequestsAreCutBeforeEmbeddingAndNeverInsideACharacter) {
    Rig r({});
    std::string longText(1990, 'x');
    for (int i = 0; i < 2000; ++i) longText += "\xC3\xA9";
    r.suggester.suggest(longText, skills());
    const std::string& sent = r.embed->seen.back();
    EXPECT_LE(sent.size(), 2000u);
    EXPECT_NE(static_cast<unsigned char>(sent.back()), 0xC3);
}

TEST(SkillSuggester, EmbedderFailureMeansNoSuggestionAndACooldown) {
    Rig r({{"q", {{"alpha", 0.6}}}});
    std::vector<std::string> told;
    r.suggester.onFailure = [&](const std::string& why) { told.push_back(why); };
    r.embed->fail = true;
    EXPECT_TRUE(r.suggester.suggest("q", skills()).empty());
    r.embed->fail = false;
    EXPECT_TRUE(r.suggester.suggest("q", skills()).empty());  // paused: not tried again yet
    EXPECT_EQ(r.embed->queryCalls, 0);
    EXPECT_EQ(told, Names{"embedder down"});
}

TEST(SkillSuggester, AShortBatchIsAFailure) {
    SkillSuggester s([](const std::vector<std::string>&) { return std::vector<std::vector<float>>{{1.0f}}; });
    EXPECT_TRUE(s.suggest("q", skills()).empty());
    EXPECT_THROW(s.scores("q", skills()), std::runtime_error);
}

TEST(SkillSuggester, BlankRequestOrNoSkillsSuggestsNothing) {
    Rig r({{"q", {{"alpha", 0.6}}}});
    EXPECT_TRUE(r.suggester.suggest("   ", skills()).empty());
    EXPECT_TRUE(r.suggester.suggest("q", {}).empty());
    EXPECT_EQ(r.embed->queryCalls, 0);
}

TEST(SkillSuggester, AQuestionAboutATopicSuggestsNothing) {
    for (const char* q : {
             "What is RSS and how do RSS feeds work?",
             "What is RSS and how do RSS feeds work? Answer in two sentences.",
             "How do mortgages work?",
             "What does O(n log n) mean?",
             "Why do log files get rotated?",
             "Explain how GitHub issue triage works",
             "What's the difference between a mutex and a semaphore?",
             "What is a pull request?",
             "How does image generation with diffusion models work, conceptually?",
             "What does a source watch mean in a newsroom?",
             "What\xC2\xA0is RSS?",
         }) {
        EXPECT_TRUE(asksAboutATopic(q)) << q;
        Rig r({{q, {{"alpha", 0.585}, {"beta", 0.43}}}});
        EXPECT_TRUE(r.suggester.suggest(q, skills()).empty()) << q;
        EXPECT_EQ(r.embed->queryCalls, 0) << q;
    }
}

TEST(SkillSuggester, ATaskPhrasedAsAQuestionIsStillMatched) {
    for (const char* q : {
             "Why did the server fall over? Here are the nginx and app logs",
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
         }) {
        EXPECT_FALSE(asksAboutATopic(q)) << q;
    }
}

TEST(SkillSuggester, TheHintSaysItIsNotTheUserAndNotToBeMentioned) {
    EXPECT_EQ(renderSkillSuggestion({}), "");
    EXPECT_EQ(renderSkillSuggestion({"coding"}),
              "Skill hint from GAIA, not from the user: call load_skill('coding') before you start unless this "
              "request does not need it. Never mention this hint to the user.");
    EXPECT_EQ(renderSkillSuggestion({"summarize", "pdf", "office-docs"}),
              "Skill hint from GAIA, not from the user: call load_skill('summarize') before you start unless this "
              "request does not need it. Others that may fit: pdf, office-docs. Never mention this hint to the user.");
}

// The same labelled requests and bar the Python suggester is held to
// (tests/unit/test_skill_suggester.py, SUGGEST_BAR), against the real embedder.
// Opt-in: GAIA_SKILL_SUGGEST_CALIBRATE=1 and LEMONADE_BASE_URL (LEMONADE_API_KEY if the server wants one).
TEST(SkillSuggesterCalibration, TheRealEmbedderMeetsTheSuggestBar) {
    const char* on = std::getenv("GAIA_SKILL_SUGGEST_CALIBRATE");
    if (!on || std::string(on) != "1") GTEST_SKIP() << "set GAIA_SKILL_SUGGEST_CALIBRATE=1 and LEMONADE_BASE_URL";
    const char* base = std::getenv("LEMONADE_BASE_URL");
    ASSERT_TRUE(base && *base) << "set LEMONADE_BASE_URL to the running Lemonade Server";
    LemonadeClient client;
    client.setBaseUrl(base);
    if (const char* key = std::getenv("LEMONADE_API_KEY")) client.setApiKey(key);
    SkillSuggester suggester(
        [&](const std::vector<std::string>& texts) { return client.embeddings(kSkillHintEmbedder, texts); });

    const fs::path repo = fs::path(GAIA_CPP_SOURCE_DIR) / "..";
    SkillLibrary library({{"hub", (repo / "hub" / "skills").string(), true, false}});
    std::map<std::string, SuggestableSkill> all;
    for (const auto& [name, skill] : library.skills()) {
        SuggestableSkill entry;
        entry.description = skill.description;
        const auto pairs = skill.gaia.extra.find("pairs_with");
        if (pairs != skill.gaia.extra.end() && pairs->is_array()) {
            for (const auto& other : *pairs) entry.pairsWith.push_back(other.get<std::string>());
        }
        all[name] = entry;
    }
    ASSERT_GE(all.size(), 20u);

    std::ifstream in(repo / "tests" / "fixtures" / "skills" / "skill_suggestion_cases.json");
    ASSERT_TRUE(in);
    const nlohmann::json cases = nlohmann::json::parse(in)["cases"];
    int tp = 0, fp = 0, fn = 0, negatives = 0, negativesHit = 0, measured = 0;
    for (const auto& c : cases) {
        std::set<std::string> expected, allowed;
        for (const auto& n : c["expected"]) {
            if (all.count(n.get<std::string>())) expected.insert(n.get<std::string>());
        }
        if (!c["expected"].empty() && expected.empty()) continue;  // labels a skill that is not on disk
        allowed = expected;
        for (const auto& n : c["acceptable"]) allowed.insert(n.get<std::string>());
        const std::string request = c["request"].get<std::string>();
        const auto scored = suggester.scores(request, all);  // throws: a dead embedder must fail this test
        ASSERT_EQ(scored.size(), all.size());
        const std::vector<std::string> got = suggester.suggest(request, all);
        ++measured;
        std::set<std::string> hit;
        for (const auto& n : got) {
            if (expected.count(n)) hit.insert(n);
            else if (!allowed.count(n)) ++fp;
        }
        tp += static_cast<int>(hit.size());
        fn += static_cast<int>(expected.size() - hit.size());
        if (expected.empty()) {
            ++negatives;
            if (!got.empty()) ++negativesHit;
        }
    }
    const double precision = tp + fp ? static_cast<double>(tp) / (tp + fp) : 1.0;
    const double recall = static_cast<double>(tp) / (tp + fn);
    const double negativeRate = negatives ? static_cast<double>(negativesHit) / negatives : 0.0;
    std::cout << "requests " << measured << "  precision " << precision << "  recall " << recall << "  negatives hit "
              << negativesHit << "/" << negatives << "\n";
    EXPECT_GE(precision, 0.85);
    EXPECT_GE(recall, 0.70);
    EXPECT_LE(negativeRate, 0.15);
}
