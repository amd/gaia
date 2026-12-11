// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The orchestration in examples/plan_review.h, run against the mock LLM server so
// the example can't rot: decisions arrive only through the typed tools, the
// caller's loop feeds feedback back, and a missing or malformed decision is loud.

#include <gtest/gtest.h>

#include <random>
#include <string>
#include <thread>
#include <vector>

#include <gaia/testing/mock_llm_server.h>

#include "../examples/plan_review.h"

using gaia::json;
using gaia::testing::chatAnswer;
using gaia::testing::chatToolCall;
using gaia::testing::MockLlmServer;
using namespace plan_review;

namespace {

gaia::AgentConfig cfgFor(const MockLlmServer& mock) {
    gaia::AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // native tool calling
    cfg.maxSteps = 6;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

std::string planCall(const std::string& summary, const std::vector<std::string>& steps) {
    return chatToolCall("p", "submit_plan", json{{"summary", summary}, {"steps", steps}}.dump());
}

std::string verdictCall(bool approved, const std::string& feedback) {
    return chatToolCall("v", "submit_verdict", json{{"approved", approved}, {"feedback", feedback}}.dump());
}

// One agent turn: the decision tool call, then the closing answer.
void pushTurn(MockLlmServer& mock, const std::string& call) {
    mock.pushResponse(call);
    mock.pushResponse(chatAnswer("submitted"));
}

}  // namespace

TEST(PlanReviewExample, ApprovedOnTheFirstRound) {
    MockLlmServer mock;
    pushTurn(mock, planCall("Back up", {"Plug in the drive", "Copy Documents"}));
    pushTurn(mock, verdictCall(true, ""));
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));

    Outcome out = planAndReview(planner, reviewer, "Back up a laptop");
    EXPECT_EQ(out.rounds, 1);
    EXPECT_TRUE(out.verdict.approved);
    EXPECT_EQ(out.plan.summary, "Back up");
    EXPECT_EQ(out.plan.steps, (std::vector<std::string>{"Plug in the drive", "Copy Documents"}));
    // The reviewer saw the plan the planner submitted, not its prose.
    ASSERT_EQ(mock.receivedBodies().size(), 4u);
    EXPECT_NE(mock.receivedBodies()[2].find("1. Plug in the drive"), std::string::npos);
}

TEST(PlanReviewExample, FeedbackGoesBackToThePlannerUntilApproved) {
    MockLlmServer mock;
    pushTurn(mock, planCall("v1", {"Copy files"}));
    pushTurn(mock, verdictCall(false, "Verify the copy before wiping anything"));
    pushTurn(mock, planCall("v2", {"Copy files", "Verify checksums"}));
    pushTurn(mock, verdictCall(true, "Good"));
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));

    Outcome out = planAndReview(planner, reviewer, "Back up", 3);
    EXPECT_EQ(out.rounds, 2);
    EXPECT_TRUE(out.verdict.approved);
    EXPECT_EQ(out.plan.summary, "v2");
    ASSERT_EQ(mock.receivedBodies().size(), 8u);
    EXPECT_NE(mock.receivedBodies()[4].find("Verify the copy before wiping anything"), std::string::npos)
        << "the second planner request must carry the reviewer's feedback";
}

TEST(PlanReviewExample, StopsAtTheRoundLimitUnapproved) {
    MockLlmServer mock;
    for (int i = 0; i < 2; ++i) {
        pushTurn(mock, planCall("try", {"step"}));
        pushTurn(mock, verdictCall(false, "no"));
    }
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));
    Outcome out = planAndReview(planner, reviewer, "x", 2);
    EXPECT_EQ(out.rounds, 2);
    EXPECT_FALSE(out.verdict.approved);
    EXPECT_EQ(out.verdict.feedback, "no");
    EXPECT_EQ(mock.requestCount(), 8);
}

// ---- Adversarial ----

TEST(PlanReviewExample, APlanWrittenAsTextIsNotADecision) {
    MockLlmServer mock;
    mock.pushResponse(chatAnswer("1. Copy files 2. Verify"));
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));
    try {
        planAndReview(planner, reviewer, "x");
        FAIL() << "expected a throw";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("submit_plan"), std::string::npos) << e.what();
        EXPECT_NE(std::string(e.what()).find("Copy files"), std::string::npos) << e.what();
    }
}

TEST(PlanReviewExample, AVerdictWrittenAsTextIsNotADecision) {
    MockLlmServer mock;
    pushTurn(mock, planCall("p", {"s"}));
    mock.pushResponse(chatAnswer("Looks good to me, approved!"));
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));
    EXPECT_THROW(planAndReview(planner, reviewer, "x"), std::runtime_error);
}

TEST(PlanReviewExample, AFailedTurnSaysSoAndNamesTheCause) {
    MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"model exploded"}})", 400);
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));
    try {
        planAndReview(planner, reviewer, "x");
        FAIL() << "expected a throw";
    } catch (const std::runtime_error& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("turn failed"), std::string::npos) << what;
        EXPECT_NE(what.find("model exploded"), std::string::npos) << what;
    }
}

TEST(PlanReviewExample, BadRoundLimitsAreRejected) {
    MockLlmServer mock;
    PlannerAgent planner(cfgFor(mock));
    ReviewerAgent reviewer(cfgFor(mock));
    EXPECT_THROW(planAndReview(planner, reviewer, "x", 0), std::invalid_argument);
    EXPECT_THROW(planAndReview(planner, reviewer, "x", -5), std::invalid_argument);
    EXPECT_EQ(mock.requestCount(), 0);
}

// Each malformed submission is refused at the tool boundary, so the model sees an
// error and the decision stays unset until a well-formed call arrives.
TEST(PlanReviewExample, MalformedSubmissionsNeverBecomeTheDecision) {
    MockLlmServer mock;
    mock.pushResponse(chatToolCall("a", "submit_plan", R"({"summary":"s","steps":"do it all"})"));
    mock.pushResponse(chatToolCall("b", "submit_plan", R"({"summary":"s","steps":[1,2]})"));
    mock.pushResponse(chatToolCall("c", "submit_plan", R"({"summary":"s","steps":[]})"));
    mock.pushResponse(chatToolCall("d", "submit_plan", R"({"summary":"s","steps":[""]})"));
    mock.pushResponse(chatToolCall("e", "submit_plan", R"({"steps":["x"]})"));
    mock.pushResponse(chatToolCall("f", "submit_plan", "{not json"));
    mock.pushResponse(chatAnswer("I could not submit"));
    PlannerAgent planner(cfgFor(mock));
    planner.clearDecision();
    planner.processQuery("plan");
    EXPECT_FALSE(planner.decision().has_value());
}

TEST(PlanReviewExample, MalformedVerdictsNeverBecomeTheDecision) {
    MockLlmServer mock;
    mock.pushResponse(chatToolCall("a", "submit_verdict", R"({"approved":"yes","feedback":""})"));
    mock.pushResponse(chatToolCall("b", "submit_verdict", R"({"approved":1,"feedback":""})"));
    mock.pushResponse(chatToolCall("c", "submit_verdict", R"({"approved":false,"feedback":""})"));
    mock.pushResponse(chatToolCall("d", "submit_verdict", R"({"feedback":"ok"})"));
    mock.pushResponse(chatAnswer("gave up"));
    ReviewerAgent reviewer(cfgFor(mock));
    reviewer.processQuery("review");
    EXPECT_FALSE(reviewer.decision().has_value());
}

// ---- Stress ----

TEST(PlanReviewExample, ManyIndependentOrchestrationsInParallel) {
    constexpr int kThreads = 6, kRuns = 5;
    std::vector<std::thread> threads;
    std::vector<int> approved(kThreads, 0);
    for (int t = 0; t < kThreads; ++t) {
        threads.emplace_back([&, t] {
            MockLlmServer mock;
            PlannerAgent planner(cfgFor(mock));
            ReviewerAgent reviewer(cfgFor(mock));
            for (int r = 0; r < kRuns; ++r) {
                const std::string tag = std::to_string(t) + "-" + std::to_string(r);
                pushTurn(mock, planCall(tag, {"step " + tag}));
                pushTurn(mock, verdictCall(true, ""));
                Outcome out = planAndReview(planner, reviewer, "task " + tag);
                if (out.verdict.approved && out.plan.summary == tag) ++approved[t];
            }
        });
    }
    for (auto& th : threads) th.join();
    for (int t = 0; t < kThreads; ++t) EXPECT_EQ(approved[t], kRuns) << "thread " << t;
}

// ---- Fuzz ----

// Random JSON of random types for each argument, straight at the tool boundary:
// the decision is recorded exactly when the arguments have the declared shape.
TEST(PlanReviewExample, FuzzVerdictArgumentsAgainstTheSignature) {
    MockLlmServer mock;
    ReviewerAgent reviewer(cfgFor(mock));
    std::mt19937 rng(1203);
    auto randomValue = [&]() -> json {
        switch (rng() % 7) {
            case 0: return nullptr;
            case 1: return rng() % 2 == 0;
            case 2: return static_cast<int>(rng() % 100) - 50;
            case 3: return std::string(rng() % 4, 'f');
            case 4: return json::array({"a"});
            case 5: return json::object({{"k", 1}});
            default: return 1.5;
        }
    };
    int recorded = 0;
    for (int i = 0; i < 4000; ++i) {
        json args = json::object();
        if (rng() % 5) args["approved"] = randomValue();
        if (rng() % 5) args["feedback"] = randomValue();
        reviewer.clearDecision();
        reviewer.toolRegistry().executeTool("submit_verdict", args);

        const bool wellFormed = args.contains("approved") && args["approved"].is_boolean() &&
                                args.contains("feedback") && args["feedback"].is_string() &&
                                (args["approved"].get<bool>() || !args["feedback"].get<std::string>().empty());
        ASSERT_EQ(reviewer.decision().has_value(), wellFormed) << args.dump();
        if (wellFormed) {
            ++recorded;
            EXPECT_EQ(reviewer.decision()->approved, args["approved"].get<bool>());
            EXPECT_EQ(reviewer.decision()->feedback, args["feedback"].get<std::string>());
        }
    }
    EXPECT_GT(recorded, 20) << "the generator must reach the accepting path";
}
