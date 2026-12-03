// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaia::testing::MockLlmServer, the installed test double: it must behave like
// the in-tree bench::MockLlmServer it forwards to, through its public header only.

#include <gtest/gtest.h>

#include <atomic>
#include <future>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <gaia/agent.h>
#include <gaia/testing/mock_llm_server.h>

using gaia::json;
using gaia::testing::MockLlmServer;

namespace {

class EchoAgent : public gaia::Agent {
public:
    explicit EchoAgent(const gaia::AgentConfig& cfg) : Agent(cfg) { init(); }
    std::vector<json> calls;

protected:
    std::string getSystemPrompt() const override { return "test"; }
    void registerTools() override {
        toolRegistry().registerTool(
            "echo", "Echo",
            [this](const json& args) -> json {
                calls.push_back(args);
                return {{"status", "ok"}};
            },
            {{"text", gaia::ToolParamType::STRING, true, "Text"}});
    }
};

gaia::AgentConfig cfgFor(const MockLlmServer& mock) {
    gaia::AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // native tool calling
    cfg.maxSteps = 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

}  // namespace

TEST(GaiaTestingMock, DrivesAnAgentThroughAToolCallAndAnAnswer) {
    MockLlmServer mock;
    mock.pushResponse(gaia::testing::chatToolCall("c1", "echo", R"({"text":"hi"})"));
    mock.pushResponse(gaia::testing::chatAnswer("all done"));
    EchoAgent agent(cfgFor(mock));
    json r = agent.processQuery("go");
    EXPECT_EQ(r["result"], "all done");
    ASSERT_EQ(agent.calls.size(), 1u);
    EXPECT_EQ(agent.calls[0]["text"], "hi");
    EXPECT_EQ(mock.requestCount(), 2);
    ASSERT_EQ(mock.receivedBodies().size(), 2u);
    EXPECT_NE(mock.receivedBodies()[0].find("\"go\""), std::string::npos);
    EXPECT_GT(mock.port(), 0);
    EXPECT_EQ(mock.baseUrl(), "http://127.0.0.1:" + std::to_string(mock.port()));
}

TEST(GaiaTestingMock, AnEmptyQueueGivesTheDefaultAnswer) {
    MockLlmServer mock;
    EXPECT_FALSE(MockLlmServer::defaultAnswer().empty());
    EXPECT_TRUE(json::parse(MockLlmServer::defaultAnswer()).contains("choices"));
    EchoAgent agent(cfgFor(mock));
    json r = agent.processQuery("anything");
    EXPECT_EQ(mock.requestCount(), 1);
    EXPECT_FALSE(r["result"].get<std::string>().empty());
}

TEST(GaiaTestingMock, LoadAndHealthKnobsForward) {
    MockLlmServer mock(/*reportModelLoaded=*/false);
    mock.setLoadStatus(500);
    mock.setLoadError(R"({"error":"no room"})");
    EchoAgent agent(cfgFor(mock));
    json r = agent.processQuery("go");
    EXPECT_GE(mock.loadRequestCount(), 1);
    EXPECT_EQ(mock.requestCount(), 0) << "a refused load must not reach chat";
    EXPECT_NE(r.dump().find("no room"), std::string::npos) << r.dump();
}

// ---- Adversarial ----

TEST(GaiaTestingMock, MalformedToolArgumentsReachTheAgentAsAnError) {
    MockLlmServer mock;
    mock.pushResponse(gaia::testing::chatToolCall("c1", "echo", "{not json"));
    mock.pushResponse(gaia::testing::chatToolCall("c2", "echo", R"({"text":42})"));
    mock.pushResponse(gaia::testing::chatAnswer("gave up"));
    EchoAgent agent(cfgFor(mock));
    json r = agent.processQuery("go");
    EXPECT_TRUE(agent.calls.empty()) << "neither bad call may run the tool";
    EXPECT_EQ(r["result"], "gave up");
}

TEST(GaiaTestingMock, ErrorStatusesAndAuthHeadersForward) {
    MockLlmServer mock;
    mock.pushResponse(R"({"error":{"message":"bad model"}})", 400);
    gaia::AgentConfig cfg = cfgFor(mock);
    cfg.apiKey = "secret-key";
    EchoAgent agent(cfg);
    json r = agent.processQuery("go");
    EXPECT_NE(r.dump().find("bad model"), std::string::npos) << r.dump();
    ASSERT_FALSE(mock.receivedAuthorization().empty());
    EXPECT_EQ(mock.receivedAuthorization()[0], "Bearer secret-key");
}

TEST(GaiaTestingMock, HoldNextResponseBlocksUntilReleased) {
    MockLlmServer mock;
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    EchoAgent agent(cfgFor(mock));
    auto done = std::async(std::launch::async, [&] { return agent.processQuery("go"); });
    EXPECT_EQ(done.wait_for(std::chrono::milliseconds(200)), std::future_status::timeout);
    release.set_value();
    EXPECT_FALSE(done.get()["result"].get<std::string>().empty());
}

// ---- Stress ----

TEST(GaiaTestingMock, ManyServersStartAndStopCleanly) {
    for (int i = 0; i < 100; ++i) {
        MockLlmServer mock;
        ASSERT_GT(mock.port(), 0);
    }
}

TEST(GaiaTestingMock, ConcurrentAgentsShareOneServer) {
    MockLlmServer mock;
    constexpr int kThreads = 8, kPerThread = 10;
    mock.pushResponses(gaia::testing::chatAnswer("ok"), kThreads * kPerThread);
    std::atomic<int> answered{0};
    std::vector<std::thread> threads;
    for (int t = 0; t < kThreads; ++t) {
        threads.emplace_back([&] {
            EchoAgent agent(cfgFor(mock));
            for (int i = 0; i < kPerThread; ++i) {
                if (agent.processQuery("go")["result"] == "ok") ++answered;
            }
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_EQ(answered.load(), kThreads * kPerThread);
    EXPECT_EQ(mock.requestCount(), kThreads * kPerThread);
    EXPECT_EQ(mock.receivedBodies().size(), static_cast<size_t>(kThreads * kPerThread));
}

// ---- Fuzz ----

// Any ASCII text, quotes, backslashes and control bytes included, round-trips through
// the body builders as valid JSON carrying exactly that text.
TEST(GaiaTestingMock, FuzzBodyBuildersRoundTripArbitraryText) {
    std::mt19937 rng(20261203);
    std::uniform_int_distribution<int> len(0, 64), byte(1, 127);
    for (int i = 0; i < 3000; ++i) {
        std::string s;
        for (int n = len(rng); n > 0; --n) s.push_back(static_cast<char>(byte(rng)));
        json a = json::parse(gaia::testing::chatAnswer(s));
        ASSERT_EQ(a["choices"][0]["message"]["content"], s);
        json c = json::parse(gaia::testing::chatToolCall("id" + s, "name" + s, s));
        const json& fn = c["choices"][0]["message"]["tool_calls"][0]["function"];
        ASSERT_EQ(fn["arguments"], s);
        ASSERT_EQ(fn["name"], "name" + s);
        ASSERT_EQ(c["choices"][0]["message"]["tool_calls"][0]["id"], "id" + s);
    }
}
