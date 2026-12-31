// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <limits>
#include <gaia/agent.h>
#include <gaia/process.h>

#include <atomic>
#include <chrono>
#include <future>
#include <mutex>
#include <thread>

#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using namespace gaia;

// Helper to create ToolParameter (C++17 compatible)
static ToolParameter makeParam(const std::string& name, ToolParamType type,
                               bool required, const std::string& desc = "") {
    ToolParameter p;
    p.name = name;
    p.type = type;
    p.required = required;
    p.description = desc;
    return p;
}

// ---- Test Agent subclass with mock tools ----

class MockAgent : public Agent {
public:
    using Agent::askModelPlain;
    explicit MockAgent(const AgentConfig& config = {}) : Agent(config) {
        init();  // Must call init() to trigger registerTools() after construction
    }

    // Track tool calls for verification
    std::vector<std::pair<std::string, json>> toolCallLog;

protected:
    void registerTools() override {
        tools().registerTool("echo", "Echo back the message",
            [this](const json& args) -> json {
                toolCallLog.emplace_back("echo", args);
                return json{{"echoed", args.value("message", "")}};
            },
            {makeParam("message", ToolParamType::STRING, true, "Message")});

        tools().registerTool("add", "Add two numbers",
            [this](const json& args) -> json {
                toolCallLog.emplace_back("add", args);
                int a = args.value("a", 0);
                int b = args.value("b", 0);
                return json{{"sum", a + b}};
            },
            {
                makeParam("a", ToolParamType::INTEGER, true, "First number"),
                makeParam("b", ToolParamType::INTEGER, true, "Second number")
            });

        tools().registerTool("fail", "Always fails",
            [this](const json& args) -> json {
                toolCallLog.emplace_back("fail", args);
                return json{{"status", "error"}, {"error", "Intentional failure"}};
            });
    }

    std::string getSystemPrompt() const override {
        return "You are a test agent with echo, add, and fail tools.";
    }

public:
    // Expose tools for testing
    ToolRegistry& tools() {
        return toolRegistry();
    }
};

// ---- Tests ----

TEST(AgentTest, Construction) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    // Tools should be registered
    EXPECT_TRUE(agent.tools().hasTool("echo"));
    EXPECT_TRUE(agent.tools().hasTool("add"));
    EXPECT_TRUE(agent.tools().hasTool("fail"));
    EXPECT_TRUE(agent.tools().hasTool("read_tool_output"));
    EXPECT_EQ(agent.tools().size(), 4u);
}

TEST(AgentTest, SystemPromptComposition) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    std::string prompt = agent.systemPrompt();

    // Should contain the custom prompt
    EXPECT_TRUE(prompt.find("test agent") != std::string::npos);

    // Should contain tool descriptions
    EXPECT_TRUE(prompt.find("echo") != std::string::npos);
    EXPECT_TRUE(prompt.find("add") != std::string::npos);

    // Should contain response format
    EXPECT_TRUE(prompt.find("RESPONSE FORMAT") != std::string::npos);
}

TEST(AgentTest, DirectToolExecution) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    // Test direct tool execution through registry
    json result = agent.tools().executeTool("echo", {{"message", "hello"}});
    EXPECT_EQ(result["echoed"], "hello");

    result = agent.tools().executeTool("add", {{"a", 3}, {"b", 5}});
    EXPECT_EQ(result["sum"], 8);
}

TEST(AgentTest, ToolExecutionError) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    json result = agent.tools().executeTool("fail", json::object());
    EXPECT_EQ(result["status"], "error");
}

TEST(AgentTest, ToolNotFound) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    json result = agent.tools().executeTool("nonexistent", json::object());
    EXPECT_EQ(result["status"], "error");
    EXPECT_TRUE(result["error"].get<std::string>().find("not found") != std::string::npos);
}

TEST(AgentTest, CustomOutputHandler) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    // Set a custom silent console
    agent.setOutputHandler(std::make_unique<SilentConsole>(true));

    // Should still work
    EXPECT_TRUE(agent.tools().hasTool("echo"));
}

TEST(AgentTest, SetEnabledPlusRebuildSystemPrompt) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    // "echo(" is the formatForPrompt signature — distinct from the word "echo" in
    // the agent's custom system prompt string.
    std::string before = agent.systemPrompt();
    EXPECT_TRUE(before.find("echo(") != std::string::npos);

    // Disable echo and rebuild — formatForPrompt must no longer list it
    agent.tools().setEnabled("echo", false);
    agent.rebuildSystemPrompt();
    std::string after = agent.systemPrompt();
    EXPECT_TRUE(after.find("echo(") == std::string::npos);

    // Re-enable and rebuild — formatForPrompt must list it again
    agent.tools().setEnabled("echo", true);
    agent.rebuildSystemPrompt();
    std::string restored = agent.systemPrompt();
    EXPECT_TRUE(restored.find("echo(") != std::string::npos);
}

TEST(AgentTest, RebuildSystemPrompt) {
    AgentConfig config;
    config.silentMode = true;
    MockAgent agent(config);

    std::string prompt1 = agent.systemPrompt();

    // Add a new tool
    agent.tools().registerTool("newTool", "A new tool",
        [](const json&) -> json { return json{}; });

    // Prompt should be stale
    agent.rebuildSystemPrompt();
    std::string prompt2 = agent.systemPrompt();

    // New prompt should contain the new tool
    EXPECT_TRUE(prompt2.find("newTool") != std::string::npos);
    EXPECT_TRUE(prompt2.size() > prompt1.size());
}

// ---- Dynamic reconfiguration tests ----

TEST(AgentTest, ConfigAccessorReturnsSnapshot) {
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.maxSteps = 7;
    cfg.maxTokens = 512;
    MockAgent agent(cfg);

    AgentConfig got = agent.config();
    EXPECT_EQ(got.maxSteps, 7);
    EXPECT_EQ(got.maxTokens, 512);
}

TEST(AgentTest, SetModelUpdatesConfig) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    agent.setModel("new-model-v2");
    EXPECT_EQ(agent.config().modelId, "new-model-v2");
}

TEST(AgentTest, SetConfigAppliesNewValues) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    AgentConfig newCfg;
    newCfg.silentMode = true;
    newCfg.maxSteps = 5;
    newCfg.maxTokens = 256;
    newCfg.temperature = 0.3;
    agent.setConfig(newCfg);

    AgentConfig got = agent.config();
    EXPECT_EQ(got.maxSteps, 5);
    EXPECT_EQ(got.maxTokens, 256);
    EXPECT_DOUBLE_EQ(got.temperature, 0.3);
}

TEST(AgentTest, SetConfigRejectsInvalidValues) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    AgentConfig bad;
    bad.maxSteps = 0;  // invalid
    EXPECT_THROW(agent.setConfig(bad), std::invalid_argument);
}

TEST(AgentTest, SetMaxStepsUpdatesConfig) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    agent.setMaxSteps(3);
    EXPECT_EQ(agent.config().maxSteps, 3);
}

TEST(AgentTest, SetMaxTokensUpdatesConfig) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    agent.setMaxTokens(8192);
    EXPECT_EQ(agent.config().maxTokens, 8192);
}

TEST(AgentTest, SetTemperatureUpdatesConfig) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    agent.setTemperature(0.1);
    EXPECT_DOUBLE_EQ(agent.config().temperature, 0.1);
}

TEST(AgentTest, SetTemperatureTurnsOffCardSampling) {
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.cardSampling = true;
    MockAgent agent(cfg);

    agent.setTemperature(0.7);
    EXPECT_FALSE(agent.config().cardSampling);
}

TEST(AgentTest, SetDebugUpdatesConfig) {
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.debug = false;
    MockAgent agent(cfg);

    agent.setDebug(true);
    EXPECT_TRUE(agent.config().debug);
}

#ifndef _WIN32
// Env var override tests — POSIX only (setenv/unsetenv)

TEST(AgentTest, EnvVarGaiaMaxTokensOverridesDefault) {
    setenv("GAIA_MAX_TOKENS", "2048", 1);
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);
    unsetenv("GAIA_MAX_TOKENS");

    EXPECT_EQ(agent.config().maxTokens, 2048);
}

TEST(AgentTest, EnvVarGaiaMaxStepsOverridesDefault) {
    setenv("GAIA_MAX_STEPS", "7", 1);
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);
    unsetenv("GAIA_MAX_STEPS");

    EXPECT_EQ(agent.config().maxSteps, 7);
}

TEST(AgentTest, EnvVarGaiaMaxStepsZeroIsNoLimit) {
    setenv("GAIA_MAX_STEPS", "0", 1);
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);
    unsetenv("GAIA_MAX_STEPS");

    EXPECT_EQ(agent.config().maxSteps, (std::numeric_limits<int>::max)());
}

TEST(AgentTest, EnvVarGaiaReasoningEffortSetsTheEffort) {
    setenv("GAIA_REASONING_EFFORT", "low", 1);
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);
    unsetenv("GAIA_REASONING_EFFORT");

    EXPECT_EQ(agent.config().reasoningEffort, "low");
}

TEST(AgentTest, EnvVarGaiaModelIdOverridesDefault) {
    setenv("GAIA_MODEL_ID", "env-model", 1);
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);
    unsetenv("GAIA_MODEL_ID");

    EXPECT_EQ(agent.config().modelId, "env-model");
}
#endif

namespace {

class RecordingConsole : public SilentConsole {
public:
    void printInfo(const std::string& message) override {
        std::lock_guard<std::mutex> lock(mu_);
        infos_.push_back(message);
    }
    std::vector<std::string> infos() const {
        std::lock_guard<std::mutex> lock(mu_);
        return infos_;
    }

private:
    mutable std::mutex mu_;
    std::vector<std::string> infos_;
};

AgentConfig mockLoopConfig(const bench::MockLlmServer& mock, int maxSteps = 5) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = maxSteps;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

std::string jsonAnswer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

}  // namespace

TEST(AgentTest, APlainLocalRequestDoesNotSendBothAnEffortAndThinkingOff) {
    bench::MockLlmServer mock;
    mock.pushResponse(jsonAnswer("Short text."));
    auto cfg = mockLoopConfig(mock);
    cfg.modelId = "Qwen4-35B-A3B-GGUF";
    cfg.reasoningEffort = "high";
    MockAgent agent(cfg);
    Message request;
    request.role = MessageRole::USER;
    request.content = "Read the introduction.";
    EXPECT_EQ(agent.askModelPlain({request}, "Write a short listening script."), "Short text.");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 1u);
    const auto body = json::parse(bodies.front());
    EXPECT_FALSE(body.contains("reasoning_effort"));
    EXPECT_EQ(body.at("chat_template_kwargs").at("enable_thinking"), false);
    EXPECT_EQ(agent.config().reasoningEffort, "high");
}

TEST(AgentTest, QueueFollowupRejectedWhenIdleOrBlank) {
    AgentConfig cfg;
    cfg.silentMode = true;
    MockAgent agent(cfg);

    EXPECT_FALSE(agent.queueFollowup("hello"));
    EXPECT_FALSE(agent.queueFollowup(""));
    EXPECT_FALSE(agent.queueFollowup("   \t\n  "));
    EXPECT_EQ(agent.pendingFollowupCount(), 0u);
}

TEST(AgentTest, FollowupQueuedDuringToolStepInjectedBeforeNextLlmCall) {
    bench::MockLlmServer mock;
    mock.pushResponse(bench::kToolCall);
    mock.pushResponse(jsonAnswer("Handled both requests."));

    MockAgent agent(mockLoopConfig(mock));
    auto console = std::make_unique<RecordingConsole>();
    RecordingConsole* consolePtr = console.get();
    agent.setOutputHandler(std::move(console));

    bool queued = false;
    agent.tools().registerTool(
        "steer_hook", "Queues a follow-up while running",
        [&](const json&) -> json {
            queued = agent.queueFollowup("  also include totals  ");
            return json{{"ok", true}};
        });
    mock.clearQueue();
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"step1\",\"goal\":\"run\",\"tool\":\"steer_hook\",\"tool_args\":{}}"}}]})");
    mock.pushResponse(jsonAnswer("Handled both requests."));

    const json res = agent.processQuery("summarize sales");

    EXPECT_TRUE(queued);
    EXPECT_EQ(res["status"], "success");
    EXPECT_EQ(res["result"], "Handled both requests.");
    EXPECT_EQ(agent.pendingFollowupCount(), 0u);
    ASSERT_EQ(mock.requestCount(), 2);
    const json secondReq = json::parse(mock.receivedBodies()[1]);
    bool sawFramed = false;
    for (const auto& m : secondReq["messages"]) {
        if (m.value("role", "") == "user" &&
            m.value("content", "") == Agent::FOLLOWUP_PREAMBLE + "also include totals") {
            sawFramed = true;
        }
    }
    EXPECT_TRUE(sawFramed) << secondReq.dump();
    const auto infos = consolePtr->infos();
    EXPECT_NE(std::find(infos.begin(), infos.end(), "Picked up your follow-up: also include totals"), infos.end());
    EXPECT_FALSE(agent.queueFollowup("after turn"));
}

namespace {
class OutputConsole : public SilentConsole {
public:
    void printToolOutput(const std::vector<std::string>& lines) override {
        std::lock_guard<std::mutex> lock(mu_);
        calls_.push_back(lines);
    }
    std::vector<std::vector<std::string>> calls() const {
        std::lock_guard<std::mutex> lock(mu_);
        return calls_;
    }

private:
    mutable std::mutex mu_;
    std::vector<std::vector<std::string>> calls_;
};

bool holds(const std::vector<std::string>& lines, const std::string& needle) {
    for (const auto& line : lines) {
        if (line.find(needle) != std::string::npos) return true;
    }
    return false;
}
}  // namespace

TEST(AgentTest, ACommandsOutputReachesTheConsoleWhileItRunsMasked) {
    bench::MockLlmServer mock;
    MockAgent agent(mockLoopConfig(mock));
    auto console = std::make_unique<OutputConsole>();
    OutputConsole* consolePtr = console.get();
    agent.setOutputHandler(std::move(console));
    const std::string token = std::string("ghp_") + "abcdefghijklmnopqrstuvwxyz0123";
#ifdef _WIN32
    const std::string command = "cmd /c \"echo step 1& echo token " + token + "& ping -n 3 127.0.0.1 >nul& echo step 2\"";
#else
    const std::string command = "echo step 1; echo token " + token + "; sleep 2; echo step 2";
#endif
    agent.tools().registerTool("bash_execute", "Runs a command", [&](const json&) -> json {
        return json{{"stdout", ProcessRunner::run(command, 20000).stdout_output}};
    });
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"run\",\"goal\":\"run\",\"tool\":\"bash_execute\",\"tool_args\":{}}"}}]})");
    mock.pushResponse(jsonAnswer("Done."));

    const json res = agent.processQuery("run it");

    EXPECT_EQ(res["status"], "success");
    const auto calls = consolePtr->calls();
    ASSERT_FALSE(calls.empty());
    bool midRun = false;
    bool masked = false;
    for (const auto& lines : calls) {
        EXPECT_LE(lines.size(), 5u);
        EXPECT_FALSE(holds(lines, token)) << "a live line showed the token";
        if (holds(lines, "step 1") && !holds(lines, "step 2")) midRun = true;
        // cmd writes each echo on its own, so "step 1" may be shown before this line.
        if (holds(lines, "token [redacted]")) masked = true;
    }
    EXPECT_TRUE(midRun) << "nothing was shown before the command ended";
    EXPECT_TRUE(masked) << "the token's line was never shown masked";
}

TEST(AgentTest, FollowupQueuedDuringFinalAnswerTriggersExtraStep) {
    bench::MockLlmServer mock;
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    mock.pushResponse(jsonAnswer("Updated with follow-up."));

    MockAgent agent(mockLoopConfig(mock, 5));
    std::future<json> fut = std::async(std::launch::async, [&] { return agent.processQuery("initial ask"); });

    EXPECT_TRUE(testsupport::waitUntil([&] { return mock.requestCount() >= 1; }, "the model to be asked"));
    ASSERT_EQ(mock.requestCount(), 1);
    EXPECT_TRUE(agent.queueFollowup("also add a summary"));
    EXPECT_FALSE(agent.queueFollowup("   "));
    release.set_value();

    const json res = fut.get();
    EXPECT_EQ(res["status"], "success");
    EXPECT_EQ(res["result"], "Updated with follow-up.");
    ASSERT_EQ(mock.requestCount(), 2);
    EXPECT_NE(mock.receivedBodies()[1].find("also add a summary"), std::string::npos);
}

TEST(AgentTest, MultipleFollowupsDeliveredInOrder) {
    bench::MockLlmServer mock;
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    mock.pushResponse(jsonAnswer("All three handled."));

    MockAgent agent(mockLoopConfig(mock, 5));
    std::future<json> fut = std::async(std::launch::async, [&] { return agent.processQuery("start"); });

    EXPECT_TRUE(testsupport::waitUntil([&] { return mock.requestCount() >= 1; }, "the model to be asked"));
    ASSERT_EQ(mock.requestCount(), 1);
    ASSERT_TRUE(agent.queueFollowup("first note"));
    ASSERT_TRUE(agent.queueFollowup("second note"));
    ASSERT_TRUE(agent.queueFollowup("third note"));
    release.set_value();

    const json res = fut.get();
    EXPECT_EQ(res["status"], "success");
    ASSERT_EQ(mock.requestCount(), 2);
    const json secondReq = json::parse(mock.receivedBodies()[1]);
    std::vector<std::string> followups;
    for (const auto& m : secondReq["messages"]) {
        const std::string c = m.value("content", "");
        if (m.value("role", "") == "user" && c.rfind(Agent::FOLLOWUP_PREAMBLE, 0) == 0) {
            std::string body = c.substr(Agent::FOLLOWUP_PREAMBLE.size());
            const size_t sep = body.find("\n\nGive your complete combined answer");
            if (sep != std::string::npos) body = body.substr(0, sep);
            followups.push_back(body);
        }
    }
    EXPECT_EQ(followups, (std::vector<std::string>{"first note", "second note", "third note"}));
}

TEST(AgentTest, RequestCancelClearsPendingFollowups) {
    bench::MockLlmServer mock;
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());
    mock.pushResponse(jsonAnswer("Must not be reached."));

    MockAgent agent(mockLoopConfig(mock, 5));
    std::future<json> fut = std::async(std::launch::async, [&] { return agent.processQuery("work"); });

    EXPECT_TRUE(testsupport::waitUntil([&] { return mock.requestCount() >= 1; }, "the model to be asked"));
    ASSERT_EQ(mock.requestCount(), 1);
    ASSERT_TRUE(agent.queueFollowup("queued before cancel"));
    EXPECT_EQ(agent.pendingFollowupCount(), 1u);

    agent.requestCancel();
    EXPECT_EQ(agent.pendingFollowupCount(), 0u);
    EXPECT_FALSE(agent.queueFollowup("queued after cancel"));
    release.set_value();

    const json res = fut.get();
    EXPECT_EQ(res["status"], "cancelled");
    EXPECT_EQ(mock.requestCount(), 1);
    EXPECT_EQ(agent.pendingFollowupCount(), 0u);
}

TEST(AgentTest, AStoppedTurnDoesNotCancelRequestsMadeAfterIt) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"mock-model","downloaded":true}]})");
    mock.setModelsDelayMs(500);  // longer than the client's 100 ms cancel poll
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());

    MockAgent agent(mockLoopConfig(mock, 5));
    std::future<json> fut = std::async(std::launch::async, [&] { return agent.processQuery("work"); });
    ASSERT_TRUE(testsupport::waitUntil([&] { return mock.requestCount() >= 1; }, "the model to be asked"));
    agent.requestCancel();
    EXPECT_TRUE(agent.isCancelled());
    release.set_value();
    ASSERT_EQ(fut.get()["status"], "cancelled");

    EXPECT_FALSE(agent.isCancelled()) << "the stop was the turn's";
    const json models = agent.lemonade().listModels(true);
    EXPECT_EQ(models["data"][0]["id"], "mock-model");

    agent.requestCancel();  // with no turn running there is nothing to stop
    EXPECT_NO_THROW(agent.lemonade().listModels(true));
}

TEST(AgentTest, FollowupRefusedOnFinalAllowedStep) {
    bench::MockLlmServer mock;
    std::promise<void> release;
    mock.holdNextResponse(release.get_future().share());

    MockAgent agent(mockLoopConfig(mock, 1));
    std::future<json> fut = std::async(std::launch::async, [&] { return agent.processQuery("one step only", 1); });

    EXPECT_TRUE(testsupport::waitUntil([&] { return mock.requestCount() >= 1; }, "the model to be asked"));
    ASSERT_EQ(mock.requestCount(), 1);
    EXPECT_FALSE(agent.queueFollowup("cannot fit in 1 step"));
    release.set_value();

    const json res = fut.get();
    EXPECT_EQ(res["status"], "success");
    EXPECT_EQ(mock.requestCount(), 1);
}

TEST(AgentTest, ToolRunnerReceivesResolvedInfoAndExcludesRunnerWaitFromWallTime) {
    bench::MockLlmServer mock;
    mock.pushResponse(bench::kToolCall);
    mock.pushResponse(bench::kDefaultAnswer);

    MockAgent agent(mockLoopConfig(mock, 4));
    const ToolInfo* echoInfo = agent.tools().findTool("echo");
    const ToolInfo* readOutInfo = agent.tools().findTool("read_tool_output");
    ASSERT_NE(echoInfo, nullptr);
    ASSERT_NE(readOutInfo, nullptr);
    EXPECT_TRUE(echoInfo->usesWorkingFolder);
    EXPECT_FALSE(readOutInfo->usesWorkingFolder);

    std::string seenTool;
    bool seenUsesFolder = false;
    agent.setToolRunner([&](const ToolInfo* tool, const std::function<json()>& run) -> json {
        if (tool) {
            seenTool = tool->name;
            seenUsesFolder = tool->usesWorkingFolder;
        }
        // Simulate waiting on a shared lock before the tool runs.
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        return run();
    });

    const json res = agent.processQuery("call echo");
    EXPECT_EQ(res["status"], "success");
    EXPECT_EQ(seenTool, "echo");
    EXPECT_TRUE(seenUsesFolder);
    ASSERT_TRUE(res.contains("telemetry") && res["telemetry"]["tool_calls"].is_array());
    ASSERT_EQ(res["telemetry"]["tool_calls"].size(), 1u);
    const double wall = res["telemetry"]["tool_calls"][0].value("wall_s", -1.0);
    EXPECT_GE(wall, 0.0);
    EXPECT_LT(wall, 0.12) << "toolRunner wait time must not be charged to tool wall_s";
}

TEST(AgentTest, EachModelRequestTakesTheModelGateForItsModel) {
    bench::MockLlmServer mock;
    mock.pushResponse(bench::kToolCall);
    mock.pushResponse(bench::kDefaultAnswer);

    MockAgent agent(mockLoopConfig(mock, 4));
    std::vector<std::string> asked;
    agent.setModelGate([&](const std::string& model, const std::function<bool()>&) -> std::shared_ptr<void> {
        asked.push_back(model);
        return std::make_shared<int>(0);
    });
    const json res = agent.processQuery("call echo");
    EXPECT_EQ(res["status"], "success");
    ASSERT_GE(asked.size(), 2u) << "one hold per model request";
    for (const auto& model : asked) EXPECT_EQ(model, "mock-model");
}

TEST(AgentTest, AuxiliaryPlanningCountsEvenWhenTheResponseNeedsNoStages) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    const auto reply = [](const std::string& text, int prompt) {
        json response = json::parse(jsonAnswer(text));
        response["usage"] = {{"prompt_tokens", prompt}, {"completion_tokens", 2}, {"total_tokens", prompt + 2}};
        return response.dump();
    };
    mock.pushResponse(reply(R"({"stages":[]})", 97));
    mock.pushResponse(reply("Done.", 21));
    auto cfg = mockLoopConfig(mock);
    cfg.modelId = "Qwen3.5-2B-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    MockAgent agent(cfg);
    agent.tools().registerTool("update_plan", "Update plan", [](const json&) { return json::object(); });
    std::vector<json> extra;
    agent.setStepLogger([&](const json& line) {
        if (line.value("kind", "") == "auxiliary") extra.push_back(line);
    });
    const auto r = agent.processQuery("What is the capital of Canada?");
    ASSERT_EQ(mock.requestCount(), 2);
    ASSERT_EQ(extra.size(), 1u);
    EXPECT_EQ(extra.front().at("purpose"), "plan");
    EXPECT_EQ(extra.front().at("usage").at("total_tokens"), 99);
    EXPECT_EQ(r.at("usage").at("total_tokens"), 122);
    EXPECT_EQ(r.at("usage").at("peak_context_tokens"), 23);
}

TEST(AgentTest, AuxiliaryToolReplyCountsOnceWithoutChangingConversationSize) {
    class PlainAgent : public MockAgent {
    public:
        using MockAgent::MockAgent;
        using Agent::askModelPlain;
    };
    bench::MockLlmServer mock;
    auto cfg = mockLoopConfig(mock);
    cfg.nativeToolCalls = NativeToolCalls::Always;
    PlainAgent agent(cfg);
    agent.tools().registerTool("describe", "Describe an item", [&](const json&) -> json {
        const std::string response = agent.askModelPlain({{MessageRole::USER, "Describe this."}}, "Keep it short.");
        return {{"description", response}};
    });
    mock.pushResponse(R"({"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","tool_calls":[{"id":"a","type":"function","function":{"name":"describe","arguments":"{}"}}]}}]})");
    json tool = json::parse(jsonAnswer("Green."));
    tool["usage"] = {{"prompt_tokens", 160}, {"completion_tokens", 2}, {"total_tokens", 162}};
    mock.pushResponse(tool.dump());
    json reply = json::parse(jsonAnswer("Done."));
    reply["usage"] = {{"prompt_tokens", 37}, {"completion_tokens", 1}, {"total_tokens", 38}};
    mock.pushResponse(reply.dump());
    const auto r = agent.processQuery("Describe it.");
    ASSERT_EQ(mock.requestCount(), 3) << r.dump();
    EXPECT_EQ(r.at("usage").at("total_tokens"), 200);
    EXPECT_EQ(r.at("usage").at("peak_context_tokens"), 38);
}

TEST(AgentTest, AutoStagesParsesThinkTagWrappedJson) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    const std::string gateContent =
        "<think>This task needs three distinct steps.</think>\n"
        R"({"stages": ["Gather prices", "Compare trends", "Give verdict"]})";
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", gateContent}}}}})}}.dump());
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", "All done."}}}}})}}.dump());

    AgentConfig cfg = mockLoopConfig(mock, 4);
    cfg.modelId = "Qwen3.5-2B-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    MockAgent agent(cfg);

    std::vector<json> planCalls;
    agent.tools().registerTool(
        "update_plan", "Update the task plan",
        [&](const json& args) -> json {
            planCalls.push_back(args);
            return json{{"status", "ok"}};
        });

    const json res = agent.processQuery("Look up ETH price and compare its trend to SOL, then give a verdict.");
    EXPECT_EQ(res["status"], "success");
    ASSERT_FALSE(planCalls.empty()) << "autoStages should have emitted update_plan";
    ASSERT_TRUE(planCalls.front().contains("items") && planCalls.front()["items"].is_array());
    ASSERT_EQ(planCalls.front()["items"].size(), 3u);
    EXPECT_EQ(planCalls.front()["items"][0]["content"], "Gather prices");
    EXPECT_EQ(planCalls.front()["items"][1]["content"], "Compare trends");
    EXPECT_EQ(planCalls.front()["items"][2]["content"], "Give verdict");
}

TEST(AgentTest, AutoStagesParsesProseWrappedJson) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    const std::string gateContent =
        "Sure, here are the stages:\n"
        R"({"stages": ["Inspect files", "Summarize findings"]})"
        "\nLet me know if you want changes.";
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", gateContent}}}}})}}.dump());
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", "Summary ready."}}}}})}}.dump());

    AgentConfig cfg = mockLoopConfig(mock, 4);
    cfg.modelId = "Qwen3.5-2B-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    MockAgent agent(cfg);

    std::vector<json> planCalls;
    agent.tools().registerTool(
        "update_plan", "Update the task plan",
        [&](const json& args) -> json {
            planCalls.push_back(args);
            return json{{"status", "ok"}};
        });

    const json res = agent.processQuery("Find where auth tokens are checked in this repo and summarize it.");
    EXPECT_EQ(res["status"], "success");
    ASSERT_FALSE(planCalls.empty()) << "autoStages should have emitted update_plan";
    ASSERT_TRUE(planCalls.front().contains("items") && planCalls.front()["items"].is_array());
    ASSERT_EQ(planCalls.front()["items"].size(), 2u);
    EXPECT_EQ(planCalls.front()["items"][0]["content"], "Inspect files");
    EXPECT_EQ(planCalls.front()["items"][1]["content"], "Summarize findings");
}

TEST(AgentTest, AutoStagesParsesJsonWithTrailingBraces) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    const std::string gateContent =
        R"({"stages": ["Inspect files", "Summarize findings"]})"
        "\nFormat was {\"stages\": ...}";
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", gateContent}}}}})}}.dump());
    mock.pushResponse(json{{"choices", json::array({{{"message", {{"content", "Summary ready."}}}}})}}.dump());

    AgentConfig cfg = mockLoopConfig(mock, 4);
    cfg.modelId = "Qwen3.5-2B-GGUF";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    MockAgent agent(cfg);

    std::vector<json> planCalls;
    agent.tools().registerTool(
        "update_plan", "Update the task plan",
        [&](const json& args) -> json {
            planCalls.push_back(args);
            return json{{"status", "ok"}};
        });

    const json res = agent.processQuery("Find where auth tokens are checked in this repo and summarize it.");
    EXPECT_EQ(res["status"], "success");
    ASSERT_FALSE(planCalls.empty()) << "autoStages should have emitted update_plan";
    ASSERT_TRUE(planCalls.front().contains("items") && planCalls.front()["items"].is_array());
    ASSERT_EQ(planCalls.front()["items"].size(), 2u);
    EXPECT_EQ(planCalls.front()["items"][0]["content"], "Inspect files");
    EXPECT_EQ(planCalls.front()["items"][1]["content"], "Summarize findings");
}
