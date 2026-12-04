// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Fourth red team: what the third round's fixes added (bounded reads in the automation and
// memory stores, the tools dropped before an MCP connect, the environment check in
// ProcessRunner::run, the typed AgentConfig keys), what round three saw and did not test, and
// the gaiacpp binary under hostile load. Every test is bounded by a watchdog.
//
// DEFECTS FOUND, NONE FIXED: the two tests marked DEFECT fail by design until it is fixed; the
// control passes.
//
//  1 [wrong behaviour] An event posted to an agent after another agent adopted its events is
//               accepted (postEvent returns true) and then lost. EventInbox::adopt() empties the
//               old queue and records the heir (agent_events.cpp:84-97), and a turn still running
//               on the old agent hands what it holds to that heir (closeTurn, :156-160), but
//               post() never looks at heir_ (:57-73): the event is queued on the replaced inbox,
//               where no turn will read it, and is dropped when the old agent is destroyed
//               (close(), :176-179). postEvent()'s contract is true = queued for a turn, false =
//               full or gone, and eventInbox() is offered to background work that outlives an
//               agent, so a job that finishes between the replacement and the old agent's
//               destruction, or during the last step of a turn still running on the old agent,
//               loses its result in silence. An embedder's risk: the sidecar holds one lock over
//               the post and the rebuild, and --stdio never replaces its agent.
//               RedTeam4Events.AnEventPostedToAReplacedAgentIsRefusedOrReachesItsReplacement,
//               RedTeam4Events.AnEventPostedDuringTheLastStepOfAReplacedAgentsTurnIsRefusedOrReachesItsReplacement

#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include <gaia/agent.h>
#include <gaia/agent_events.h>
#include <gaia/types.h>

#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

bool has(const std::string& hay, const std::string& needle) { return hay.find(needle) != std::string::npos; }

template <typename Pred>
bool waitFor(Pred pred, int ms) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
    while (!pred()) {
        if (std::chrono::steady_clock::now() >= deadline) return pred();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return true;
}

/// Ends the program when a test outlives its limit: a hang becomes a failure.
class Watchdog {
public:
    Watchdog(std::string what, int seconds) {
        thread_ = std::thread([this, what = std::move(what), seconds] {
            std::unique_lock<std::mutex> lock(mu_);
            if (cv_.wait_for(lock, std::chrono::seconds(seconds), [this] { return done_; })) return;
            std::fprintf(stderr, "\n[REDTEAM4 WATCHDOG] %s did not finish in %d s: HANG\n", what.c_str(), seconds);
            std::fflush(stderr);
            std::_Exit(97);
        });
    }
    ~Watchdog() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            done_ = true;
        }
        cv_.notify_all();
        thread_.join();
    }

private:
    std::mutex mu_;
    std::condition_variable cv_;
    bool done_ = false;
    std::thread thread_;
};

class PlainAgent : public Agent {
public:
    explicit PlainAgent(const AgentConfig& config) : Agent(config) { init(); }

protected:
    void registerTools() override {}
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

AgentConfig mockConfig(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = 4;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.nativeToolCalls = NativeToolCalls::Always;
    return cfg;
}

std::string nativeAnswer(const std::string& text) {
    return json{{"choices",
                 json::array({{{"message", {{"role", "assistant"}, {"content", text}}}, {"finish_reason", "stop"}}})},
                {"usage", {{"prompt_tokens", 50}, {"completion_tokens", 5}, {"total_tokens", 55}}}}
        .dump();
}

// Whether a turn on `agent`'s waiting events sends `mark` to the model.
bool eventsTurnCarries(PlainAgent& agent, bench::MockLlmServer& mock, const std::string& mark) {
    const size_t before = mock.receivedBodies().size();
    mock.pushResponse(nativeAnswer("noted"));
    const std::optional<json> turn = agent.processEvents();
    if (!turn) return false;  // nothing was waiting
    const std::vector<std::string> bodies = mock.receivedBodies();
    for (size_t i = before; i < bodies.size(); ++i) {
        if (has(bodies[i], mark)) return true;
    }
    return false;
}

}  // namespace

// Control: what waited on the old agent when it was replaced reaches the new agent's model.
TEST(RedTeam4Events, AnEventPostedBeforeAnAgentIsReplacedReachesItsReplacement) {
    Watchdog dog("RedTeam4Events.Control", 120);
    bench::MockLlmServer mock;
    const AgentConfig cfg = mockConfig(mock);
    auto old = std::make_unique<PlainAgent>(cfg);
    PlainAgent fresh(cfg);
    ASSERT_TRUE(old->postEvent("job", "RESULT-BEFORE-REPLACEMENT"));
    fresh.adoptEvents(*old);
    old.reset();
    EXPECT_TRUE(eventsTurnCarries(fresh, mock, "RESULT-BEFORE-REPLACEMENT"));
}

// DEFECT 1. A background job that holds the old agent (or its eventInbox()) posts after the host
// replaced it and before the old agent is destroyed. The post is accepted and the event is gone.
TEST(RedTeam4Events, AnEventPostedToAReplacedAgentIsRefusedOrReachesItsReplacement) {
    Watchdog dog("RedTeam4Events.PostAfterAdopt", 120);
    bench::MockLlmServer mock;
    const AgentConfig cfg = mockConfig(mock);
    auto old = std::make_unique<PlainAgent>(cfg);
    PlainAgent fresh(cfg);
    ASSERT_TRUE(old->postEvent("job", "RESULT-BEFORE-REPLACEMENT"));
    fresh.adoptEvents(*old);

    const std::shared_ptr<EventInbox> jobsInbox = old->eventInbox();  // what a background job keeps
    const bool accepted = jobsInbox->post("job", "RESULT-AFTER-REPLACEMENT");
    old.reset();

    // Refused: the job knows, and can post to the new agent.
    if (accepted) {
        EXPECT_TRUE(eventsTurnCarries(fresh, mock, "RESULT-AFTER-REPLACEMENT"))
            << "postEvent() returned true for an event posted to an agent whose events another agent had adopted, "
               "and no turn on either agent was ever sent it";
    }
    // After the old agent is gone the same holds: refused, or it lands with the replacement.
    const bool late = jobsInbox->post("job", "RESULT-AFTER-DESTRUCTION");
    EXPECT_EQ(eventsTurnCarries(fresh, mock, "RESULT-AFTER-DESTRUCTION"), late)
        << "a post to a destroyed agent was accepted and went nowhere";
}

// DEFECT 1, in the case adopt() documents: the old agent is replaced while its turn still runs.
// What that turn holds goes to the heir when it ends; what is posted to it during its last step
// does not.
TEST(RedTeam4Events, AnEventPostedDuringTheLastStepOfAReplacedAgentsTurnIsRefusedOrReachesItsReplacement) {
    Watchdog dog("RedTeam4Events.PostDuringLastStep", 120);
    bench::MockLlmServer mock;
    const AgentConfig cfg = mockConfig(mock);
    auto old = std::make_unique<PlainAgent>(cfg);
    PlainAgent fresh(cfg);
    mock.pushDelayedResponse(nativeAnswer("the old agent's answer"), 200, 1200);
    json ended;
    std::thread turn([&] { ended = old->processQuery("hello"); });
    ASSERT_TRUE(waitFor([&] { return mock.requestCount() >= 1; }, 10000));  // the turn is in its only model call
    fresh.adoptEvents(*old);
    const bool accepted = old->postEvent("job", "RESULT-DURING-LAST-STEP");
    turn.join();
    ASSERT_EQ(ended.value("status", ""), "success") << ended.dump();
    for (const std::string& body : mock.receivedBodies()) {
        ASSERT_FALSE(has(body, "RESULT-DURING-LAST-STEP")) << "the old turn read the event after all; the test needs a later post";
    }
    old.reset();

    if (!accepted) return;
    EXPECT_TRUE(eventsTurnCarries(fresh, mock, "RESULT-DURING-LAST-STEP"))
        << "postEvent() returned true during the last step of a turn on a replaced agent, and the event reached "
           "neither that turn nor the agent that adopted its events";
}
