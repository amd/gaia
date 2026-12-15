// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The hybrid router as Python's gaia.llm.hybrid has it: the label, the policy, the
// fail-closed default, the sticky escalation and the advice each failure gets.

#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <thread>
#include <vector>

#include "gaia/http_client.h"
#include "gaia/local_only.h"
#include "hybrid_router.h"

using namespace gaia;

namespace {

std::string reply(const std::string& content) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", content}}}}})}}.dump();
}

std::string label(const std::string& kind, int difficulty, const std::string& stakes) {
    return json{{"kind", kind}, {"difficulty", difficulty}, {"stakes", stakes}, {"reason", "because"}}.dump();
}

HybridSettings settings() {
    HybridSettings s;
    s.cheapModel = "cheap-model";
    s.strongModel = "strong-model";
    s.classifierModel = "label-model";
    return s;
}

// A classifier that answers from a script and keeps what it was sent.
struct Script {
    std::vector<std::function<std::string()>> answers;
    std::vector<json> sent;
    std::vector<int> timeouts;
    HybridRouter::Send send() {
        return [this](const json& body, int timeoutSec) {
            sent.push_back(body);
            timeouts.push_back(timeoutSec);
            if (answers.empty()) throw std::runtime_error("no answer scripted");
            auto next = answers.front();
            answers.erase(answers.begin());
            return next();
        };
    }
};

class HybridRouterTest : public ::testing::Test {
protected:
    void SetUp() override { resetHybridClassifierHealth(); }
    void TearDown() override { resetHybridClassifierHealth(); }
};

}  // namespace

TEST_F(HybridRouterTest, ALabelIsOneStrictJsonObject) {
    const json ok = parseHybridLabel(label("write_prose", 2, "low"), false);
    EXPECT_EQ(ok["kind"], "write_prose");
    EXPECT_EQ(ok["difficulty"], 2);
    EXPECT_EQ(ok["stakes"], "low");
    EXPECT_EQ(ok["reason"], "because");
    for (const std::string bad :
         {"", "   ", "not json", "[1]", R"({"kind":"poetry","difficulty":2,"stakes":"low"})",
          R"({"kind":"other","difficulty":"2","stakes":"low"})", R"({"kind":"other","difficulty":2.0,"stakes":"low"})",
          R"({"kind":"other","difficulty":true,"stakes":"low"})", R"({"kind":"other","difficulty":0,"stakes":"low"})",
          R"({"kind":"other","difficulty":6,"stakes":"low"})", R"({"kind":"other","difficulty":3,"stakes":"medium"})",
          R"(Sure! {"kind":"other","difficulty":3,"stakes":"low"})"}) {
        EXPECT_THROW(parseHybridLabel(bad, false), ClassifierError) << bad;
    }
    // A missing or odd reason is not a failure: the label still decides.
    EXPECT_EQ(parseHybridLabel(R"({"kind":"other","difficulty":3,"stakes":"low","reason":7})", false)["reason"], "");
}

TEST_F(HybridRouterTest, OnlyAPlainTextReplyMayComeInOneJsonFence) {
    const std::string fenced = "```json\n" + label("analyze_data", 1, "low") + "\n```";
    EXPECT_EQ(parseHybridLabel(fenced, true)["kind"], "analyze_data");
    EXPECT_EQ(parseHybridLabel("```\n" + label("other", 1, "low") + "\n```\n", true)["kind"], "other");
    EXPECT_THROW(parseHybridLabel(fenced, false), ClassifierError);
    EXPECT_THROW(parseHybridLabel("Here:\n" + fenced, true), ClassifierError);
}

TEST_F(HybridRouterTest, ThePolicySendsOnlyLowStakesRoutineWorkToTheCheapModel) {
    EXPECT_TRUE(hybridRunsCheap("write_prose", 3, "low", "quality"));
    EXPECT_FALSE(hybridRunsCheap("write_prose", 4, "low", "quality"));
    EXPECT_FALSE(hybridRunsCheap("write_prose", 1, "high", "quality"));
    EXPECT_TRUE(hybridRunsCheap("change_code", 2, "low", "quality"));
    EXPECT_FALSE(hybridRunsCheap("change_code", 3, "low", "quality"));
    EXPECT_TRUE(hybridRunsCheap("change_code", 3, "high", "balanced"));
    EXPECT_FALSE(hybridRunsCheap("change_code", 4, "low", "balanced"));
    for (const char* kind : {"find_defects", "plan_or_design", "other"}) {
        EXPECT_FALSE(hybridRunsCheap(kind, 1, "low", "quality")) << kind;
    }
    EXPECT_THROW(hybridRunsCheap("other", 1, "low", "cheapest"), HybridConfigError);
}

TEST_F(HybridRouterTest, TheClassifierReadsTheRequestWithoutGaiasContextBlocks) {
    const std::string text =
        "  [GAIA Memory Context]\nThe user likes tea.\n[End GAIA Memory Context]\n"
        "[GAIA Session Context]\nchat 4\n[End GAIA Session Context (2 items)]\n  Fix the login bug";
    EXPECT_EQ(hybridClassifierRequest(text), "REQUEST:\n<<<\nFix the login bug\n>>>");
    // A block later in the request is the user's own text.
    const std::string later = "Read this: [GAIA Memory Context] x [End GAIA Memory Context]";
    EXPECT_EQ(hybridClassifierRequest(later), "REQUEST:\n<<<\n" + later + "\n>>>");
    // An unclosed block is text too.
    EXPECT_NE(hybridClassifierRequest("[GAIA Memory Context] never closed").find("never closed"), std::string::npos);

    // Only [A-Z][a-z]+ words name a block, as in Python's pattern.
    const std::string oneLetter = "[GAIA X Context] a [End GAIA X Context] b";
    EXPECT_EQ(hybridClassifierRequest(oneLetter), "REQUEST:\n<<<\n" + oneLetter + "\n>>>");

    // Characters, not bytes: 4,000 three-byte characters go whole.
    std::string wide;
    for (int i = 0; i < 4000; ++i) wide += "\xE4\xB8\xAD";
    EXPECT_EQ(hybridClassifierRequest(wide), "REQUEST:\n<<<\n" + wide + "\n>>>");
    std::string tooWide;
    for (size_t i = 0; i < kHybridMaxRequestChars + 10; ++i) tooWide += "\xE4\xB8\xAD";
    const std::string cutWide = hybridClassifierRequest(tooWide);
    EXPECT_NE(cutWide.find("[request truncated; original " + std::to_string(kHybridMaxRequestChars + 10) + " chars]"),
              std::string::npos);
    EXPECT_NE(cutWide.find("REQUEST:\n<<<\n" + tooWide.substr(0, 3 * kHybridMaxRequestChars) + "\n[request"),
              std::string::npos);

    const std::string longText(kHybridMaxRequestChars + 50, 'x');
    const std::string cut = hybridClassifierRequest(longText);
    EXPECT_NE(cut.find("[request truncated; original " + std::to_string(longText.size()) + " chars]"),
              std::string::npos);
    EXPECT_EQ(static_cast<size_t>(std::count(cut.begin(), cut.end(), 'x')), kHybridMaxRequestChars);
}

TEST_F(HybridRouterTest, AClassifiedTurnRunsWhereThePolicySays) {
    Script script;
    script.answers = {[] { return reply(label("answer_question", 1, "low")); },
                      [] { return reply(label("find_defects", 4, "high")); }};
    HybridRouter router(settings(), script.send());
    const RouteDecision cheap = router.decide("What is a mutex?");
    EXPECT_EQ(cheap.model, "cheap-model");
    EXPECT_TRUE(cheap.classified);
    EXPECT_EQ(cheap.kind, "answer_question");
    EXPECT_EQ(cheap.classifierFormat, "json_object");
    router.ran(cheap);

    const RouteDecision strong = router.decide("Review this patch for races");
    EXPECT_EQ(strong.model, "strong-model");
    ASSERT_EQ(script.sent.size(), 2u);
    const json& body = script.sent[0];
    EXPECT_EQ(body["model"], "label-model");
    EXPECT_EQ(body["temperature"], 0);
    EXPECT_EQ(body["max_tokens"], kHybridClassifierMaxTokens);
    EXPECT_EQ(body["response_format"]["type"], "json_object");
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_EQ(body["messages"][0]["content"], kHybridClassifierSystemPrompt);
    EXPECT_EQ(body["messages"][1]["content"], "REQUEST:\n<<<\nWhat is a mutex?\n>>>");
    EXPECT_EQ(script.timeouts[0], kHybridDefaultClassifierTimeoutSec);
    EXPECT_EQ(router.decide("").reason, "empty request");
}

TEST_F(HybridRouterTest, AStrongTurnTheClassifierChoseKeepsTheSessionThereUntilReset) {
    Script script;
    script.answers = {[] { return reply(label("plan_or_design", 4, "high")); },
                      [] { return reply(label("write_prose", 1, "low")); }};
    HybridRouter router(settings(), script.send());
    const RouteDecision first = router.decide("Design the sync protocol");
    ASSERT_EQ(first.model, "strong-model");
    router.ran(first);
    const RouteDecision second = router.decide("Now write a haiku");
    EXPECT_EQ(second.model, "strong-model");
    EXPECT_TRUE(second.sticky);
    EXPECT_EQ(script.sent.size(), 1u) << "a sticky session asks no classifier";

    router.reset();
    EXPECT_EQ(router.decide("Now write a haiku").model, "cheap-model");
}

TEST_F(HybridRouterTest, AFailedClassificationRunsStrongWithoutPinningTheSession) {
    Script script;
    script.answers = {[] { return reply("I think this is easy"); },
                      [] { return reply(label("write_prose", 1, "low")); }};
    HybridRouter router(settings(), script.send());
    const RouteDecision failed = router.decide("Summarize this");
    EXPECT_EQ(failed.model, "strong-model");
    EXPECT_FALSE(failed.classified);
    EXPECT_NE(failed.reason.find("classifier failed: ClassifierError"), std::string::npos) << failed.reason;
    EXPECT_EQ(failed.fix,
              "label-model did not return a valid label, so set hybrid_classifier_model to another model id in "
              "config.json in your GAIA folder.");
    EXPECT_FALSE(failed.degraded);
    router.ran(failed);
    EXPECT_EQ(router.decide("Summarize this").model, "cheap-model");
}

TEST_F(HybridRouterTest, ThreeFailuresInARowTellTheUser) {
    Script script;
    for (int i = 0; i < 3; ++i) script.answers.push_back([] { return reply("no"); });
    HybridRouter router(settings(), script.send());
    EXPECT_TRUE(router.decide("a").notice.empty());
    EXPECT_TRUE(router.decide("b").notice.empty());
    const RouteDecision third = router.decide("c");
    EXPECT_TRUE(third.degraded);
    EXPECT_EQ(third.notice.rfind("hybrid: the classifier label-model has failed 3 turns in a row, so every turn "
                                 "runs on strong-model. To fix: ",
                                 0),
              0u)
        << third.notice;
}

TEST_F(HybridRouterTest, AServerThatRefusesJsonModeIsAskedInPlainTextAndRemembered) {
    Script script;
    script.answers = {[]() -> std::string { throw HttpError("Bad Request", "http://x/chat/completions", 400); },
                      [] { return reply("```json\n" + label("write_prose", 1, "low") + "\n```"); },
                      [] { return reply(label("write_prose", 1, "low")); }};
    HybridRouter router(settings(), script.send());
    const RouteDecision d = router.decide("Draft a reply");
    EXPECT_EQ(d.model, "cheap-model");
    EXPECT_EQ(d.classifierFormat, "plain");
    ASSERT_EQ(script.sent.size(), 2u);
    EXPECT_FALSE(script.sent[1].contains("response_format"));
    // This process now asks that model in plain text from the start.
    EXPECT_EQ(router.decide("Draft another").classifierFormat, "plain");
    EXPECT_FALSE(script.sent[2].contains("response_format"));
}

TEST_F(HybridRouterTest, AClassifierOverItsTimeLimitIsAFailureWithItsOwnAdvice) {
    HybridSettings s = settings();
    s.classifierTimeoutSec = 0.2;
    HybridRouter router(s, [](const json&, int) -> std::string {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        throw std::runtime_error("connection closed");
    });
    const RouteDecision d = router.decide("Explain DNS");
    EXPECT_EQ(d.model, "strong-model");
    EXPECT_NE(d.reason.find("did not answer within 0.2s"), std::string::npos) << d.reason;
    EXPECT_NE(d.fix.find("raise hybrid_classifier_timeout"), std::string::npos) << d.fix;
}

TEST_F(HybridRouterTest, AnAnswerAfterTheLimitIsDropped) {
    HybridSettings s = settings();
    s.classifierTimeoutSec = 0.2;
    HybridRouter router(s, [](const json&, int) {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        return reply(label("write_prose", 1, "low"));
    });
    const RouteDecision d = router.decide("Write a note");
    EXPECT_EQ(d.model, "strong-model");
    EXPECT_NE(d.reason.find("did not answer within 0.2s"), std::string::npos) << d.reason;
}

TEST_F(HybridRouterTest, AStoppedTurnIsNotAClassifierFailure) {
    bool stop = false;
    HybridRouter router(settings(), [&stop](const json&, int) -> std::string {
        stop = true;
        throw HttpError("the transfer was canceled", "http://x", 0);
    });
    router.stopped = [&stop] { return stop; };
    for (int i = 0; i < 3; ++i) {
        stop = false;
        EXPECT_THROW(router.decide("hello"), HttpError);
    }
    // Three stops later, the next real failure is the first one counted.
    HybridRouter next(settings(), [](const json&, int) { return reply("no label"); });
    EXPECT_FALSE(next.decide("hello").degraded);
    EXPECT_TRUE(next.decide("hello").notice.empty());
}

TEST_F(HybridRouterTest, LocalOnlyRefusesTheTurnInsteadOfRoutingAroundIt) {
    Script script;
    HybridRouter router(settings(), script.send(), [](const std::string& model) {
        if (model == "strong-model") throw CloudDisabledError("cloud");
    });
    try {
        router.decide("hello");
        FAIL() << "a cloud model under Local only must refuse the turn";
    } catch (const CloudDisabledError& e) {
        EXPECT_NE(std::string(e.what()).find("won't send this turn to strong-model"), std::string::npos) << e.what();
    }
    EXPECT_TRUE(script.sent.empty());
}

TEST_F(HybridRouterTest, EachHttpFailureNamesItsOwnFix) {
    const auto fix = [](int status) {
        return hybridModelFix("hybrid_strong_model", "m", HttpError("failed", "http://x", status));
    };
    EXPECT_NE(fix(404).find("a model the gateway offers"), std::string::npos);
    EXPECT_NE(fix(401).find("AMD LLM gateway key"), std::string::npos);
    EXPECT_NE(fix(400).find("rejected the request (HTTP 400)"), std::string::npos);
    EXPECT_NE(fix(503).find("failed (HTTP 503)"), std::string::npos);
    EXPECT_NE(hybridModelFix("hybrid_strong_model", "m", std::runtime_error("no route to host")).find("could not be reached"),
              std::string::npos);
    // A server's 504 is a failed request, not the classifier running out of time.
    EXPECT_NE(fix(504).find("failed (HTTP 504)"), std::string::npos) << fix(504);
    EXPECT_EQ(fix(504).find("hybrid_classifier_timeout"), std::string::npos) << fix(504);
    EXPECT_NE(hybridModelFix("hybrid_classifier_model", "m",
                             HttpError("no complete response within the 15s read timeout", "http://x", 0))
                  .find("hybrid_classifier_timeout"),
              std::string::npos);
    EXPECT_EQ(hybridHttpStatus(std::runtime_error("the server said status 429 Too Many")), 429);
    EXPECT_EQ(hybridHttpStatus(std::runtime_error("version 404x")), 0);

    const HybridSettings s = settings();
    EXPECT_EQ(explainHybridRouteFailure(s, "strong-model", std::runtime_error("no status here")), "");
    const std::string told = explainHybridRouteFailure(s, "strong-model", std::runtime_error("HTTP 404 model not found"));
    EXPECT_EQ(told.rfind("hybrid routed this turn to strong-model (hybrid_strong_model), and it failed: HTTP 404", 0), 0u)
        << told;
}

TEST_F(HybridRouterTest, TheCommandLineGetsCommandsInsteadOfTheAppsWords) {
    const std::string fix = hybridModelFix("hybrid_classifier_model", "m", ClassifierError("did not answer within 15s"));
    const std::string cli = hybridCliWording(fix);
    EXPECT_NE(cli.find("`gaia config set hybrid_classifier_timeout <seconds>`"), std::string::npos) << cli;
    EXPECT_NE(cli.find("`gaia config set hybrid_classifier_model <model id>`"), std::string::npos) << cli;
    EXPECT_EQ(cli.find("config.json in your GAIA folder"), std::string::npos) << cli;
    EXPECT_EQ(hybridCliWording("nothing to swap"), "nothing to swap");
}

TEST_F(HybridRouterTest, SettingsComeFromConfigAndRefuseWhatCannotRoute) {
    const std::filesystem::path path = "config.json";
    const HybridSettings defaults = HybridSettings::fromConfig(json::object(), path);
    EXPECT_EQ(defaults.cheapModel, kHybridDefaultCheapModel);
    EXPECT_EQ(defaults.strongModel, kHybridDefaultStrongModel);
    EXPECT_EQ(defaults.classifierModel, kHybridDefaultCheapModel) << "the classifier defaults to the cheap model";
    EXPECT_EQ(defaults.policy, "quality");

    const HybridSettings custom = HybridSettings::fromConfig(
        {{"hybrid_cheap_model", " c "}, {"hybrid_strong_model", "s"}, {"hybrid_classifier_timeout", 30},
         {"hybrid_policy", " Balanced "}},
        path);
    EXPECT_EQ(custom.cheapModel, "c");
    EXPECT_EQ(custom.classifierModel, "c");
    EXPECT_EQ(custom.classifierTimeoutSec, 30);
    EXPECT_EQ(custom.policy, "balanced");

    for (const json& bad : {json{{"hybrid_cheap_model", "Hybrid"}}, json{{"hybrid_strong_model", 5}},
                            json{{"hybrid_cheap_model", "x"}, {"hybrid_strong_model", "x"}},
                            json{{"hybrid_classifier_timeout", 0}}, json{{"hybrid_classifier_timeout", 0.5}},
                            json{{"hybrid_classifier_timeout", 121}},
                            json{{"hybrid_classifier_timeout", "15"}}, json{{"hybrid_policy", "cheapest"}}}) {
        EXPECT_THROW(HybridSettings::fromConfig(bad, path), HybridConfigError) << bad.dump();
    }
}

TEST_F(HybridRouterTest, TheRouteRecordHasPythonsFields) {
    RouteDecision d;
    d.model = "m";
    const json j = d.toJson();
    for (const char* key : {"model", "kind", "difficulty", "stakes", "reason", "classified", "seconds", "sticky",
                            "policy", "fix", "degraded", "notice", "classifier_format"}) {
        EXPECT_TRUE(j.contains(key)) << key;
    }
    EXPECT_TRUE(j["kind"].is_null());
    EXPECT_TRUE(j["difficulty"].is_null());
}
