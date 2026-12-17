// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The run budget (AgentConfig::maxTurnTokens / maxTurnSeconds): when a turn stops,
// how the stop is told apart from a user's cancel, and that every turn starts afresh.
// Also the one-line notice when Auto tool-calling detection gets no answer from a server,
// and that a hosted model's window is read off the catalogue once per model.

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <functional>
#include <future>
#include <iostream>
#include <limits>
#include <random>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <gaia/agent.h>
#include <gaia/console.h>
#include <gaia/json_event_handler.h>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/recording_console.h"

using namespace gaia;

namespace {

constexpr const char* kModel = "Gemma-4-E4B-it-GGUF";  // native tool calling, settled by the table

class BudgetAgent : public Agent {
public:
    using Agent::Agent;
    std::vector<std::string> executed;
    std::atomic<int> napMs{0};
    std::function<void(BudgetAgent&)> duringNap;

    void initForTest() { init(); }
    bool tokenBudgetSpent() const { return turnTokenBudgetSpent(); }

protected:
    void registerTools() override {
        // Ends the way a stopped command does: when the turn is asked to stop.
        toolRegistry().registerTool(
            "hold", "Wait for a stop",
            [this](const json&) -> json {
                const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(10);
                while (!isCancelled() && std::chrono::steady_clock::now() < until) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(5));
                }
                return json{{"exit_code", -1}, {"cancelled", isCancelled()}};
            },
            {});
        toolRegistry().registerTool(
            "add", "Add two numbers",
            [this](const json& args) -> json {
                executed.push_back("add");
                return json{{"sum", args.value("a", 0) + args.value("b", 0)}};
            },
            {{"a", ToolParamType::INTEGER, true, "First"}, {"b", ToolParamType::INTEGER, false, "Second"}});
        toolRegistry().registerTool(
            "nap", "Take a while",
            [this](const json&) -> json {
                executed.push_back("nap");
                std::this_thread::sleep_for(std::chrono::milliseconds(napMs.load()));
                if (duringNap) duringNap(*this);
                return json{{"ok", true}};
            },
            {});
    }
    std::string getSystemPrompt() const override { return "test"; }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = kModel;
    cfg.maxSteps = 20;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

std::string withUsage(json body, int prompt, int completion) {
    body["usage"] = {{"prompt_tokens", prompt}, {"completion_tokens", completion}, {"total_tokens", prompt + completion}};
    return body.dump();
}

json callBody(const std::string& id, const std::string& name, const json& args) {
    return {{"choices",
             json::array({{{"message",
                            {{"role", "assistant"},
                             {"content", nullptr},
                             {"tool_calls", json::array({{{"id", id},
                                                          {"type", "function"},
                                                          {"function", {{"name", name}, {"arguments", args.dump()}}}}})}}}}})}};
}

json answerBody(const std::string& text) {
    return {{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}};
}

std::string call(const std::string& id, const std::string& name, const json& args, int prompt = 0,
                 int completion = 0) {
    return prompt + completion > 0 ? withUsage(callBody(id, name, args), prompt, completion)
                                   : callBody(id, name, args).dump();
}

std::string answer(const std::string& text, int prompt = 0, int completion = 0) {
    return prompt + completion > 0 ? withUsage(answerBody(text), prompt, completion) : answerBody(text).dump();
}

bool startsWith(const std::string& s, const std::string& prefix) { return s.rfind(prefix, 0) == 0; }

// A response held by the mock server, released before the server is torn down.
struct HeldReply {
    std::promise<void> release;
    std::shared_future<void> future = release.get_future().share();
    bool released = false;
    void let() {
        if (!released) release.set_value();
        released = true;
    }
    ~HeldReply() { let(); }
};

}  // namespace

// ---- the RunBudget class ----

TEST(RunBudgetClass, NothingStopsWithNoLimitsOrOutsideATurn) {
    RunBudget budget;
    budget.addTokens(1000000);
    EXPECT_FALSE(budget.tokensSpent());
    EXPECT_FALSE(budget.stopped());
    {
        RunBudget::Turn turn(budget, 0, 0);
        budget.addTokens(1000000);
        EXPECT_FALSE(budget.tokensSpent());
        EXPECT_FALSE(budget.stopped());
    }
    EXPECT_EQ(budget.stop(), RunBudget::Stop::None);
    budget.latch(RunBudget::Stop::Time);
    EXPECT_FALSE(budget.stopped()) << "nothing latches outside a turn";
}

TEST(RunBudgetClass, AChecksRacingTheEndOfATurnLeaveNoLatchBehind) {
    RunBudget budget;
    std::atomic<bool> done{false};
    std::vector<std::thread> checkers;
    for (int t = 0; t < 4; ++t) {
        checkers.emplace_back([&] {
            while (!done.load()) {
                budget.stopped();
                if (budget.tokensSpent()) budget.latch(RunBudget::Stop::Tokens);
            }
        });
    }
    int stale = 0;
    for (int round = 0; round < 3000; ++round) {
        {
            RunBudget::Turn turn(budget, 1, 1e-9);  // both limits are passed at once
            budget.addTokens(1);
            std::this_thread::yield();
        }
        // No turn is open: a checker caught mid-latch clears it at once, so it never stays.
        bool cleared = false;
        for (int spin = 0; spin < 1000000 && !cleared; ++spin) cleared = budget.stop() == RunBudget::Stop::None;
        stale += !cleared;
    }
    done = true;
    for (auto& th : checkers) th.join();
    EXPECT_EQ(stale, 0);
    EXPECT_FALSE(budget.stopped());
}

TEST(RunBudgetClass, TheFirstLimitLatchedIsTheOneReported) {
    RunBudget budget;
    RunBudget::Turn turn(budget, 100, 1e9);
    budget.addTokens(99);
    EXPECT_FALSE(budget.tokensSpent());
    budget.addTokens(1);
    EXPECT_TRUE(budget.tokensSpent());
    EXPECT_FALSE(budget.stopped()) << "reaching the limit latches nothing by itself";
    budget.latch(RunBudget::Stop::Tokens);
    budget.latch(RunBudget::Stop::Time);
    EXPECT_TRUE(budget.stopped());
    EXPECT_EQ(budget.stop(), RunBudget::Stop::Tokens);
    EXPECT_STREQ(RunBudget::reason(budget.stop()), "token_limit_reached");
}

TEST(RunBudgetClass, APassedDeadlineLatchesTimeAndClosingTheTurnClearsIt) {
    RunBudget budget;
    {
        RunBudget::Turn turn(budget, 0, 0.001);
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        EXPECT_TRUE(budget.stopped());
        EXPECT_EQ(budget.stop(), RunBudget::Stop::Time);
        budget.latch(RunBudget::Stop::Tokens);
        EXPECT_EQ(budget.stop(), RunBudget::Stop::Time);
    }
    EXPECT_FALSE(budget.stopped());
    EXPECT_EQ(budget.stop(), RunBudget::Stop::None);
    RunBudget::Turn next(budget, 5, 0);
    EXPECT_EQ(budget.tokens(), 0) << "each turn starts with the whole budget";
}

TEST(RunBudgetClass, ReasonsAndDescriptionsNameTheLimit) {
    EXPECT_STREQ(RunBudget::reason(RunBudget::Stop::None), "");
    EXPECT_STREQ(RunBudget::reason(RunBudget::Stop::Time), "time_limit_reached");
    EXPECT_EQ(RunBudget::describe(RunBudget::Stop::None, 5, 2), "");
    EXPECT_EQ(RunBudget::describe(RunBudget::Stop::Tokens, 5, 2), "Stopped at the turn's token limit of 5");
    EXPECT_EQ(RunBudget::describe(RunBudget::Stop::Time, 5, 0.25), "Stopped at the turn's time limit of 0.25 s");
}

TEST(RunBudgetClass, TokensCountedFromManyThreadsAddUpAndOneReasonWins) {
    RunBudget budget;
    RunBudget::Turn turn(budget, 8 * 5000, 0);
    std::vector<std::thread> threads;
    for (int t = 0; t < 8; ++t) {
        threads.emplace_back([&budget, t] {
            for (int i = 0; i < 5000; ++i) {
                budget.addTokens(1);
                if (budget.tokensSpent()) budget.latch(t % 2 ? RunBudget::Stop::Tokens : RunBudget::Stop::Time);
            }
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_EQ(budget.tokens(), 8 * 5000);
    const RunBudget::Stop first = budget.stop();
    EXPECT_NE(first, RunBudget::Stop::None);
    budget.latch(first == RunBudget::Stop::Tokens ? RunBudget::Stop::Time : RunBudget::Stop::Tokens);
    EXPECT_EQ(budget.stop(), first);
}

// ---- config ----

TEST(RunBudgetConfig, OffByDefaultAndRoundTrips) {
    AgentConfig cfg;
    EXPECT_EQ(cfg.maxTurnTokens, 0);
    EXPECT_EQ(cfg.maxTurnSeconds, 0.0);
    cfg.maxTurnTokens = 5000;
    cfg.maxTurnSeconds = 2.5;
    const AgentConfig back = AgentConfig::fromJson(cfg.toJson());
    EXPECT_EQ(back.maxTurnTokens, 5000);
    EXPECT_EQ(back.maxTurnSeconds, 2.5);
}

TEST(RunBudgetConfig, NegativeNanInfiniteAndHugeValuesAreRefused) {
    const double bad[] = {-1.0, -1e-9, std::nan(""), std::numeric_limits<double>::infinity(),
                          -std::numeric_limits<double>::infinity(), 1e9 + 1, 1e300};
    for (const double s : bad) {
        AgentConfig cfg;
        cfg.maxTurnSeconds = s;
        EXPECT_THROW(cfg.validate(), std::invalid_argument) << s;
    }
    AgentConfig cfg;
    cfg.maxTurnTokens = -1;
    EXPECT_THROW(cfg.validate(), std::invalid_argument);
    cfg.maxTurnTokens = (std::numeric_limits<long long>::min)();
    EXPECT_THROW(cfg.validate(), std::invalid_argument);
    cfg.maxTurnTokens = (std::numeric_limits<long long>::max)();
    cfg.maxTurnSeconds = 1e9;
    EXPECT_NO_THROW(cfg.validate());
    EXPECT_THROW(AgentConfig::fromJson(json{{"maxTurnTokens", -5}}), std::invalid_argument);
    EXPECT_ANY_THROW(AgentConfig::fromJson(json{{"maxTurnSeconds", "ten"}}));
}

TEST(RunBudgetConfig, ABadBudgetIsRefusedBeforeAnyRequest) {
    bench::MockLlmServer mock;
    AgentConfig bad = cfgFor(mock);
    bad.maxTurnSeconds = -3;
    EXPECT_THROW(BudgetAgent{bad}, std::invalid_argument);
    bad.maxTurnSeconds = 0;
    bad.maxTurnTokens = -1;
    EXPECT_THROW(BudgetAgent{bad}, std::invalid_argument);

    BudgetAgent agent(cfgFor(mock));
    agent.initForTest();
    EXPECT_THROW(agent.setConfig(bad), std::invalid_argument);
    EXPECT_EQ(agent.config().maxTurnTokens, 0) << "a refused config leaves the old one";
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST(RunBudgetFuzz, ValidationAcceptsExactlyTheInRangeValues) {
    std::mt19937_64 rng(20261203);
    std::uniform_real_distribution<double> wide(-2e9, 2e9);
    std::uniform_int_distribution<int> pick(0, 9);
    for (int i = 0; i < 5000; ++i) {
        AgentConfig cfg;
        const int kind = pick(rng);
        double s = kind == 0   ? std::nan("")
                   : kind == 1 ? std::numeric_limits<double>::infinity()
                   : kind == 2 ? std::numeric_limits<double>::denorm_min()
                   : kind == 3 ? -std::numeric_limits<double>::denorm_min()
                   : kind < 6  ? std::ldexp(static_cast<double>(rng() % 1000), static_cast<int>(rng() % 64) - 32)
                               : wide(rng);
        long long t = static_cast<long long>(rng());
        if (pick(rng) < 5) t = static_cast<long long>(rng() % 100000);
        cfg.maxTurnSeconds = s;
        cfg.maxTurnTokens = t;
        const bool ok = s >= 0.0 && s <= 1e9 && t >= 0;
        if (ok) {
            EXPECT_NO_THROW(cfg.validate()) << s << " " << t;
        } else {
            EXPECT_THROW(cfg.validate(), std::invalid_argument) << s << " " << t;
        }
    }
}

// ---- tokens ----

TEST(RunBudgetTokens, ABudgetOfOneTokenStopsBeforeTheSecondCall) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "add", {{"a", 1}, {"b", 2}}, 10, 5));
    mock.pushResponse(answer("3", 10, 1));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 1;
    BudgetAgent agent(cfg);
    agent.initForTest();

    const json r = agent.processQuery("add them");
    EXPECT_EQ(r["status"], "incomplete") << r.dump();
    EXPECT_EQ(r["stop_reason"], "token_limit_reached");
    EXPECT_EQ(r["result"], "[Stopped at the turn's token limit of 1 after 1 step(s)]");
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"add"})) << "the crossing reply's call still runs";
    EXPECT_EQ(mock.requestCount(), 1) << "no further model call, not even a closing one";
    EXPECT_EQ(r["usage"]["total_tokens"], 15);
    EXPECT_FALSE(agent.isCancelled()) << "the budget does not outlive its turn";
}

TEST(RunBudgetTokens, AnAnswerThatReachesTheBudgetExactlyStands) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "add", {{"a", 1}}, 50, 10));
    mock.pushResponse(answer("done", 30, 10));  // 100 in all: exactly the budget
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 100;
    BudgetAgent agent(cfg);
    agent.initForTest();

    const json r = agent.processQuery("go");
    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(r["result"], "done");
    EXPECT_FALSE(r.contains("stop_reason"));
}

TEST(RunBudgetTokens, ABudgetSpentOnTheLastStepSkipsTheClosingCall) {
    for (const bool budgeted : {false, true}) {
        bench::MockLlmServer mock;
        mock.pushResponse(call("c1", "add", {{"a", 1}}, 50, 10));
        mock.pushResponse(call("c2", "add", {{"a", 2}}, 30, 10));
        mock.pushResponse(answer("closing words", 5, 5));
        AgentConfig cfg = cfgFor(mock);
        cfg.maxSteps = 2;
        if (budgeted) cfg.maxTurnTokens = 100;
        BudgetAgent agent(cfg);
        agent.initForTest();

        const json r = agent.processQuery("go");
        if (budgeted) {
            EXPECT_EQ(r["stop_reason"], "token_limit_reached") << r.dump();
            EXPECT_EQ(r["status"], "incomplete");
            EXPECT_EQ(mock.requestCount(), 2);
        } else {
            EXPECT_EQ(r["stop_reason"], "step_limit") << r.dump();
            EXPECT_EQ(mock.requestCount(), 3) << "without a budget the step limit asks for a closing answer";
        }
    }
}

TEST(RunBudgetTokens, AServerThatCountsNoTokensIsWarnedAboutOnce) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "add", {{"a", 1}}));
    mock.pushResponse(call("c2", "add", {{"a", 2}}));
    mock.pushResponse(answer("done"));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 10;
    BudgetAgent agent(cfg);
    agent.initForTest();
    const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);

    const json r = agent.processQuery("go");
    EXPECT_EQ(r["status"], "success") << "the limit can't be kept, so the turn runs";
    int told = 0;
    for (const auto& w : console->warnings()) told += w.find("reports no token counts") != std::string::npos;
    EXPECT_EQ(told, 1);
}

TEST(RunBudgetTokens, EveryTurnStartsWithTheWholeBudget) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 100;
    cfg.maxHistoryMessages = 6;
    BudgetAgent agent(cfg);
    agent.initForTest();
    for (int i = 0; i < 60; ++i) {
        mock.pushResponse(call("c" + std::to_string(i), "add", {{"a", i}}, 40, 10));
        mock.pushResponse(answer("done", 30, 10));  // 90 a turn: two turns' worth would trip it
        const json r = agent.processQuery("turn " + std::to_string(i));
        ASSERT_EQ(r["status"], "success") << "turn " << i << ": " << r.dump();
    }
}

TEST(RunBudgetFuzz, TheTokenStopFallsExactlyWhereTheBudgetIsSpent) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.maxHistoryMessages = 4;
    BudgetAgent agent(cfg);
    agent.initForTest();
    std::mt19937 rng(7);
    for (int iter = 0; iter < 300; ++iter) {
        mock.clearQueue();
        const int calls = static_cast<int>(rng() % 5);
        std::vector<int> spend;
        for (int i = 0; i <= calls; ++i) {
            const int prompt = static_cast<int>(rng() % 50), completion = static_cast<int>(rng() % 20);
            spend.push_back(prompt + completion);
            mock.pushResponse(i < calls ? call("c" + std::to_string(i), "add", {{"a", iter * 10 + i}}, prompt, completion)
                                        : answer("done", prompt, completion));
        }
        const long long budget = rng() % 4 == 0 ? 0 : static_cast<long long>(rng() % 200) + 1;
        cfg.maxTurnTokens = budget;
        agent.setConfig(cfg);

        long long used = 0;
        int made = 0;
        bool stopped = false;
        for (int i = 0; i <= calls; ++i) {
            if (budget > 0 && used >= budget) {
                stopped = true;
                break;
            }
            ++made;
            used += spend[static_cast<size_t>(i)];
        }
        const json r = agent.processQuery("go " + std::to_string(iter));
        const std::string where = "iteration " + std::to_string(iter) + ": " + r.dump();
        ASSERT_EQ(r["llm_calls"], made) << where;
        if (stopped) {
            ASSERT_EQ(r["status"], "incomplete") << where;
            ASSERT_EQ(r["stop_reason"], "token_limit_reached") << where;
        } else {
            ASSERT_EQ(r["status"], "success") << where;
            ASSERT_FALSE(r.contains("stop_reason")) << where;
        }
    }
}

// ---- wall clock ----

TEST(RunBudgetTime, TheLimitEndsAModelCallInFlight) {
    bench::MockLlmServer mock;
    HeldReply held;
    mock.holdNextResponse(held.future);
    mock.pushResponse(answer("second turn"));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 0.3;
    BudgetAgent agent(cfg);
    agent.initForTest();

    const auto t0 = std::chrono::steady_clock::now();
    const json r = agent.processQuery("think forever");
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    EXPECT_LT(took, 5.0);
    EXPECT_EQ(r["status"], "incomplete") << r.dump();
    EXPECT_EQ(r["stop_reason"], "time_limit_reached");
    EXPECT_EQ(r["result"], "[Stopped at the turn's time limit of 0.3 s after 1 step(s)]");
    ASSERT_FALSE(agent.history().empty());
    EXPECT_EQ(agent.history().back().role, MessageRole::ASSISTANT);
    EXPECT_NE(agent.history().back().content.find("stopped at its run limit"), std::string::npos)
        << "the next turn is not left to carry out the stopped request";
    held.let();

    // The next turn has the whole limit again.
    const json next = agent.processQuery("are you there?");
    EXPECT_EQ(next["status"], "success") << next.dump();
    EXPECT_EQ(next["result"], "second turn");
}

// Limits here leave room for a model call: a mock round trip takes ~160 ms on Linux CI.
TEST(RunBudgetTime, TheLimitPassingDuringAToolStopsTheTurnOnceTheToolReturns) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object()));
    mock.pushResponse(answer("never asked"));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.napMs = 1500;

    const json r = agent.processQuery("nap");
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"nap"}));
    EXPECT_EQ(r["stop_reason"], "time_limit_reached") << r.dump();
    EXPECT_EQ(r["status"], "incomplete");
    EXPECT_EQ(mock.requestCount(), 1) << "no model call after the limit";
}

// The limit passes after a reply written as text is read and before its tool runs.
TEST(RunBudgetTime, TheLimitPassingBeforeATextToolCallIsNotASuccess) {
    struct SlowConsole : SilentConsole {
        void printThought(const std::string&) override { std::this_thread::sleep_for(std::chrono::milliseconds(2500)); }
    };
    bench::MockLlmServer mock;
    mock.pushResponse(answer(R"({"thought":"add them","tool":"add","tool_args":{"a":2,"b":3}})"));
    AgentConfig cfg = cfgFor(mock);
    cfg.nativeToolCalls = NativeToolCalls::Never;
    cfg.maxTurnSeconds = 2.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.setOutputHandler(std::make_unique<SlowConsole>());

    const json r = agent.processQuery("add 2 and 3");
    EXPECT_TRUE(agent.executed.empty());
    EXPECT_EQ(r["stop_reason"], "time_limit_reached") << r.dump();
    EXPECT_EQ(r["status"], "incomplete") << r.dump();
}

TEST(RunBudgetTime, AFastTurnIsNotRelabelled) {
    bench::MockLlmServer mock;
    mock.pushResponse(answer("Quick."));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 60;
    BudgetAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("be quick");
    EXPECT_EQ(r["status"], "success");
    EXPECT_FALSE(r.contains("stop_reason"));
}

// ---- helpers: their tokens are the turn's ----

namespace {
// Runs a second agent's turn from inside `parent`'s nap tool, the way delegate_task runs a helper.
void runHelperDuringNap(BudgetAgent& parent, bench::MockLlmServer& mock, bool counted) {
    parent.duringNap = [&mock, counted](BudgetAgent& self) {
        BudgetAgent helper(cfgFor(mock));
        helper.initForTest();
        if (counted) helper.countTokensToward(self);
        EXPECT_EQ(helper.processQuery("look it up")["status"], "success");
    };
}
}  // namespace

TEST(RunBudgetHelpers, AHelpersModelCallsCountTowardTheTurnThatRunsIt) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object(), 10, 5));
    mock.pushResponse(answer("the helper's answer", 400, 100));
    mock.pushResponse(answer("never asked"));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 200;
    BudgetAgent agent(cfg);
    agent.initForTest();
    runHelperDuringNap(agent, mock, true);

    const json r = agent.processQuery("go");
    EXPECT_EQ(r["stop_reason"], "token_limit_reached") << r.dump();
    EXPECT_EQ(mock.requestCount(), 2) << "the helper's 500 tokens spent the parent's 200";
}

TEST(RunBudgetHelpers, AnAgentThatIsNotCountedLeavesTheTurnsBudgetAlone) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object(), 10, 5));
    mock.pushResponse(answer("the helper's answer", 400, 100));
    mock.pushResponse(answer("done", 10, 5));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 200;
    BudgetAgent agent(cfg);
    agent.initForTest();
    runHelperDuringNap(agent, mock, false);

    const json r = agent.processQuery("go");
    EXPECT_EQ(r["status"], "success") << r.dump();
    EXPECT_EQ(mock.requestCount(), 3);
}

TEST(RunBudgetHelpers, HelpersOnManyThreadsAreCountedExactly) {
    constexpr int kHelpers = 8, kTurns = 20;
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object()));
    for (int i = 0; i < kHelpers * kTurns; ++i) mock.pushResponse(answer("ok", 3, 2));
    mock.pushResponse(answer("never asked"));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = kHelpers * kTurns * 5;  // spent by the last helper call, not one sooner
    BudgetAgent agent(cfg);
    agent.initForTest();
    std::atomic<int> spentEarly{0};
    agent.duringNap = [&](BudgetAgent& self) {
        std::vector<std::thread> threads;
        for (int h = 0; h < kHelpers; ++h) {
            threads.emplace_back([&] {
                BudgetAgent helper(cfgFor(mock));
                helper.initForTest();
                helper.countTokensToward(self);
                for (int k = 0; k < kTurns; ++k) {
                    if (self.tokenBudgetSpent()) ++spentEarly;
                    helper.processQuery("again");
                }
            });
        }
        for (auto& th : threads) th.join();
        EXPECT_TRUE(self.tokenBudgetSpent());
    };

    const json r = agent.processQuery("go");
    EXPECT_EQ(spentEarly.load(), 0) << "no helper saw the budget spent before the last token";
    EXPECT_EQ(r["stop_reason"], "token_limit_reached") << r.dump();
    EXPECT_EQ(mock.requestCount(), 1 + kHelpers * kTurns);
}

// ---- why a stop: stopReason() and what a stopped tool is told ----

namespace {
std::string toolMessages(const Agent& agent) {
    std::string all;
    for (const auto& m : agent.history()) {
        if (m.role == MessageRole::TOOL) all += m.content + "\n";
    }
    return all;
}
bool has(const std::string& text, const std::string& part) { return text.find(part) != std::string::npos; }
}  // namespace

TEST(RunBudgetStopReason, NamesTheUserTheClockOrTheTokensAndNothingWhenIdle) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    EXPECT_EQ(agent.stopReason(), "");

    std::string during;
    agent.napMs = 1500;
    agent.duringNap = [&during](BudgetAgent& a) { during = a.stopReason(); };
    mock.pushResponse(call("c1", "nap", json::object()));
    agent.processQuery("nap");
    EXPECT_EQ(during, "time_limit_reached");
    EXPECT_EQ(agent.stopReason(), "") << "the limit was the turn's";

    cfg.maxTurnSeconds = 0;
    cfg.maxTurnTokens = 10;
    agent.setConfig(cfg);
    agent.napMs = 0;
    agent.duringNap = [&during](BudgetAgent& a) {
        during = a.stopReason();
        EXPECT_TRUE(a.tokenBudgetSpent());
        during += "," + a.stopReason();
    };
    mock.pushResponse(call("c2", "nap", json::object(), 10, 5));
    agent.processQuery("nap");
    EXPECT_EQ(during, ",token_limit_reached") << "named once something asked whether the tokens were spent";

    agent.setCancelCheck([] { return true; });
    EXPECT_EQ(agent.stopReason(), "cancelled");
}

TEST(RunBudgetStopReason, AToolStoppedByTheTimeLimitIsToldItWasNotTheUser) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "hold", json::object()));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();

    const json r = agent.processQuery("hold");
    EXPECT_EQ(r["stop_reason"], "time_limit_reached") << r.dump();
    const std::string told = toolMessages(agent);
    EXPECT_TRUE(has(told, "\"cancelled\":true")) << told;
    EXPECT_TRUE(has(told, "\"stop_reason\":\"time_limit_reached\"")) << told;
    EXPECT_TRUE(has(told, "The turn reached its time limit; the user did not stop it.")) << told;
}

TEST(RunBudgetStopReason, AToolTheUserStoppedCarriesNoBudgetReason) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "hold", json::object()));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 600;
    cfg.maxTurnTokens = 1000000;
    BudgetAgent agent(cfg);
    agent.initForTest();
    // The user's stop lands while the tool waits, as a time limit would.
    const auto stopAt = std::chrono::steady_clock::now() + std::chrono::milliseconds(1000);
    agent.setCancelCheck([stopAt] { return std::chrono::steady_clock::now() >= stopAt; });

    const json r = agent.processQuery("hold");
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    const std::string told = toolMessages(agent);
    EXPECT_TRUE(has(told, "\"cancelled\":true")) << told;
    EXPECT_FALSE(has(told, "stop_reason")) << told;
    EXPECT_FALSE(has(told, "stopped_by")) << told;
}

TEST(RunBudgetStopReason, AToolThatWasNotStoppedIsLeftAsItIs) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object()));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.napMs = 1500;

    agent.processQuery("nap");
    const std::string told = toolMessages(agent);
    EXPECT_TRUE(has(told, "\"ok\":true")) << told;
    EXPECT_FALSE(has(told, "stopped_by")) << "the nap finished; only the turn stopped: " << told;
}

// ---- a user's cancel and the budget ----

TEST(RunBudgetCancel, ACancelSeenAtTheSameCheckAsTheBudgetWins) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "add", {{"a", 1}}, 10, 5));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnTokens = 1;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.setCancelCheck([&] { return mock.requestCount() >= 1; });

    const json r = agent.processQuery("go");
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    EXPECT_FALSE(r.contains("stop_reason"));
    EXPECT_EQ(r["result"], "[Cancelled after 1 step(s)]");
}

// gaiacpp -p stops itself when an action needs approval; nobody cancelled it.
TEST(RunBudgetCancel, OnlyAWatchedRunSaysTheUserCancelled) {
    for (const bool headless : {false, true}) {
        bench::MockLlmServer mock;
        mock.pushResponse(call("c1", "add", {{"a", 1}}, 10, 5));
        AgentConfig cfg = cfgFor(mock);
        cfg.headless = headless;
        BudgetAgent agent(cfg);
        agent.initForTest();
        const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);
        agent.setCancelCheck([&] { return mock.requestCount() >= 1; });

        EXPECT_EQ(agent.processQuery("go")["status"], "cancelled");
        const auto said = console->warnings();
        ASSERT_EQ(said.size(), 1u) << "headless: " << headless;
        EXPECT_EQ(said[0], headless ? "Stopped early" : "Cancelled by user");
    }
}

TEST(RunBudgetCancel, ABudgetSeenBeforeTheCancelWins) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object()));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.napMs = 1500;
    agent.duringNap = [](BudgetAgent& a) {
        EXPECT_TRUE(a.isCancelled()) << "the limit has passed";
        a.requestCancel();  // the user's stop lands after the budget was seen
    };

    const json r = agent.processQuery("nap");
    EXPECT_EQ(r["status"], "incomplete") << r.dump();
    EXPECT_EQ(r["stop_reason"], "time_limit_reached");
}

TEST(RunBudgetCancel, ACancelSeenBeforeTheBudgetWins) {
    bench::MockLlmServer mock;
    mock.pushResponse(call("c1", "nap", json::object()));
    AgentConfig cfg = cfgFor(mock);
    cfg.maxTurnSeconds = 1.0;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.napMs = 1500;
    agent.duringNap = [](BudgetAgent& a) { a.requestCancel(); };

    const json r = agent.processQuery("nap");
    EXPECT_EQ(r["status"], "cancelled") << r.dump();
    EXPECT_FALSE(r.contains("stop_reason"));
}

TEST(RunBudgetStress, RacingCancelsAndLimitsAlwaysReportOneConsistentReason) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.maxHistoryMessages = 6;
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.napMs = 4;
    std::mt19937 rng(424242);
    int outcomes[3] = {0, 0, 0};
    for (int iter = 0; iter < 120; ++iter) {
        mock.clearQueue();
        for (int i = 0; i < 4; ++i) mock.pushResponse(call("c" + std::to_string(i), "nap", {{"n", iter * 10 + i}}));
        mock.pushResponse(answer("done"));
        // Every fifth turn has room to finish, so all three endings are seen.
        const bool roomy = iter % 5 == 0;
        cfg.maxTurnSeconds = roomy ? 30.0 : (1 + rng() % 120) / 1000.0;
        agent.setConfig(cfg);
        const int cancelAfterMs = static_cast<int>(rng() % 160);
        std::thread canceller([&agent, cancelAfterMs, roomy] {
            if (roomy) return;
            std::this_thread::sleep_for(std::chrono::milliseconds(cancelAfterMs));
            agent.requestCancel();
        });
        const json r = agent.processQuery("go " + std::to_string(iter));
        canceller.join();
        const std::string where = "iteration " + std::to_string(iter) + ": " + r.dump();
        const std::string status = r["status"];
        const std::string result = r["result"];
        if (status == "cancelled") {
            ++outcomes[0];
            ASSERT_FALSE(r.contains("stop_reason")) << where;
            // A reply that lands as the stop does is kept, as before.
            ASSERT_TRUE(startsWith(result, "[Cancelled after") || result == "done") << where;
        } else if (r.value("stop_reason", "") == "time_limit_reached") {
            ++outcomes[1];
            ASSERT_EQ(status, "incomplete") << where;
            ASSERT_TRUE(startsWith(result, "[Stopped at the turn's time limit")) << where;
        } else {
            ++outcomes[2];
            ASSERT_EQ(status, "success") << where;
            ASSERT_EQ(result, "done") << where;
            ASSERT_FALSE(r.contains("stop_reason")) << where;
        }
    }
    std::cout << "cancelled " << outcomes[0] << ", time limit " << outcomes[1] << ", finished " << outcomes[2]
              << "\n";
    EXPECT_GE(outcomes[2], 24) << "a turn with room to finish was stopped";
}

// ---- Auto tool-calling detection that gets no answer ----

TEST(AutoToolCallingNotice, AServerAnsweringNoProbeIsToldOncePerModel) {
    bench::MockLlmServer mock;
    mock.setModelsList("not a catalog");  // and no /models/<id>; a Lemonade URL is never asked for /props
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "some-third-party-model";
    BudgetAgent agent(cfg);
    agent.initForTest();
    const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);

    testing::internal::CaptureStderr();
    agent.processQuery("one", 1);
    agent.processQuery("two", 1);
    agent.setModel("another-unlisted-model");
    agent.processQuery("three", 1);
    const std::string err = testing::internal::GetCapturedStderr();

    std::vector<std::string> told;
    for (const auto& w : console->warnings()) {
        if (w.find("didn't say whether") != std::string::npos) told.push_back(w);
    }
    ASSERT_EQ(told.size(), 2u) << "once per model, not every turn";
    EXPECT_NE(told[0].find("didn't say whether some-third-party-model takes native tool calls"), std::string::npos);
    EXPECT_NE(told[0].find(mock.baseUrl()), std::string::npos) << told[0];
    EXPECT_NE(told[0].find("nativeToolCalls"), std::string::npos) << "names the setting that decides it";
    EXPECT_NE(told[1].find("another-unlisted-model"), std::string::npos) << told[1];
    EXPECT_EQ(err.find("didn't say whether"), std::string::npos) << "through the output handler, not stderr";
    EXPECT_EQ(err.find("[agent] no model details"), std::string::npos) << "each probe's error only under debug";
    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("tools")) << "behaviour is unchanged";
}

TEST(AutoToolCallingNotice, UnderJsonEventsTheNoticeIsAnEventAndStdoutStaysJson) {
    bench::MockLlmServer mock;
    mock.setModelsList("not a catalog");
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "some-third-party-model";
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.setOutputHandler(std::make_unique<JsonEventOutputHandler>());

    testing::internal::CaptureStdout();
    agent.processQuery("one", 1);
    const std::string out = testing::internal::GetCapturedStdout();

    bool seen = false;
    std::istringstream lines(out);
    for (std::string line; std::getline(lines, line);) {
        if (line.empty()) continue;
        const json event = json::parse(line, nullptr, false);
        ASSERT_FALSE(event.is_discarded()) << "a stdout line that is not an event: " << line;
        seen = seen || event.value("message", "").find("didn't say whether") != std::string::npos;
    }
    EXPECT_TRUE(seen) << out;
}

TEST(AutoToolCallingNotice, DebugAlsoNamesTheModelDetailsFailure) {
    bench::MockLlmServer mock;
    mock.setModelsList("not a catalog");
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "some-third-party-model";
    cfg.debug = true;
    BudgetAgent agent(cfg);
    agent.initForTest();

    testing::internal::CaptureStderr();
    agent.processQuery("one", 1);
    const std::string err = testing::internal::GetCapturedStderr();
    EXPECT_NE(err.find("[agent] no model details at " + mock.baseUrl()), std::string::npos) << err;
}

namespace {
const char* const kNotAdvertised = "answered without advertising native tool calls for ";

std::string catalogOf(const std::string& modelId, bool toolCalling) {
    json model = {{"id", modelId}, {"labels", toolCalling ? json::array({"tool-calling"}) : json::array({"vision"})}};
    return json{{"object", "list"}, {"data", json::array({model})}}.dump();
}

std::vector<std::string> notices(const bench::RecordingConsole* console) {
    std::vector<std::string> told;
    for (const auto& w : console->warnings()) {
        if (w.find(kNotAdvertised) != std::string::npos || w.find("didn't say whether") != std::string::npos) {
            told.push_back(w);
        }
    }
    return told;
}
}  // namespace

TEST(AutoToolCallingNotice, AServerThatAdvertisesToolCallsOrAnExplicitSettingSaysNothing) {
    for (const NativeToolCalls mode : {NativeToolCalls::Auto, NativeToolCalls::Never, NativeToolCalls::Always}) {
        bench::MockLlmServer mock;
        const bool settled = mode != NativeToolCalls::Auto;
        // An explicit setting is never second-guessed, whatever the server would have said.
        mock.setModelsList(settled ? std::string("not a catalog") : catalogOf("some-third-party-model", true));
        AgentConfig cfg = cfgFor(mock);
        cfg.modelId = "some-third-party-model";
        cfg.nativeToolCalls = mode;
        BudgetAgent agent(cfg);
        agent.initForTest();
        const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);

        agent.processQuery("one", 1);
        EXPECT_TRUE(notices(console).empty()) << notices(console)[0];
        EXPECT_EQ(json::parse(mock.receivedBodies().back()).contains("tools"), mode != NativeToolCalls::Never);
    }
}

TEST(AutoToolCallingNotice, AServerAnsweringWithoutTheLabelIsToldOncePerModelAndKeepsTheTextProtocol) {
    // Listed without the label, and not listed at all: both are an answer, and both are kept.
    for (const bool listed : {true, false}) {
        bench::MockLlmServer mock;
        if (listed) mock.setModelsList(catalogOf("some-third-party-model", false));
        AgentConfig cfg = cfgFor(mock);
        cfg.modelId = "some-third-party-model";
        BudgetAgent agent(cfg);
        agent.initForTest();
        const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);

        testing::internal::CaptureStderr();
        agent.processQuery("one", 1);
        agent.processQuery("two", 1);
        agent.processQuery("three", 1);
        agent.setModel("another-unlisted-model");
        agent.processQuery("four", 1);
        agent.setModel("some-third-party-model");
        agent.processQuery("five", 1);
        const std::string err = testing::internal::GetCapturedStderr();

        const std::vector<std::string> told = notices(console);
        ASSERT_EQ(told.size(), 2u) << "once per model, not every turn, and not again on the way back";
        EXPECT_NE(told[0].find(mock.baseUrl() + " " + kNotAdvertised + "some-third-party-model"), std::string::npos)
            << told[0];
        EXPECT_NE(told[0].find("JSON text protocol"), std::string::npos) << "says what happens instead";
        EXPECT_NE(told[0].find("set nativeToolCalls to always"), std::string::npos) << "names the override";
        EXPECT_NE(told[0].find("--native-tools always"), std::string::npos) << told[0];
        EXPECT_EQ(told[0].find("does not"), std::string::npos) << "what the server said, not a fact about the model";
        EXPECT_NE(told[1].find("another-unlisted-model"), std::string::npos) << told[1];
        EXPECT_EQ(err.find(kNotAdvertised), std::string::npos) << "through the output handler, not stderr";
        for (const auto& body : mock.receivedBodies()) EXPECT_FALSE(json::parse(body).contains("tools"));
    }
}

TEST(AutoToolCallingNotice, AModelInTheRegistryIsNeverAskedAbout) {
    bench::MockLlmServer mock;  // its catalog doesn't list the model, which the registry already knows
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    BudgetAgent agent(cfg);
    agent.initForTest();
    const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);
    agent.processQuery("one", 1);
    EXPECT_TRUE(notices(console).empty()) << notices(console)[0];
}

TEST(AutoToolCallingNotice, UnderJsonEventsTheUnlabelledNoticeIsAnEventToo) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "some-third-party-model";
    BudgetAgent agent(cfg);
    agent.initForTest();
    agent.setOutputHandler(std::make_unique<JsonEventOutputHandler>());

    testing::internal::CaptureStdout();
    agent.processQuery("one", 1);
    const std::string out = testing::internal::GetCapturedStdout();

    int seen = 0;
    std::istringstream lines(out);
    for (std::string line; std::getline(lines, line);) {
        if (line.empty()) continue;
        const json event = json::parse(line, nullptr, false);
        ASSERT_FALSE(event.is_discarded()) << "a stdout line that is not an event: " << line;
        seen += event.value("message", "").find(kNotAdvertised) != std::string::npos;
    }
    EXPECT_EQ(seen, 1) << out;
}

TEST(AutoToolCallingNoticeStress, AgentsSharingNothingEachSayItOnce) {
    std::atomic<int> wrong{0};
    std::vector<std::thread> threads;
    for (int t = 0; t < 8; ++t) {
        threads.emplace_back([&wrong, t] {
            bench::MockLlmServer mock;
            if (t % 2 == 0) mock.setModelsList("not a catalog");  // half get no answer at all
            AgentConfig cfg = cfgFor(mock);
            cfg.modelId = "third-party-" + std::to_string(t);
            BudgetAgent agent(cfg);
            agent.initForTest();
            const bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);
            for (int i = 0; i < 25; ++i) agent.processQuery("turn " + std::to_string(i), 1);
            const std::vector<std::string> told = notices(console);
            const char* expected = t % 2 == 0 ? "didn't say whether" : kNotAdvertised;
            if (told.size() != 1 || told[0].find(expected) == std::string::npos ||
                told[0].find(cfg.modelId) == std::string::npos || told[0].find(mock.baseUrl()) == std::string::npos) {
                ++wrong;
            }
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_EQ(wrong.load(), 0);
}

// ---- A hosted model's window, asked once ----

namespace {
struct NoGaiaConfig {
    testsupport::EnvGuard file{"GAIA_CONFIG_FILE"};
    NoGaiaConfig() {
        file.set((std::filesystem::temp_directory_path() / "gaia-run-budget-no-config" / "config.json").u8string());
    }
};
}  // namespace

TEST(AgentHostedContextWindow, TheCatalogueIsAskedOncePerModel) {
    NoGaiaConfig noCap;
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[
        {"id":"venice.big","recipe":"cloud","cloud_provider":"venice","max_context_window":200000},
        {"id":"venice.small","recipe":"cloud","cloud_provider":"venice","max_context_window":32768}]})");
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "venice.big";
    BudgetAgent agent(cfg);
    agent.initForTest();
    const int before = mock.modelsRequestCount();

    EXPECT_EQ(agent.hostedContextWindow(cfg), 200000);
    EXPECT_EQ(agent.hostedContextWindow(cfg), 200000);
    EXPECT_EQ(agent.resolveCloudProvider(cfg), "venice");
    EXPECT_EQ(mock.modelsRequestCount() - before, 1) << "one lookup serves every later step and the provider";

    cfg.modelId = "venice.small";
    EXPECT_EQ(agent.hostedContextWindow(cfg), 32768) << "a provider's 32K is not raised to 131072";
    cfg.modelId = "venice.missing";
    EXPECT_EQ(agent.hostedContextWindow(cfg), 131072);
    EXPECT_EQ(agent.hostedContextWindow(cfg), 131072);
    EXPECT_EQ(mock.modelsRequestCount() - before, 3) << "once for each model";
}

TEST(AgentHostedContextWindow, AServerThatCannotSayIsNotAskedEveryStep) {
    NoGaiaConfig noCap;
    bench::MockLlmServer mock;
    mock.setModelsList("not a catalog");
    AgentConfig cfg = cfgFor(mock);
    cfg.modelId = "fireworks.some-model";
    BudgetAgent agent(cfg);
    agent.initForTest();
    const int before = mock.modelsRequestCount();
    for (int i = 0; i < 3; ++i) EXPECT_EQ(agent.hostedContextWindow(cfg), 131072);
    EXPECT_EQ(mock.modelsRequestCount() - before, 1);
}
