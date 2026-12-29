// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Native OpenAI tool calling (issue #2794).
//
// Covers the model gate, the request-body switch, parallel tool_calls, the
// spec-correct assistant/tool message pair, streaming tool_calls delta
// accumulation, and both response modes. Everything runs against the
// in-process mock HTTP server or against SseParser directly — no Lemonade.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/model_registry.h>
#include <gaia/sse_parser.h>
#include <gaia/tool_registry.h>

#include <httplib.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <deque>
#include <fstream>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <thread>
#include <tuple>
#include <vector>

#include "support/mock_llm_server.h"
#include "support/wait_until.h"

using namespace gaia;

namespace {

// A model id known to support native tool calls (mirrors Python MODELS).
constexpr const char* kToolCallingModel = "Gemma-4-E4B-it-GGUF";
// A model id the table marks as not taking them (an embedder).
constexpr const char* kNonToolCallingModel = "embed-gemma-300m-FLM";

/// Agent with two tools, used to exercise the schema and execution paths.
class ToolAgent : public Agent {
public:
    using Agent::Agent;

    std::vector<std::string> executed;

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "echo", "Echo a message back",
            [this](const json& args) -> json {
                executed.push_back("echo");
                return json{{"echoed", args.value("message", "")}};
            },
            {{"message", ToolParamType::STRING, true, "Message to echo"}});

        toolRegistry().registerTool(
            "add", "Add two numbers",
            [this](const json& args) -> json {
                executed.push_back("add");
                return json{{"sum", args.value("a", 0) + args.value("b", 0)}};
            },
            {{"a", ToolParamType::INTEGER, true, "First number"},
             {"b", ToolParamType::INTEGER, false, "Second number"}});

        toolRegistry().registerTool(
            "ping", "Take no arguments",
            [this](const json&) -> json {
                executed.push_back("ping");
                return json{{"pong", true}};
            });
    }

    std::string getSystemPrompt() const override { return "You are a tool agent."; }

public:
    void initForTest() { init(); }
};

AgentConfig makeCfg(const std::string& url, const std::string& modelId) {
    AgentConfig cfg;
    cfg.baseUrl = url;
    cfg.modelId = modelId;
    cfg.maxSteps = 3;
    cfg.silentMode = true;
    // Pinned, not inherited: AgentConfig::streaming defaults from GAIA_STREAMING,
    // and a streaming body carries an extra "stream" key that would break the
    // exact-key-set assertion below.
    cfg.streaming = false;
    return cfg;
}

/// Non-streaming chat completion carrying native tool_calls.
std::string toolCallsResponse(const std::string& callsJson,
                              const std::string& content = "null") {
    return R"({"choices":[{"message":{"role":"assistant","content":)" + content +
           R"(,"tool_calls":)" + callsJson + "}}]}";
}

const std::string kPlainAnswer =
    R"({"choices":[{"message":{"role":"assistant","content":"All done."}}]})";

std::set<std::string> keysOf(const json& obj) {
    std::set<std::string> keys;
    for (auto it = obj.begin(); it != obj.end(); ++it) keys.insert(it.key());
    return keys;
}

/// Return the system message content from a captured request body.
std::string systemPromptOf(const json& body) {
    for (const auto& m : body.at("messages")) {
        if (m.value("role", "") == "system") return m.value("content", "");
    }
    return "";
}

} // namespace

// ---------------------------------------------------------------------------
// The isToolCallingModel gate — both directions
// ---------------------------------------------------------------------------

TEST(ModelGateTest, KnownToolCallingModelsReturnTrue) {
    EXPECT_TRUE(isToolCallingModel("Gemma-4-E4B-it-GGUF"));
    EXPECT_TRUE(isToolCallingModel("Qwen3-0.6B-GGUF"));
    EXPECT_TRUE(isToolCallingModel("Qwen3-8B-GGUF"));
    EXPECT_TRUE(isToolCallingModel("Qwen3.5-35B-A3B-GGUF"));
    EXPECT_TRUE(isToolCallingModel("Qwen3-VL-4B-Instruct-GGUF"));
    EXPECT_TRUE(isToolCallingModel("Qwen3.6-35B-A3B-GGUF"));
    EXPECT_TRUE(isToolCallingModel("gemma4-it-e2b-FLM"));
}

TEST(ModelGateTest, KnownNonToolCallingModelsReturnFalse) {
    // Embedders never chat.
    EXPECT_FALSE(isToolCallingModel("user.embeddinggemma-300m-GGUF"));
    EXPECT_FALSE(isToolCallingModel("embed-gemma-300m-FLM"));
}

TEST(ModelGateTest, UnknownAndEmptyModelsReturnFalse) {
    // Divergence from Python's optimistic default — see model_registry.h.
    EXPECT_FALSE(isToolCallingModel("Qwen3-4B-GGUF"));  // the C++ default model
    EXPECT_FALSE(isToolCallingModel("some-random-model"));
    EXPECT_FALSE(isToolCallingModel(""));
}

TEST(ModelGateTest, UnlistedModelsAreUnknownNotRefused) {
    EXPECT_EQ(knownToolCalling("Qwen3.6-35B-A3B-GGUF"), std::optional<bool>(true));
    EXPECT_EQ(knownToolCalling("embed-gemma-300m-FLM"), std::optional<bool>(false));
    EXPECT_EQ(knownToolCalling("fireworks.deepseek-v4p1-flash"), std::nullopt);
}

// ---------------------------------------------------------------------------
// Auto policy for a model the table doesn't list: the server's catalog decides
// ---------------------------------------------------------------------------

TEST(ServerCatalogTest, ALabelledModelGetsNativeTools) {
    bench::MockLlmServer mock;
    mock.setModelsList(
        R"({"data":[{"id":"other","labels":["chat"]},)"
        R"({"id":"fireworks.deepseek-v4p1-flash","labels":["chat","cloud","tool-calling"]}]})");
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"c1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "fireworks.deepseek-v4p1-flash"));
    agent.initForTest();
    json result = agent.processQuery("say hi");

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const json first = json::parse(bodies[0]);
    ASSERT_TRUE(first.contains("tools"));
    EXPECT_EQ(first["tool_choice"], "auto");
    // No text protocol in the prompt when the request carries tools.
    EXPECT_EQ(first["messages"][0]["content"].get<std::string>().find("RESPONSE FORMAT"), std::string::npos);
    // The tool reply is a spec-shaped role=tool message with its call id.
    const json second = json::parse(bodies[1]);
    EXPECT_EQ(second["messages"].back()["role"], "tool");
    EXPECT_EQ(second["messages"].back()["tool_call_id"], "c1");
}

TEST(NativeToolCallsTest, SummarizingAnObservationKeepsSchemasAndRestoresChoiceNextTurn) {
    class SummaryAgent : public ToolAgent {
    public:
        using ToolAgent::ToolAgent;
        bool readyToSummarize() const override { return true; }
    };
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"test-model","labels":["chat","tool-calling"]}]})");
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"p1","type":"function","function":{"name":"ping","arguments":"{}"}}])"));
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);
    SummaryAgent agent(makeCfg(mock.baseUrl(), "test-model"));
    agent.initForTest();
    EXPECT_EQ(agent.processQuery("ping once").at("result"), "All done.");
    EXPECT_EQ(agent.processQuery("new question").at("result"), "All done.");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    const auto first = json::parse(bodies[0]);
    const auto summary = json::parse(bodies[1]);
    EXPECT_EQ(first.at("tool_choice"), "auto");
    EXPECT_EQ(summary.at("tools"), first.at("tools"));
    EXPECT_EQ(summary.at("tool_choice"), "none");
    const auto next = json::parse(bodies[2]);
    EXPECT_EQ(next.at("tool_choice"), "auto");
}

TEST(NativeToolCallsTest, SummaryRejectsTextAndNativeActionReplays) {
    class SummaryAgent : public ToolAgent {
    public:
        using ToolAgent::ToolAgent;
        bool readyToSummarize() const override { return true; }
    };
    const auto ping = toolCallsResponse(
        R"([{"id":"p1","type":"function","function":{"name":"ping","arguments":"{}"}}])");
    const std::string text =
        R"({"choices":[{"message":{"role":"assistant","content":"<tool_call>\n<function=echo>\n<parameter=message>\nagain\n</parameter>\n</function>\n</tool_call>"}}]})";
    for (const auto& replay : {text, ping}) {
        bench::MockLlmServer mock;
        mock.setModelsList(R"({"data":[{"id":"test-model","labels":["chat","tool-calling"]}]})");
        mock.pushResponse(ping);
        mock.pushResponse(replay);
        mock.pushResponse(kPlainAnswer);
        SummaryAgent agent(makeCfg(mock.baseUrl(), "test-model"));
        agent.initForTest();
        EXPECT_EQ(agent.processQuery("ping once").at("result"), "All done.");
        EXPECT_EQ(agent.executed, (std::vector<std::string>{"ping"}));
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 3u);
        const auto retry = json::parse(bodies.back());
        EXPECT_EQ(retry.at("tool_choice"), "none");
        EXPECT_EQ(retry.at("messages").back().at("role"), "user");
    }
}

TEST(NativeToolCallsTest, CompletedObservationSavesTheAnswerAndStopsCallsForThisTurnOnly) {
    class OneCallAgent : public ToolAgent {
    public:
        using ToolAgent::ToolAgent;
        std::string completedToolAnswer() const override { return "Ping confirmed."; }
    };
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"test-model","labels":["chat","tool-calling"]}]})");
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"p1","type":"function","function":{"name":"ping","arguments":"{}"}}])"));
    mock.pushResponse(kPlainAnswer);
    OneCallAgent agent(makeCfg(mock.baseUrl(), "test-model"));
    agent.initForTest();
    EXPECT_EQ(agent.processQuery("ping once").at("result"), "Ping confirmed.");
    const auto saved = agent.history();
    ASSERT_FALSE(saved.empty());
    EXPECT_EQ(saved.back().role, MessageRole::ASSISTANT);
    EXPECT_EQ(saved.back().content, "Ping confirmed.");
    EXPECT_EQ(agent.processQuery("new question").at("result"), "All done.");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const auto second = json::parse(bodies[1]);
    EXPECT_EQ(second.at("tools"), json::parse(bodies[0]).at("tools"));
    EXPECT_EQ(second.at("tool_choice"), "auto");
}

TEST(ServerCatalogTest, AModelWithoutTheLabelKeepsTheTextProtocol) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"plain-chat-model","labels":["chat"]}]})");
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "plain-chat-model"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    const json body = json::parse(mock.receivedBodies().back());
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_NE(body["messages"][0]["content"].get<std::string>().find("RESPONSE FORMAT"), std::string::npos);
}

TEST(ServerCatalogTest, AServerThatDoesNotListTheModelKeepsTheTextProtocol) {
    bench::MockLlmServer mock;  // its catalog lists only "mock-model", with no labels
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "some-third-party-model"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("tools"));
}

TEST(ServerCatalogTest, ACatalogThatIsNotJsonKeepsTheTextProtocol) {
    bench::MockLlmServer mock;
    mock.setModelsList("<html>not a catalog</html>");
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "some-third-party-model"));
    agent.initForTest();
    json result = agent.processQuery("hello", 1);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("tools"));
}

TEST(ServerCatalogTest, TheTableWinsOverTheServersLabel) {
    // A listed model is settled by the table, whatever a server labels it.
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"embed-gemma-300m-FLM","labels":["chat","tool-calling"]}]})");
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("tools"));
}

TEST(ServerCatalogTest, ACloudModelWithoutToolCallingLabelStillGetsNativeTools) {
    bench::MockLlmServer mock;
    mock.setModelsList(
        R"({"data":[{"id":"venice.e2ee-deepseek-v4-1-flash-1017-abliterated",)"
        R"("recipe":"cloud","cloud_provider":"venice","labels":["cloud","chat"]}]})");
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"c1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "venice.e2ee-deepseek-v4-1-flash-1017-abliterated"));
    agent.initForTest();
    json result = agent.processQuery("say hi");

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const json first = json::parse(bodies[0]);
    ASSERT_TRUE(first.contains("tools"));
    EXPECT_EQ(first["tool_choice"], "auto");
    EXPECT_EQ(first["messages"][0]["content"].get<std::string>().find("RESPONSE FORMAT"), std::string::npos);
}

TEST(ServerCatalogTest, ExplicitNeverOverridesCloudCatalogDetection) {
    bench::MockLlmServer mock;
    mock.setModelsList(
        R"({"data":[{"id":"venice.some-model","recipe":"cloud","cloud_provider":"venice","labels":["cloud","chat"]}]})");
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "venice.some-model");
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    const json body = json::parse(mock.receivedBodies().back());
    EXPECT_FALSE(body.contains("tools"));
}

// ---------------------------------------------------------------------------
// The text protocol: a tool call written as text, and its result
// ---------------------------------------------------------------------------

TEST(TextProtocolTest, AToolCallAfterASentenceRunsAndItsResultGoesBackAsAUserMessage) {
    bench::MockLlmServer mock;
    const std::string said =
        "I'll start by echoing.\n\n{\"tool\": \"echo\", \"tool_args\": {\"message\": \"hi\"}}";
    const json reply = {
        {"choices", json::array({{{"message", {{"role", "assistant"}, {"content", said}}}}})}};
    mock.pushResponse(reply.dump());
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    json result = agent.processQuery("say hi");

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    EXPECT_EQ(result["result"], "All done.");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    // A strict server rejects role=tool without tool_call_id, so none is sent.
    const json second = json::parse(bodies[1]);
    for (const auto& m : second["messages"]) {
        EXPECT_NE(m["role"], "tool") << m.dump();
        EXPECT_FALSE(m.contains("tool_call_id")) << m.dump();
    }
    const json& last = second["messages"].back();
    EXPECT_EQ(last["role"], "user");
    EXPECT_EQ(last["content"].get<std::string>().rfind("[Result from echo]: ", 0), 0u) << last.dump();
    EXPECT_NE(last["content"].get<std::string>().find("echoed"), std::string::npos);
}

TEST(ModelGateTest, ConfigPolicyOverridesTheModel) {
    AgentConfig cfg;

    cfg.modelId = kNonToolCallingModel;
    cfg.nativeToolCalls = NativeToolCalls::Auto;
    EXPECT_FALSE(cfg.useNativeToolCalls());
    cfg.nativeToolCalls = NativeToolCalls::Always;
    EXPECT_TRUE(cfg.useNativeToolCalls());

    cfg.modelId = kToolCallingModel;
    cfg.nativeToolCalls = NativeToolCalls::Auto;
    EXPECT_TRUE(cfg.useNativeToolCalls());
    cfg.nativeToolCalls = NativeToolCalls::Never;
    EXPECT_FALSE(cfg.useNativeToolCalls());
}

// ---------------------------------------------------------------------------
// Request body: legacy path is untouched, native path adds tools/tool_choice
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, NonToolCallingModelRequestBodyIsUnchanged) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    json body = json::parse(mock.receivedBodies().back());

    // Exactly the four legacy keys — no tools, no tool_choice.
    EXPECT_EQ(keysOf(body),
              (std::set<std::string>{"model", "max_tokens", "temperature", "messages"}));
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_FALSE(body.contains("tool_choice"));
}

TEST(NativeToolCallsTest, ModelWithAThinkingSwitchGetsGaiasChoiceSent) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-4B-GGUF"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    json body = json::parse(mock.receivedBodies().back());
    ASSERT_TRUE(body.contains("chat_template_kwargs"));
    EXPECT_EQ(body["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, ModelWithoutAThinkingSwitchSendsNone) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("chat_template_kwargs"));
}

TEST(NativeToolCallsTest, ALargeThinkingModelKeepsThinkingOn) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.6-35B-A3B-GGUF"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    json body = json::parse(mock.receivedBodies().back());
    EXPECT_EQ(body["chat_template_kwargs"], (json{{"enable_thinking", true}}));
}

// A reasoning model sampled near greedy loops in its reasoning until the reply limit:
// with cardSampling the request carries the model card's own sampling instead.
TEST(NativeToolCallsTest, CardSamplingSendsTheModelsPublishedSampling) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "Qwen3.6-35B-A3B-GGUF");
    cfg.temperature = 0.2;
    cfg.cardSampling = true;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    json body = json::parse(mock.receivedBodies().back());
    EXPECT_DOUBLE_EQ(body["temperature"].get<double>(), 0.6);
    EXPECT_DOUBLE_EQ(body["top_p"].get<double>(), 0.95);
    EXPECT_EQ(body["top_k"], 20);
    EXPECT_DOUBLE_EQ(body["min_p"].get<double>(), 0.0);
    EXPECT_EQ(body["chat_template_kwargs"], (json{{"enable_thinking", true}}));
}

TEST(NativeToolCallsTest, WithoutCardSamplingTheTemperatureIsSentAlone) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "Qwen3.6-35B-A3B-GGUF");
    cfg.temperature = 0.2;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    json body = json::parse(mock.receivedBodies().back());
    EXPECT_DOUBLE_EQ(body["temperature"].get<double>(), 0.2);
    EXPECT_FALSE(body.contains("top_k"));
}

TEST(NativeToolCallsTest, KnownSamplingFollowsTheModeTheModelRunsIn) {
    const auto qwen36 = knownSampling("user.qwen3.6-35b-a3b-gguf");
    ASSERT_TRUE(qwen36.has_value());
    EXPECT_DOUBLE_EQ((*qwen36)["temperature"].get<double>(), 0.6) << "thinking profile";
    const auto qwen35 = knownSampling("Qwen3.5-2B-GGUF");
    ASSERT_TRUE(qwen35.has_value());
    EXPECT_DOUBLE_EQ((*qwen35)["temperature"].get<double>(), 0.7) << "thinking is off: the non-thinking profile";
    const auto qwen35Thinking = knownSampling("Qwen3.5-2B-GGUF", true);
    ASSERT_TRUE(qwen35Thinking.has_value());
    EXPECT_DOUBLE_EQ((*qwen35Thinking)["temperature"].get<double>(), 1.0) << "override switches to thinking profile";
    EXPECT_DOUBLE_EQ((*qwen35Thinking)["top_p"].get<double>(), 0.95);
    EXPECT_FALSE(knownSampling("some-unknown-model").has_value());
}

TEST(ModelRegistryTest, KnownThinkingAndSamplingFollowReasoningEffort) {
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", ""), std::optional<bool>(true));
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", "off"), std::optional<bool>(false));
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", " OFF "), std::optional<bool>(false));
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", "low"), std::optional<bool>(true));
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", "high"), std::optional<bool>(true));
    EXPECT_EQ(knownThinking("Qwen4-35B-A3B-GGUF", "xhigh"), std::optional<bool>(true));

    EXPECT_EQ(knownThinking("Qwen3.5-4B-GGUF", ""), std::optional<bool>(false));
    EXPECT_EQ(knownThinking("Qwen3.5-4B-GGUF", "high"), std::optional<bool>(true));
    EXPECT_EQ(knownThinking("Qwen3.5-4B-GGUF", "off"), std::optional<bool>(false));

    for (const char* noSwitch : {"Gemma-4-E4B-it-GGUF", "gpt-oss-20b-GGUF", "Muse-Glimmer-30B-GGUF"}) {
        EXPECT_EQ(knownThinking(noSwitch, "low"), std::nullopt) << noSwitch;
        EXPECT_EQ(knownThinking(noSwitch, "off"), std::nullopt) << noSwitch;
    }

    const auto qwen4Off = knownSampling("Qwen4-35B-A3B-GGUF", false);
    ASSERT_TRUE(qwen4Off.has_value());
    EXPECT_DOUBLE_EQ((*qwen4Off)["temperature"].get<double>(), 0.7);
    EXPECT_DOUBLE_EQ((*qwen4Off)["top_p"].get<double>(), 0.8);
    EXPECT_DOUBLE_EQ((*qwen4Off)["presence_penalty"].get<double>(), 1.5);

    const auto qwen4On = knownSampling("Qwen4-35B-A3B-GGUF", true);
    ASSERT_TRUE(qwen4On.has_value());
    EXPECT_DOUBLE_EQ((*qwen4On)["temperature"].get<double>(), 1.0);
    EXPECT_DOUBLE_EQ((*qwen4On)["top_p"].get<double>(), 0.95);
    EXPECT_DOUBLE_EQ((*qwen4On)["presence_penalty"].get<double>(), 0.0);
}

TEST(NativeToolCallsTest, Qwen4ThinkingAndSamplingAgreeWithReasoningEffort) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "Qwen4-35B-A3B-GGUF");
    cfg.cardSampling = true;
    ToolAgent agent(cfg);
    agent.initForTest();

    auto runWithEffort = [&](const std::string& effort) {
        AgentConfig c = agent.config();
        c.reasoningEffort = effort;
        agent.setConfig(c);
        agent.processQuery("hello", 1);
    };
    runWithEffort("off");
    runWithEffort("low");
    runWithEffort("high");
    runWithEffort("");

    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);

    const json off = json::parse(bodies[0]);
    EXPECT_EQ(off.value("reasoning_effort", ""), "off");
    EXPECT_EQ(off["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    EXPECT_DOUBLE_EQ(off["temperature"].get<double>(), 0.7);
    EXPECT_DOUBLE_EQ(off["top_p"].get<double>(), 0.8);
    EXPECT_DOUBLE_EQ(off["presence_penalty"].get<double>(), 1.5);

    const json low = json::parse(bodies[1]);
    EXPECT_EQ(low.value("reasoning_effort", ""), "low");
    EXPECT_EQ(low["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_DOUBLE_EQ(low["temperature"].get<double>(), 1.0);
    EXPECT_DOUBLE_EQ(low["presence_penalty"].get<double>(), 0.0);

    const json high = json::parse(bodies[2]);
    EXPECT_EQ(high.value("reasoning_effort", ""), "high");
    EXPECT_EQ(high["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_DOUBLE_EQ(high["temperature"].get<double>(), 1.0);

    const json unset = json::parse(bodies[3]);
    EXPECT_FALSE(unset.contains("reasoning_effort"));
    EXPECT_EQ(unset["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_DOUBLE_EQ(unset["temperature"].get<double>(), 1.0);
}

TEST(NativeToolCallsTest, SwitchingModelMidSessionSwitchesTheThinkingField) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"));
    agent.initForTest();
    agent.processQuery("first", 1);
    agent.setModel("Gemma-4-E4B-it-GGUF");
    agent.processQuery("second", 1);
    agent.setModel("user.qwen3.5-4b-gguf");
    agent.processQuery("third", 1);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_EQ(json::parse(bodies[0])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_FALSE(json::parse(bodies[1]).contains("chat_template_kwargs"));
    EXPECT_EQ(json::parse(bodies[2])["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, Qwen35_2BThinksOnFirstReplyOnlyAndSwitchesSampling) {
    const std::string toolCallReply = json{
        {"choices", json::array({{{"message",
                                   {{"role", "assistant"},
                                    {"content", nullptr},
                                    {"tool_calls", json::array({{{"id", "call_1"},
                                                                 {"type", "function"},
                                                                 {"function",
                                                                  {{"name", "echo"},
                                                                   {"arguments", R"({"message":"hi"})"}}}}})}}},
                                  {"finish_reason", "tool_calls"}}})}}
                                          .dump();
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallReply);
    mock.pushResponse(kPlainAnswer);
    // Second turn: thinks once on its first reply again, then turns off.
    mock.pushResponse(toolCallReply);
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF");
    cfg.cardSampling = true;
    cfg.featureTier = "full";  // keep replyTokenLimit > 4096 so the first-reply cap is observable
    cfg.maxTokens = 8192;
    cfg.contextSize = 65536;
    ToolAgent agent(cfg);
    agent.initForTest();

    agent.processQuery("first turn", 4);
    agent.processQuery("second turn", 4);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);
    const json turn1Step1 = json::parse(bodies[0]);
    const json turn1Step2 = json::parse(bodies[1]);
    const json turn2Step1 = json::parse(bodies[2]);
    const json turn2Step2 = json::parse(bodies[3]);

    EXPECT_EQ(turn1Step1["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_DOUBLE_EQ(turn1Step1["temperature"].get<double>(), 1.0);
    EXPECT_DOUBLE_EQ(turn1Step1["top_p"].get<double>(), 0.95);
    EXPECT_EQ(turn1Step1["max_tokens"], 4096);

    EXPECT_EQ(turn1Step2["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    EXPECT_DOUBLE_EQ(turn1Step2["temperature"].get<double>(), 0.7);
    EXPECT_DOUBLE_EQ(turn1Step2["top_p"].get<double>(), 0.8);
    EXPECT_EQ(turn1Step2["max_tokens"], 8192);

    EXPECT_EQ(turn2Step1["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(turn2Step2["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, Qwen35_2BThinksOnceAfterMidTurnFollowupUnlessCutOff) {
    const std::string toolCallReply = json{
        {"choices", json::array({{{"message",
                                   {{"role", "assistant"},
                                    {"content", nullptr},
                                    {"tool_calls", json::array({{{"id", "call_f"},
                                                                 {"type", "function"},
                                                                 {"function",
                                                                  {{"name", "echo"},
                                                                   {"arguments", R"({"text":"step"})"}}}}})}}},
                                  {"finish_reason", "tool_calls"}}})}}
                                          .dump();
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallReply);  // step 1: thinks
    mock.pushResponse(toolCallReply);  // step 2: no follow-up yet -> thinking off
    mock.pushResponse(toolCallReply);  // step 3: after follow-up -> thinks once
    mock.pushResponse(kPlainAnswer);   // step 4: thinking off again

    class FollowupToolAgent : public ToolAgent {
    public:
        using ToolAgent::ToolAgent;
        int calls = 0;
        void registerTools() override {
            ToolInfo info;
            info.name = "echo";
            info.description = "Echo text";
            info.parameters = {{"text", ToolParamType::STRING, true, "Text"}};
            info.callback = [this](const json& args) -> json {
                if (++calls == 2) queueFollowup("also compare ethereum");
                return {{"echo", args.value("text", "")}};
            };
            toolRegistry().registerTool(std::move(info));
        }
    };

    FollowupToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"));
    agent.initForTest();
    agent.processQuery("look up bitcoin", 6);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);
    EXPECT_EQ(json::parse(bodies[0])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(json::parse(bodies[1])["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    EXPECT_EQ(json::parse(bodies[2])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(json::parse(bodies[3])["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, Qwen35_2BStopsThinkingAfterLengthCutOff) {
    const std::string cutOffReply = json{
        {"choices", json::array({{{"message", {{"role", "assistant"}, {"content", ""}, {"reasoning_content", "still thinking..."}}},
                                  {"finish_reason", "length"}}})}}
                                        .dump();
    bench::MockLlmServer mock;
    mock.pushResponse(cutOffReply);
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"));
    agent.initForTest();
    agent.processQuery("hard task", 4);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_EQ(json::parse(bodies[0])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(json::parse(bodies[1])["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, Qwen35_2BThinksOnceOnFirstToolFailureOnly) {
    const std::string failCall = json{
        {"choices", json::array({{{"message",
                                   {{"role", "assistant"},
                                    {"content", nullptr},
                                    {"tool_calls", json::array({{{"id", "call_err"},
                                                                 {"type", "function"},
                                                                 {"function",
                                                                  {{"name", "flaky"},
                                                                   {"arguments", "{}"}}}}})}}},
                                  {"finish_reason", "tool_calls"}}})}}
                                     .dump();
    bench::MockLlmServer mock;
    mock.pushResponse(failCall);      // step 1: first reply -> thinks
    mock.pushResponse(failCall);      // step 2: first error recovery -> thinks once
    mock.pushResponse(kPlainAnswer);  // step 3: second error recovery -> thinking stays off

    class FailingToolAgent : public ToolAgent {
    public:
        using ToolAgent::ToolAgent;
        void registerTools() override {
            ToolInfo info;
            info.name = "flaky";
            info.description = "Always errors";
            info.callback = [](const json&) -> json {
                return {{"status", "error"}, {"error", "rate limited"}};
            };
            toolRegistry().registerTool(std::move(info));
        }
    };

    FailingToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"));
    agent.initForTest();
    agent.processQuery("look up data", 5);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    EXPECT_EQ(json::parse(bodies[0])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(json::parse(bodies[1])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
    EXPECT_EQ(json::parse(bodies[2])["chat_template_kwargs"], (json{{"enable_thinking", false}}));
}

TEST(NativeToolCallsTest, Qwen35_2BSeedsStagePlanAndLeavesTheTicksToTheModel) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    // 1) Stage gate reply -> 3 stages
    mock.pushResponse(R"({
        "id":"gate-1","object":"chat.completion",
        "choices":[{"index":0,"message":{"role":"assistant",
            "content":"{\"stages\":[\"Look up BTC price\",\"Analyze market trends\",\"Give verdict\"]}"
        },"finish_reason":"stop"}]
    })");
    // 2) Step 1 calls echo (thinking skipped since plan already seeded)
    mock.pushResponse(R"({
        "id":"cmpl-1","object":"chat.completion",
        "choices":[{"index":0,"message":{"role":"assistant","content":null,
            "tool_calls":[{"id":"call_1","type":"function",
                "function":{"name":"echo","arguments":"{\"message\":\"btc\"}"}}]
        },"finish_reason":"tool_calls"}]
    })");
    // 3) Step 2 gives final answer
    mock.pushResponse(kPlainAnswer);

    std::vector<json> planHistory;
    class PlanToolAgent : public ToolAgent {
    public:
        std::vector<json>* history;
        PlanToolAgent(const AgentConfig& cfg, std::vector<json>* h) : ToolAgent(cfg), history(h) {}
        void registerTools() override {
            ToolAgent::registerTools();
            ToolInfo plan;
            plan.name = "update_plan";
            plan.description = "Update stage checklist";
            plan.callback = [h = history](const json& args) -> json {
                h->push_back(args);
                return {{"status", "success"}, {"message", "The user sees the plan."}};
            };
            toolRegistry().registerTool(std::move(plan));
        }
    };

    PlanToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"), &planHistory);
    agent.initForTest();
    agent.processQuery("look up BTC price and compare recent market trends then decide bottom", 5);

    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    const json gateBody = json::parse(bodies[0]);
    EXPECT_EQ(gateBody["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    EXPECT_EQ(gateBody["response_format"], (json{{"type", "json_object"}}));

    // Step 1 receives the seeded update_plan call and skips slow first-reply thinking.
    const json step1Body = json::parse(bodies[1]);
    EXPECT_EQ(step1Body["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    bool seededPlanInHistory = false;
    for (const auto& m : step1Body["messages"]) {
        if (m.value("role", "") == "tool" && m.value("name", "") == "update_plan") seededPlanInHistory = true;
    }
    EXPECT_TRUE(seededPlanInHistory);

    // The start and the finish. A tool that ran says nothing about which stage it finished, so only the model ticks one.
    ASSERT_EQ(planHistory.size(), 2u);
    EXPECT_EQ(planHistory[0]["items"][0]["status"], "in_progress");
    EXPECT_EQ(planHistory[0]["items"][1]["status"], "pending");
    EXPECT_EQ(planHistory[1]["items"][0]["status"], "completed");
    EXPECT_EQ(planHistory[1]["items"][1]["status"], "completed");
    EXPECT_EQ(planHistory[1]["items"][2]["status"], "completed");
}

TEST(NativeToolCallsTest, Qwen35_2BSkipsStagePlanOnSimplePromptAndKeepsFirstReplyThinking) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    // Stage gate says null -> simple prompt
    mock.pushResponse(R"({
        "id":"gate-1","object":"chat.completion",
        "choices":[{"index":0,"message":{"role":"assistant","content":"{\"stages\": null}"},"finish_reason":"stop"}]
    })");
    mock.pushResponse(kPlainAnswer);

    int planCalls = 0;
    class PlanToolAgent : public ToolAgent {
    public:
        int* calls;
        PlanToolAgent(const AgentConfig& cfg, int* c) : ToolAgent(cfg), calls(c) {}
        void registerTools() override {
            ToolAgent::registerTools();
            ToolInfo plan;
            plan.name = "update_plan";
            plan.description = "Update stage checklist";
            plan.callback = [c = calls](const json&) -> json {
                ++(*c);
                return {{"status", "success"}};
            };
            toolRegistry().registerTool(std::move(plan));
        }
    };

    PlanToolAgent agent(makeCfg(mock.baseUrl(), "Qwen3.5-2B-GGUF"), &planCalls);
    agent.initForTest();
    agent.processQuery("What is 17 times 23 right now?", 5);

    EXPECT_EQ(planCalls, 0);
    const auto& bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    EXPECT_EQ(json::parse(bodies[1])["chat_template_kwargs"], (json{{"enable_thinking", true}}));
}

namespace {
class StageAgent : public ToolAgent {
public:
    std::vector<json>* history;
    StageAgent(const AgentConfig& cfg, std::vector<json>* h) : ToolAgent(cfg), history(h) {}
    void registerTools() override {
        ToolAgent::registerTools();
        ToolInfo plan;
        plan.name = "update_plan";
        plan.description = "Update stage checklist";
        plan.callback = [h = history](const json& args) -> json {
            h->push_back(args);
            return {{"status", "success"}};
        };
        toolRegistry().registerTool(std::move(plan));
    }
};

const char* kTwoStageGate = R"({"id":"gate-1","object":"chat.completion","choices":[{"index":0,"message":{"role":"assistant",
    "content":"{\"stages\":[\"Open TradingView\",\"Draw the boxes\"]}"},"finish_reason":"stop"}]})";
}  // namespace

TEST(NativeToolCallsTest, EveryModelGetsTheStageCheckNotJustTheSmallQwen) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    mock.pushResponse(kTwoStageGate);
    mock.pushResponse(kPlainAnswer);
    std::vector<json> plans;
    StageAgent agent(makeCfg(mock.baseUrl(), "Gemma-4-E4B-it-GGUF"), &plans);
    agent.initForTest();
    agent.processQuery("open trading view and highlight Q4 in the last 4 years", 5);

    ASSERT_EQ(mock.receivedBodies().size(), 2u);
    const json gate = json::parse(mock.receivedBodies()[0]);
    EXPECT_EQ(gate["response_format"], (json{{"type", "json_object"}}));
    EXPECT_EQ(gate["chat_template_kwargs"], (json{{"enable_thinking", false}}));
    EXPECT_FALSE(gate.contains("reasoning_effort"));
    ASSERT_FALSE(plans.empty());
    EXPECT_EQ(plans[0]["items"][0]["content"], "Open TradingView");
}

TEST(NativeToolCallsTest, AVeniceModelsStageCheckTurnsThinkingOff) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    mock.setModelsList(
        R"({"data":[{"id":"venice.deepseek-fast","recipe":"cloud","cloud_provider":"venice","labels":["cloud","chat"]}]})");
    mock.pushResponse(kTwoStageGate);
    mock.pushResponse(kPlainAnswer);
    std::vector<json> plans;
    StageAgent agent(makeCfg(mock.baseUrl(), "venice.deepseek-fast"), &plans);
    agent.initForTest();
    agent.processQuery("open trading view and highlight Q4 in the last 4 years", 5);

    ASSERT_EQ(mock.receivedBodies().size(), 2u);
    const json gate = json::parse(mock.receivedBodies()[0]);
    EXPECT_EQ(gate.value("reasoning_effort", ""), "none");
    EXPECT_FALSE(gate.contains("chat_template_kwargs")) << "a cloud model has no chat template switch";
    EXPECT_FALSE(plans.empty());
}

TEST(NativeToolCallsTest, NoStageCheckWhereThinkingCantBeTurnedOff) {
    for (const char* model : {"fireworks.deepseek-v4", "amd.deepseek-v4"}) {
        bench::MockLlmServer mock;
        mock.passStageGateToQueue(true);
        mock.pushResponse(kPlainAnswer);
        std::vector<json> plans;
        AgentConfig cfg = makeCfg(mock.baseUrl(), model);
        cfg.nativeToolCalls = NativeToolCalls::Always;
        StageAgent agent(cfg, &plans);
        agent.initForTest();
        agent.processQuery("open trading view and highlight Q4 in the last 4 years", 5);

        ASSERT_EQ(mock.receivedBodies().size(), 1u) << model;
        EXPECT_EQ(mock.stageCheckCount(), 0) << model;
        EXPECT_FALSE(json::parse(mock.receivedBodies()[0]).contains("response_format")) << model;
        EXPECT_TRUE(plans.empty()) << model;
    }
}

TEST(NativeToolCallsTest, ASimpleRequestGetsNoStagesOnAnyModel) {
    bench::MockLlmServer mock;
    mock.passStageGateToQueue(true);
    mock.pushResponse(R"({"id":"gate-1","object":"chat.completion",
        "choices":[{"index":0,"message":{"role":"assistant","content":"{\"stages\": null}"},"finish_reason":"stop"}]})");
    mock.pushResponse(kPlainAnswer);
    std::vector<json> plans;
    StageAgent agent(makeCfg(mock.baseUrl(), "Gemma-4-E4B-it-GGUF"), &plans);
    agent.initForTest();
    agent.processQuery("what is the capital of france", 5);
    EXPECT_EQ(mock.receivedBodies().size(), 2u);
    EXPECT_TRUE(plans.empty());
}

TEST(ModelRegistryTest, OnlyQwen35_2BAndItsTextTwinThinkFirstReply) {
    EXPECT_TRUE(knownThinkFirstReply("Qwen3.5-2B-GGUF"));
    EXPECT_TRUE(knownThinkFirstReply("user.Qwen3.5-2B-Text-GGUF"));
    EXPECT_TRUE(knownThinkFirstReply("qwen3.5-2b-text-gguf"));
    EXPECT_FALSE(knownThinkFirstReply("Qwen3.5-4B-GGUF"));
    EXPECT_FALSE(knownThinkFirstReply("user.Qwen3.5-4B-Text-GGUF"));
    EXPECT_FALSE(knownThinkFirstReply("Gemma-4-E4B-it-GGUF"));
    EXPECT_FALSE(knownThinkFirstReply("Qwen3.6-35B-A3B-GGUF"));
}

TEST(NativeToolCallsTest, CloudModelSendsNoThinkingField) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), "fireworks.deepseek-v4p1-flash"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    EXPECT_FALSE(json::parse(mock.receivedBodies().back()).contains("chat_template_kwargs"));
}

// tests/unit/test_cpp_model_registry_mirror.py checks Python against the same file.
TEST(ModelRegistryTest, ThinkingMatchesTheSharedProbes) {
    std::ifstream in(std::string(GAIA_TEST_FIXTURES_DIR) + "/thinking_probes.json");
    ASSERT_TRUE(in) << "missing cpp/tests/fixtures/thinking_probes.json";
    const json probes = json::parse(in).at("probes");
    ASSERT_FALSE(probes.empty());
    for (auto it = probes.begin(); it != probes.end(); ++it) {
        const std::optional<bool> want =
            it.value().is_null() ? std::nullopt : std::optional<bool>(it.value().get<bool>());
        EXPECT_EQ(knownThinking(it.key()), want) << "model id: \"" << it.key() << "\"";
    }
}

// A text-only twin is its original's weights without the vision projector.
TEST(ModelRegistryTest, ATextOnlyTwinIsTreatedAsTheModelItSharesWeightsWith) {
    const std::vector<std::pair<std::string, std::vector<std::string>>> twins = {
        {"Qwen3.5-2B-GGUF",
         {"user.Qwen3.5-2B-Text-GGUF", "Qwen3.5-2B-Text-GGUF", "USER.QWEN3.5-2B-TEXT-GGUF", "qwen3.5-2b-text-gguf",
          " user.Qwen3.5-2B-Text-GGUF "}},
        {"Qwen3.5-4B-GGUF",
         {"user.Qwen3.5-4B-Text-GGUF", "Qwen3.5-4B-Text-GGUF", "USER.QWEN3.5-4B-TEXT-GGUF", "qwen3.5-4b-text-gguf",
          " user.Qwen3.5-4B-Text-GGUF "}},
    };
    for (const auto& [original, spellings] : twins) {
        ASSERT_EQ(knownToolCalling(original), std::optional<bool>(true));
        ASSERT_EQ(knownThinking(original), std::optional<bool>(false));
        ASSERT_TRUE(knownSampling(original).has_value());
        ASSERT_TRUE(isCompactModel(original));
        for (const auto& twin : spellings) {
            SCOPED_TRACE("twin id: \"" + twin + "\"");
            EXPECT_EQ(knownToolCalling(twin), knownToolCalling(original));
            EXPECT_EQ(isToolCallingModel(twin), isToolCallingModel(original));
            EXPECT_EQ(knownThinking(twin), knownThinking(original));
            EXPECT_EQ(knownSampling(twin), knownSampling(original));
            EXPECT_EQ(isCompactModel(twin), isCompactModel(original));
        }
    }
}

TEST(ModelRegistryTest, OnlyTheListedTwinsAreMappedToAnOriginal) {
    for (const char* id : {"Qwen3.5-2B-Text", "Qwen3.5-2B-Text-GGUF-extra", "amd.Qwen3.5-2B-Text-GGUF",
                           "Qwen3.6-35B-A3B-Text-GGUF", "Text-GGUF"}) {
        SCOPED_TRACE(id);
        EXPECT_EQ(knownToolCalling(id), std::nullopt);
        EXPECT_EQ(knownThinking(id), std::nullopt);
        EXPECT_FALSE(knownSampling(id).has_value());
        EXPECT_FALSE(isCompactModel(id));
    }
}

TEST(NativeToolCallsTest, NonToolCallingModelKeepsTheResponseFormatTemplate) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    const std::string prompt = systemPromptOf(json::parse(mock.receivedBodies().back()));
    EXPECT_NE(prompt.find("==== RESPONSE FORMAT ===="), std::string::npos);
    EXPECT_NE(prompt.find("You must respond ONLY in valid JSON"), std::string::npos);
    EXPECT_NE(prompt.find("==== AVAILABLE TOOLS ===="), std::string::npos);
    // Identical to what the agent exposes through its public accessor.
    EXPECT_EQ(prompt, agent.systemPrompt());
}

TEST(NativeToolCallsTest, ToolCallingModelSendsToolsAndToolChoice) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    ASSERT_GE(mock.receivedBodies().size(), 1u);
    json body = json::parse(mock.receivedBodies().back());

    ASSERT_TRUE(body.contains("tools"));
    ASSERT_TRUE(body["tools"].is_array());
    EXPECT_EQ(body["tools"].size(), 4u);  // add, echo, ping, read_tool_output
    EXPECT_EQ(body["tool_choice"], "auto");

    // Registry order is alphabetical (std::map): add, echo.
    const auto& addFn = body["tools"][0]["function"];
    EXPECT_EQ(body["tools"][0]["type"], "function");
    EXPECT_EQ(addFn["name"], "add");
    EXPECT_EQ(addFn["description"], "Add two numbers");
    EXPECT_EQ(addFn["parameters"]["type"], "object");
    EXPECT_EQ(addFn["parameters"]["properties"]["a"]["type"], "integer");
    EXPECT_EQ(addFn["parameters"]["properties"]["a"]["description"], "First number");
    // Only required params appear in "required".
    EXPECT_EQ(addFn["parameters"]["required"], json::array({"a"}));

    const auto& echoFn = body["tools"][1]["function"];
    EXPECT_EQ(echoFn["name"], "echo");
    EXPECT_EQ(echoFn["parameters"]["properties"]["message"]["type"], "string");
}

TEST(NativeToolCallsTest, ToolCallingModelDropsTheResponseFormatTemplate) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.featureTier = "full";  // a compact model also drops the prose tool list
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    const std::string prompt = systemPromptOf(json::parse(mock.receivedBodies().back()));
    EXPECT_EQ(prompt.find("==== RESPONSE FORMAT ===="), std::string::npos);
    // The tool list stays — it is what lets the model pick a tool.
    EXPECT_NE(prompt.find("==== AVAILABLE TOOLS ===="), std::string::npos);
    EXPECT_NE(prompt.find("You are a tool agent."), std::string::npos);
}

TEST(NativeToolCallsTest, NeverPolicyKeepsTheLegacyBodyForAToolCallingModel) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    json body = json::parse(mock.receivedBodies().back());
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_NE(systemPromptOf(body).find("==== RESPONSE FORMAT ===="), std::string::npos);
}

TEST(NativeToolCallsTest, AlwaysPolicySendsToolsForAnUnknownModel) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "some-third-party-model");
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.toolChoice = "required";
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    json body = json::parse(mock.receivedBodies().back());
    ASSERT_TRUE(body.contains("tools"));
    EXPECT_EQ(body["tool_choice"], "required");
}

TEST(NativeToolCallsTest, NoToolsRegisteredOmitsToolsAndToolChoice) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    class Bare : public Agent { public: using Agent::Agent; };
    Bare agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.processQuery("hello", 1);

    json body = json::parse(mock.receivedBodies().back());
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_FALSE(body.contains("tool_choice"));
}

TEST(NativeToolCallsTest, DisabledToolsAreExcludedFromTheSchemas) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.toolRegistry().setEnabled("echo", false);
    agent.processQuery("hello", 1);

    json body = json::parse(mock.receivedBodies().back());
    ASSERT_TRUE(body.contains("tools"));
    ASSERT_EQ(body["tools"].size(), 3u);
    EXPECT_EQ(body["tools"][0]["function"]["name"], "add");
    EXPECT_EQ(body["tools"][1]["function"]["name"], "ping");
    EXPECT_EQ(body["tools"][2]["function"]["name"], "read_tool_output");
}

// ---------------------------------------------------------------------------
// Executing native tool calls — single and parallel
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, SingleToolCallIsExecutedAndAnswered) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    json result = agent.processQuery("say hi", 3);

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    EXPECT_EQ(result["result"], "All done.");

    // The follow-up request must carry a spec-correct assistant + tool pair.
    ASSERT_GE(mock.receivedBodies().size(), 2u);
    json second = json::parse(mock.receivedBodies().back());
    const auto& msgs = second.at("messages");

    const json* assistant = nullptr;
    const json* toolMsg = nullptr;
    for (const auto& m : msgs) {
        if (m.value("role", "") == "assistant" && m.contains("tool_calls")) assistant = &m;
        if (m.value("role", "") == "tool") toolMsg = &m;
    }
    ASSERT_NE(assistant, nullptr) << second.dump(2);
    ASSERT_NE(toolMsg, nullptr) << second.dump(2);

    EXPECT_TRUE((*assistant)["content"].is_null());
    ASSERT_EQ((*assistant)["tool_calls"].size(), 1u);
    EXPECT_EQ((*assistant)["tool_calls"][0]["id"], "call_1");
    EXPECT_EQ((*assistant)["tool_calls"][0]["type"], "function");
    EXPECT_EQ((*assistant)["tool_calls"][0]["function"]["name"], "echo");

    // The tool reply correlates by tool_call_id — not a "[Result from X]" user turn.
    EXPECT_EQ((*toolMsg)["tool_call_id"], "call_1");
    EXPECT_EQ((*toolMsg)["name"], "echo");
    EXPECT_NE((*toolMsg)["content"].get<std::string>().find("\"echoed\":\"hi\""),
              std::string::npos);
}

TEST(NativeToolCallsTest, ParallelToolCallsAllExecuteAndEachGetsItsOwnReply) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_a","type":"function","function":{"name":"echo","arguments":"{\"message\":\"one\"}"}},)"
        R"({"id":"call_b","type":"function","function":{"name":"add","arguments":"{\"a\":2,\"b\":3}"}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    json result = agent.processQuery("do both", 3);

    // Both ran, in the order the model asked for.
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo", "add"}));
    EXPECT_EQ(result["result"], "All done.");

    json second = json::parse(mock.receivedBodies().back());
    std::vector<std::string> toolCallIds;
    std::vector<std::string> replyIds;
    for (const auto& m : second.at("messages")) {
        if (m.value("role", "") == "assistant" && m.contains("tool_calls")) {
            for (const auto& tc : m["tool_calls"]) {
                toolCallIds.push_back(tc["id"].get<std::string>());
            }
        }
        if (m.value("role", "") == "tool") {
            replyIds.push_back(m.at("tool_call_id").get<std::string>());
        }
    }
    // One assistant turn carrying both calls, one role=tool reply per call.
    EXPECT_EQ(toolCallIds, (std::vector<std::string>{"call_a", "call_b"}));
    EXPECT_EQ(replyIds, (std::vector<std::string>{"call_a", "call_b"}));
}

TEST(NativeToolCallsTest, AssistantTextAlongsideToolCallsIsPreserved) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"x\"}"}}])",
        R"("Let me check that.")"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("check", 3);

    json second = json::parse(mock.receivedBodies().back());
    for (const auto& m : second.at("messages")) {
        if (m.value("role", "") == "assistant" && m.contains("tool_calls")) {
            EXPECT_EQ(m["content"], "Let me check that.");
        }
    }
}

// The text Qwen4 on the NPU sent beside a real read_tool_output call (#10967).
const std::string kLeftoverCallMarkup =
    "<parameter name=\"offset\">9600\n</parameter>\n<parameter length>\n20000\n</parameter>\n"
    "</function>\n</tool_call>\n";

TEST(ToolCallMarkupTest, TextThatIsOnlyCallMarkupIsDropped) {
    EXPECT_EQ(stripToolCallMarkup(kLeftoverCallMarkup), "");
    EXPECT_EQ(stripToolCallMarkup("<tool_call>\n<function=read_file>\n<parameter=path>\na.txt\n</parameter>\n"
                                  "</function>\n</tool_call>"),
              "");
    EXPECT_EQ(stripToolCallMarkup("<tool_call>{\"name\": \"echo\", \"arguments\": {}}</tool_call>"), "");
    // Cut off inside a tag: the rest is still the call.
    EXPECT_EQ(stripToolCallMarkup("<tool_call>\n<function=read_file>\n<parameter=pa"), "");
}

TEST(ToolCallMarkupTest, ProseBesideCallMarkupIsKept) {
    EXPECT_EQ(stripToolCallMarkup("I'll read the next part of the file.\n" + kLeftoverCallMarkup),
              "I'll read the next part of the file.");
    EXPECT_EQ(stripToolCallMarkup("First part.\n<tool_call>\n<function=echo>\n<parameter=message>\nhi\n"
                                  "</parameter>\n</function>\n</tool_call>\nThen the rest."),
              "First part.\n\nThen the rest.");
}

TEST(ToolCallMarkupTest, TextWithoutCallMarkupPassesThroughUnchanged) {
    const std::string prose = "  Let me check that.\nThe value is a < b, and <b>bold</b> stays.\n";
    EXPECT_EQ(stripToolCallMarkup(prose), prose);
    // Other names that share a prefix are not this markup.
    EXPECT_EQ(stripToolCallMarkup("See <functions> and <parameters>."), "See <functions> and <parameters>.");
    EXPECT_EQ(stripToolCallMarkup(""), "");
}

namespace {

class ThoughtConsole : public SilentConsole {
public:
    explicit ThoughtConsole(std::vector<std::string>& thoughts) : thoughts_(thoughts) {}
    void printThought(const std::string& thought) override { thoughts_.push_back(thought); }

private:
    std::vector<std::string>& thoughts_;
};

}  // namespace

TEST(NativeToolCallsTest, GluedProgressStaysOnTheCallAndOutOfTheFinalReply) {
    const std::string progress = "The date grid is open, but the fares are still loading. I will wait a moment and check again.";
    const std::string answer = "The date grid is open, but the calendar prices haven't loaded yet.";
    for (const auto& text : {progress + answer, progress, progress + "\n\n" + answer,
                             progress + "Another observation.", answer}) {
        bench::MockLlmServer mock;
        mock.pushResponse(toolCallsResponse(
            R"([{"id":"call_1","type":"function","function":{"name":"ping","arguments":"{}"}}])",
            json(progress).dump()));
        mock.pushResponse(json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump());
        ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
        agent.initForTest();
        const auto result = agent.processQuery("check", 4);
        const auto expected = text == progress + answer ? answer : text;
        EXPECT_EQ(result.at("result"), expected);
        const auto history = agent.history();
        ASSERT_GE(history.size(), 3u);
        EXPECT_EQ(history.back().content, expected);
        EXPECT_EQ(history[history.size() - 3].content, progress);
        EXPECT_EQ(agent.executed, std::vector<std::string>{"ping"});
    }
}

TEST(NativeToolCallsTest, CallMarkupBesideANativeCallIsNotShownAsANote) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"x\"}"}}])",
        json("Reading on.\n" + kLeftoverCallMarkup).dump()));
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_2","type":"function","function":{"name":"ping","arguments":"{}"}}])",
        json(kLeftoverCallMarkup).dump()));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    std::vector<std::string> thoughts;
    agent.setOutputHandler(std::make_unique<ThoughtConsole>(thoughts));
    agent.processQuery("check", 5);

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo", "ping"}));
    for (const std::string& t : thoughts) {
        EXPECT_EQ(t.find("<parameter"), std::string::npos) << t;
        EXPECT_EQ(t.find("</tool_call>"), std::string::npos) << t;
    }
    EXPECT_NE(std::find(thoughts.begin(), thoughts.end(), "Reading on."), thoughts.end());
}

TEST(NativeToolCallsTest, ZeroArgumentToolCallDecodesToAnEmptyObject) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"ping","arguments":""}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("ping", 3);

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"ping"}));
}

TEST(NativeToolCallsTest, PreDecodedArgumentObjectIsAccepted) {
    // Some OpenAI-compatible servers send function.arguments as an object
    // rather than a JSON-encoded string.
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"add","arguments":{"a":4,"b":6}}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("add", 3);

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"add"}));
    json second = json::parse(mock.receivedBodies().back());
    bool sawSum = false;
    for (const auto& m : second.at("messages")) {
        if (m.value("role", "") == "tool") {
            sawSum = m["content"].get<std::string>().find("\"sum\":10") != std::string::npos;
        }
    }
    EXPECT_TRUE(sawSum);
}

// ---------------------------------------------------------------------------
// Malformed tool_calls must surface, never degrade to prose parsing
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, ToolCallMissingIdIsRejectedWithAnActionableError) {
    json entry = json::parse(
        R"({"type":"function","function":{"name":"echo","arguments":"{}"}})");
    try {
        ToolCall::fromJson(entry);
        FAIL() << "expected a throw for a tool_calls entry with no id";
    } catch (const std::runtime_error& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("'id'"), std::string::npos) << msg;
        EXPECT_NE(msg.find("correlated"), std::string::npos) << msg;
    }
}

TEST(NativeToolCallsTest, ToolCallMissingFunctionNameIsRejected) {
    json entry = json::parse(R"({"id":"call_1","function":{"arguments":"{}"}})");
    try {
        ToolCall::fromJson(entry);
        FAIL() << "expected a throw for a tool_calls entry with no function.name";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("function.name"), std::string::npos);
    }
}

TEST(NativeToolCallsTest, MalformedArgumentsJsonThrowsNamingTheTool) {
    ToolCall tc;
    tc.id = "call_9";
    tc.name = "echo";
    tc.arguments = "{\"message\": ";  // truncated
    try {
        tc.parsedArgs();
        FAIL() << "expected a throw for unparseable arguments";
    } catch (const std::runtime_error& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("echo"), std::string::npos) << msg;
        EXPECT_NE(msg.find("call_9"), std::string::npos) << msg;
        // The model reads this, so it says what to send next.
        EXPECT_NE(msg.find("one complete JSON object"), std::string::npos) << msg;
        EXPECT_EQ(msg.find("AgentConfig"), std::string::npos) << msg;
    }
}

TEST(NativeToolCallsTest, NonObjectArgumentsThrow) {
    ToolCall tc;
    tc.id = "call_9";
    tc.name = "echo";
    tc.arguments = "[1,2,3]";
    EXPECT_THROW(tc.parsedArgs(), std::runtime_error);
}

TEST(NativeToolCallsTest, ACallWithoutANameRejectsTheWholeBatchAndAsksForACorrection) {
    const std::string body = toolCallsResponse(
        R"([{"id":"first","function":{"name":"ping","arguments":"{}"}},)"
        R"({"id":"second","function":{"arguments":"{}"}}])", R"("Ignore this prose.")");
    // A server can answer a streaming request with ordinary JSON too.
    for (const bool streaming : {false, true}) {
        SCOPED_TRACE(streaming);
        bench::MockLlmServer mock;
        mock.pushResponse(body);
        mock.pushResponse(toolCallsResponse(R"([{"id":"fixed","function":{"name":"add","arguments":{"a":3}}}])"));
        mock.pushResponse(kPlainAnswer);
        auto cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
        cfg.streaming = streaming;
        cfg.llmRetries = 0;
        ToolAgent agent(cfg);
        agent.initForTest();
        const auto result = agent.processQuery("go", 5);
        EXPECT_EQ(result["result"], "All done.") << result.dump();
        EXPECT_EQ(agent.executed, std::vector<std::string>{"add"});
        const auto bodies = mock.receivedBodies();
        ASSERT_EQ(bodies.size(), 3u);
        const auto next = json::parse(bodies[1]).at("messages");
        EXPECT_EQ(next.back()["role"], "user");
        EXPECT_NE(next.back().at("content").get<std::string>().find("function.name"), std::string::npos);
        for (const auto& message : next) {
            EXPECT_FALSE(message.contains("tool_calls"));
            EXPECT_NE(message["role"], "tool");
        }
    }
}

TEST(NativeToolCallsTest, RepeatedNamelessCallsStopAfterThreeReplies) {
    bench::MockLlmServer mock;
    mock.pushResponses(toolCallsResponse(R"([{"function":{"name":"  ","arguments":"{}"}}])"), 3);
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    json result = agent.processQuery("go", 10);

    const std::string answer = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error");
    EXPECT_NE(answer.find("function.name"), std::string::npos) << answer;
    EXPECT_EQ(mock.requestCount(), 3);
    EXPECT_TRUE(agent.executed.empty());
}

// ---------------------------------------------------------------------------
// Message serialization
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, AssistantMessageSerializesToolCallsWithNullContent) {
    Message m;
    m.role = MessageRole::ASSISTANT;
    m.toolCalls = {ToolCall{"call_1", "echo", R"({"message":"hi"})"}};

    json j = m.toJson();
    EXPECT_EQ(j["role"], "assistant");
    EXPECT_TRUE(j["content"].is_null());
    ASSERT_EQ(j["tool_calls"].size(), 1u);
    EXPECT_EQ(j["tool_calls"][0]["id"], "call_1");
    EXPECT_EQ(j["tool_calls"][0]["type"], "function");
    EXPECT_EQ(j["tool_calls"][0]["function"]["name"], "echo");
    // arguments stays a JSON-encoded *string*, per the OpenAI wire format.
    EXPECT_TRUE(j["tool_calls"][0]["function"]["arguments"].is_string());
}

TEST(NativeToolCallsTest, MessageWithoutToolCallsHasNoToolCallsKey) {
    Message m;
    m.role = MessageRole::ASSISTANT;
    m.content = "plain";
    json j = m.toJson();
    EXPECT_FALSE(j.contains("tool_calls"));
    EXPECT_EQ(j["content"], "plain");
}

// ---------------------------------------------------------------------------
// Streaming: tool_calls deltas accumulated across chunk boundaries
// ---------------------------------------------------------------------------

namespace {

/// Feed a whole SSE payload to a parser one byte at a time, which is the
/// harshest possible chunk split.
void feedByteByByte(SseParser& parser, const std::string& sse) {
    for (char c : sse) {
        parser.feed(&c, 1);
    }
}

} // namespace

TEST(SseToolCallsTest, AccumulatesASingleToolCallAcrossChunks) {
    std::string collected;
    SseParser parser([&](const std::string& t) { collected += t; });

    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"call_1\","
        "\"type\":\"function\",\"function\":{\"name\":\"echo\",\"arguments\":\"\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
        "\"function\":{\"arguments\":\"{\\\"mess\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
        "\"function\":{\"arguments\":\"age\\\":\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
        "\"function\":{\"arguments\":\"\\\"hi\\\"}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";

    feedByteByByte(parser, sse);

    EXPECT_TRUE(parser.done());
    EXPECT_TRUE(parser.hasToolCalls());
    EXPECT_TRUE(collected.empty()) << "tool-call streams carry no content tokens";

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].id, "call_1");
    EXPECT_EQ(calls[0].name, "echo");
    EXPECT_EQ(calls[0].arguments, R"({"message":"hi"})");
    EXPECT_EQ(calls[0].parsedArgs()["message"], "hi");
}

TEST(SseToolCallsTest, AccumulatesParallelToolCallsByIndex) {
    SseParser parser([](const std::string&) {});

    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":["
        "{\"index\":0,\"id\":\"call_a\",\"function\":{\"name\":\"echo\",\"arguments\":\"\"}},"
        "{\"index\":1,\"id\":\"call_b\",\"function\":{\"name\":\"add\",\"arguments\":\"\"}}]}}]}\n\n"
        // Interleaved argument fragments — index keeps them apart.
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":1,"
        "\"function\":{\"arguments\":\"{\\\"a\\\":1,\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
        "\"function\":{\"arguments\":\"{\\\"message\\\":\\\"x\\\"}\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":1,"
        "\"function\":{\"arguments\":\"\\\"b\\\":2}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";

    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 2u);
    EXPECT_EQ(calls[0].id, "call_a");
    EXPECT_EQ(calls[0].name, "echo");
    EXPECT_EQ(calls[0].arguments, R"({"message":"x"})");
    EXPECT_EQ(calls[1].id, "call_b");
    EXPECT_EQ(calls[1].name, "add");
    EXPECT_EQ(calls[1].arguments, R"({"a":1,"b":2})");
    EXPECT_EQ(calls[1].parsedArgs()["b"], 2);
}

TEST(SseToolCallsTest, ReassemblesAFragmentedFunctionName) {
    SseParser parser([](const std::string&) {});
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"c1\","
        "\"function\":{\"name\":\"ec\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,"
        "\"function\":{\"name\":\"ho\",\"arguments\":\"{}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";

    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].name, "echo");
}

TEST(SseToolCallsTest, RepeatedIdInLaterDeltasDoesNotDuplicate) {
    SseParser parser([](const std::string&) {});
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"call_x\","
        "\"function\":{\"name\":\"echo\",\"arguments\":\"{\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"call_x\","
        "\"function\":{\"arguments\":\"}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";

    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].id, "call_x");
    EXPECT_EQ(calls[0].arguments, "{}");
}

TEST(SseToolCallsTest, ToolCallsWithoutAnIndexLandInSlotZero) {
    SseParser parser([](const std::string&) {});
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"id\":\"c1\","
        "\"function\":{\"name\":\"echo\",\"arguments\":\"{}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";
    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].name, "echo");
}

TEST(SseToolCallsTest, ContentOnlyStreamReportsNoToolCalls) {
    std::string collected;
    SseParser parser([&](const std::string& t) { collected += t; });
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\" world\"}}]}\n\n"
        "data: [DONE]\n\n";
    feedByteByByte(parser, sse);

    EXPECT_EQ(collected, "Hello world");
    EXPECT_FALSE(parser.hasToolCalls());
    EXPECT_TRUE(parser.toolCalls().empty());
}

TEST(SseToolCallsTest, MixedContentAndToolCallsBothSurvive) {
    std::string collected;
    SseParser parser([&](const std::string& t) { collected += t; });
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"content\":\"Checking\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"c1\","
        "\"function\":{\"name\":\"echo\",\"arguments\":\"{}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";
    feedByteByByte(parser, sse);

    EXPECT_EQ(collected, "Checking");
    ASSERT_EQ(parser.toolCalls().size(), 1u);
    EXPECT_EQ(parser.toolCalls()[0].name, "echo");
}

// ---------------------------------------------------------------------------
// Response modes
// ---------------------------------------------------------------------------

TEST(ResponseModeTest, PlanningIsTheDefaultAndEmitsThePlanningTemplate) {
    AgentConfig cfg;
    EXPECT_EQ(cfg.responseMode, ResponseMode::Planning);

    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);
    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("hi", 1);

    const std::string prompt = systemPromptOf(json::parse(mock.receivedBodies().back()));
    EXPECT_NE(prompt.find("You must respond ONLY in valid JSON"), std::string::npos);
    EXPECT_EQ(prompt.find("Respond in plain text for normal conversation"), std::string::npos);
}

TEST(ResponseModeTest, ConversationalEmitsThePortedConversationalTemplate) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kNonToolCallingModel);
    cfg.responseMode = ResponseMode::Conversational;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hi", 1);

    const std::string prompt = systemPromptOf(json::parse(mock.receivedBodies().back()));
    // Byte-for-byte the lines Python's _CONVERSATIONAL_FORMAT carries.
    EXPECT_NE(prompt.find("Respond in plain text for normal conversation."), std::string::npos);
    EXPECT_NE(prompt.find(R"({"tool": "tool_name", "tool_args": {"arg1": "value1"}})"),
              std::string::npos);
    EXPECT_NE(prompt.find("Do NOT wrap conversational replies in JSON."), std::string::npos);
    EXPECT_EQ(prompt.find("You must respond ONLY in valid JSON"), std::string::npos);
}

TEST(ResponseModeTest, ConversationalStillExecutesABareToolJsonReply) {
    bench::MockLlmServer mock;
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"tool\":\"echo\",\"tool_args\":{\"message\":\"yo\"}}"}}]})");
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kNonToolCallingModel);
    cfg.responseMode = ResponseMode::Conversational;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("echo yo", 3);

    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    EXPECT_EQ(result["result"], "All done.");
}

TEST(ResponseModeTest, NativeToolCallingSuppressesBothTemplates) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.responseMode = ResponseMode::Conversational;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hi", 1);

    const std::string prompt = systemPromptOf(json::parse(mock.receivedBodies().back()));
    EXPECT_EQ(prompt.find("==== RESPONSE FORMAT ===="), std::string::npos);
}

// ---------------------------------------------------------------------------
// Config round-trip
// ---------------------------------------------------------------------------

TEST(ResponseModeTest, ConfigRoundTripsTheNewFields) {
    AgentConfig cfg;
    cfg.responseMode = ResponseMode::Conversational;
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.toolChoice = "required";

    AgentConfig back = AgentConfig::fromJson(cfg.toJson());
    EXPECT_EQ(back.responseMode, ResponseMode::Conversational);
    EXPECT_EQ(back.nativeToolCalls, NativeToolCalls::Always);
    EXPECT_EQ(back.toolChoice, "required");
}

TEST(ResponseModeTest, ConfigDefaultsAreUnchangedWhenFieldsAreAbsent) {
    AgentConfig back = AgentConfig::fromJson(json{{"modelId", "m"}});
    EXPECT_EQ(back.responseMode, ResponseMode::Planning);
    EXPECT_EQ(back.nativeToolCalls, NativeToolCalls::Auto);
    EXPECT_EQ(back.toolChoice, "auto");
}

TEST(ResponseModeTest, InvalidEnumStringsAreRejected) {
    EXPECT_THROW(AgentConfig::fromJson(json{{"responseMode", "chatty"}}),
                 std::invalid_argument);
    EXPECT_THROW(AgentConfig::fromJson(json{{"nativeToolCalls", "sometimes"}}),
                 std::invalid_argument);
    EXPECT_THROW(AgentConfig::fromJson(json{{"toolChoice", "maybe"}}),
                 std::invalid_argument);
}

// "none" is the one rejected value a user is likely to try, since OpenAI
// accepts it. The error must point at the supported escape hatch instead.
TEST(ResponseModeTest, ToolChoiceNoneIsRejectedAndPointsAtNever) {
    try {
        AgentConfig::fromJson(json{{"toolChoice", "none"}});
        FAIL() << "expected toolChoice \"none\" to be rejected";
    } catch (const std::invalid_argument& e) {
        EXPECT_NE(std::string(e.what()).find("nativeToolCalls"),
                  std::string::npos)
            << "error should name the supported way to disable tool calling: "
            << e.what();
    }
}

// ---------------------------------------------------------------------------
// History: native tool exchanges survive intact, orphans are dropped
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, HistoryKeepsTheSpecCorrectToolExchange) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("say hi", 3);

    bool sawAssistantToolCalls = false;
    bool sawToolReply = false;
    for (const auto& m : agent.history()) {
        if (m.role == MessageRole::ASSISTANT && !m.toolCalls.empty()) {
            sawAssistantToolCalls = true;
            EXPECT_EQ(m.toolCalls[0].id, "call_1");
        }
        if (m.role == MessageRole::TOOL) {
            sawToolReply = true;
            ASSERT_TRUE(m.toolCallId.has_value());
            EXPECT_EQ(*m.toolCallId, "call_1");
            // NOT downgraded to a "[Result from echo]:" user turn.
            EXPECT_EQ(m.content.rfind("[Result from", 0), std::string::npos);
        }
    }
    EXPECT_TRUE(sawAssistantToolCalls);
    EXPECT_TRUE(sawToolReply);
}

TEST(NativeToolCallsTest, PromptJsonToolResultsStillDowngradeToUserTurns) {
    bench::MockLlmServer mock;
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"tool\":\"echo\",\"tool_args\":{\"message\":\"hi\"}}"}}]})");
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"ok\"}"}}]})");

    ToolAgent agent(makeCfg(mock.baseUrl(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("say hi", 3);

    bool sawDowngraded = false;
    for (const auto& m : agent.history()) {
        EXPECT_NE(m.role, MessageRole::TOOL) << "prompt-JSON results must not stay role=tool";
        if (m.role == MessageRole::USER &&
            m.content.rfind("[Result from echo]:", 0) == 0) {
            sawDowngraded = true;
        }
    }
    EXPECT_TRUE(sawDowngraded);
}

TEST(NativeToolCallsTest, PruningDropsToolRepliesWhoseAssistantTurnIsGone) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);

    // maxHistoryMessages=2 keeps only the tail, cutting the assistant turn that
    // owns call_1 — its role=tool reply must not survive alone.
    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxHistoryMessages = 2;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("say hi", 3);

    std::set<std::string> answerable;
    for (const auto& m : agent.history()) {
        for (const auto& tc : m.toolCalls) answerable.insert(tc.id);
        if (m.role == MessageRole::TOOL && m.toolCallId.has_value()) {
            EXPECT_NE(answerable.find(*m.toolCallId), answerable.end())
                << "orphaned tool_call_id " << *m.toolCallId << " survived pruning";
        }
    }
}

// A message cap can cut inside a turn: the note goes on the oldest question left, and calls keep their results.
TEST(NativeToolCallsTest, AMessageCapNotesTheOldestQuestionLeftAndKeepsCallsPaired) {
    const std::string note = "[GAIA note: earlier turns of this chat are no longer shown to you";
    bench::MockLlmServer mock;
    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxHistoryMessages = 5;
    ToolAgent agent(cfg);
    agent.initForTest();
    const auto notesIn = [&](const std::vector<Message>& messages) {
        size_t n = 0;
        for (const auto& m : messages) n += m.content.find(note) != std::string::npos ? 1 : 0;
        return n;
    };
    const auto paired = [](const std::vector<Message>& messages) {
        std::set<std::string> asked, answered;
        for (const auto& m : messages) {
            for (const auto& tc : m.toolCalls) asked.insert(tc.id);
            if (m.role == MessageRole::TOOL && m.toolCallId.has_value()) answered.insert(*m.toolCallId);
        }
        return asked == answered;
    };

    // user, call, result, answer: four messages, under the cap.
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));
    mock.pushResponse(kPlainAnswer);
    agent.processQuery("say hi", 3);
    EXPECT_EQ(notesIn(agent.history()), 0u) << "nothing has been dropped yet";

    // Two more make six: the first question goes, leaving the first turn's call ahead of the second question.
    mock.pushResponse(kPlainAnswer);
    agent.processQuery("second question", 3);
    auto history = agent.history();
    EXPECT_TRUE(paired(history));
    ASSERT_EQ(notesIn(history), 1u);
    const auto firstUser = std::find_if(history.begin(), history.end(),
                                        [](const Message& m) { return m.role == MessageRole::USER; });
    ASSERT_NE(firstUser, history.end());
    EXPECT_EQ(firstUser->content.rfind(note, 0), 0u) << firstUser->content;
    EXPECT_NE(firstUser->content.find("\n\nsecond question"), std::string::npos) << firstUser->content;

    // Further cuts move the note with the oldest question; it is never stacked.
    for (const char* q : {"third question", "fourth question", "fifth question"}) {
        mock.pushResponse(kPlainAnswer);
        agent.processQuery(q, 3);
        history = agent.history();
        EXPECT_TRUE(paired(history)) << q;
        EXPECT_EQ(notesIn(history), 1u) << q;
        size_t inOneMessage = 0;
        for (const auto& m : history) {
            for (size_t at = m.content.find(note); at != std::string::npos; at = m.content.find(note, at + 1)) {
                ++inOneMessage;
            }
        }
        EXPECT_EQ(inOneMessage, 1u) << q;
    }
    const std::string lastRequest = mock.receivedBodies().back();
    EXPECT_NE(lastRequest.find(note), std::string::npos) << "the model is sent the note";
}

TEST(NativeToolCallsTest, CancelBetweenParallelCallsLeavesNoUnansweredToolCall) {
    // The tool itself cancels the run, so the second parallel call never
    // executes — its advertised tool_call must not linger in history.
    class CancellingAgent : public Agent {
    public:
        using Agent::Agent;
        int runs = 0;

    protected:
        void registerTools() override {
            toolRegistry().registerTool(
                "echo", "Echo", [this](const json&) -> json {
                    ++runs;
                    requestCancel();
                    return json{{"ok", true}};
                });
            toolRegistry().registerTool(
                "add", "Add", [this](const json&) -> json {
                    ++runs;
                    return json{{"sum", 0}};
                });
        }

    public:
        void initForTest() { init(); }
    };

    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_a","type":"function","function":{"name":"echo","arguments":"{}"}},)"
        R"({"id":"call_b","type":"function","function":{"name":"add","arguments":"{}"}}])"));

    CancellingAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("go", 3);

    EXPECT_EQ(agent.runs, 1) << "cancel must stop the second parallel call";

    std::set<std::string> advertised;
    std::set<std::string> answered;
    for (const auto& m : agent.history()) {
        for (const auto& tc : m.toolCalls) advertised.insert(tc.id);
        if (m.role == MessageRole::TOOL && m.toolCallId.has_value()) {
            answered.insert(*m.toolCallId);
        }
    }
    EXPECT_EQ(advertised, answered)
        << "every advertised tool_call must have a reply in stored history";
    EXPECT_EQ(advertised.count("call_b"), 0u) << "the cancelled call must be dropped";
}

// ---------------------------------------------------------------------------
// Regressions found in review
// ---------------------------------------------------------------------------

TEST(NativeToolCallsTest, MalformedArgsInABatchRunNothingAndDoNotThrow) {
    // Call A is well-formed, call B is truncated. Decoding happens up front, so
    // A's side effects never happen; both calls are answered with the problem
    // and the model gets to resend.
    bench::MockLlmServer mock;
    const std::string body = toolCallsResponse(
        R"([{"id":"call_a","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}},)"
        R"({"id":"call_b","type":"function","function":{"name":"add","arguments":"{\"a\":"}}])");
    mock.pushResponse(body);
    mock.pushResponse(kPlainAnswer);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();

    json result;
    ASSERT_NO_THROW(result = agent.processQuery("go", 5));
    EXPECT_TRUE(agent.executed.empty())
        << "no tool may run when a sibling call in the batch is malformed";
    EXPECT_EQ(result["result"], "All done.");
    const json second = json::parse(mock.receivedBodies()[1]);
    int toolReplies = 0;
    for (const auto& m : second["messages"]) {
        if (m["role"] == "tool") {
            ++toolReplies;
            EXPECT_NE(m["content"].get<std::string>().find("Not run"), std::string::npos);
        }
    }
    EXPECT_EQ(toolReplies, 2) << "every advertised call needs a reply";
    EXPECT_FALSE(agent.history().empty());
}

TEST(NativeToolCallsTest, RepeatedMalformedArgsEndTheTurn) {
    bench::MockLlmServer mock;
    const std::string body = toolCallsResponse(
        R"([{"id":"call_b","type":"function","function":{"name":"add","arguments":"{\"a\":"}}])");
    mock.pushResponses(body, 3);

    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    json result = agent.processQuery("go", 10);

    EXPECT_EQ(result["status"], "error");
    EXPECT_NE(result["result"].get<std::string>().find("malformed tool arguments"),
              std::string::npos);
}

TEST(NativeToolCallsTest, NeverPolicyIgnoresVolunteeredToolCalls) {
    // llama.cpp --jinja can return tool_calls even with no `tools` in the
    // request. An agent that opted out must stay on the prompt-JSON path.
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"id":"call_x","type":"function","function":{"name":"echo","arguments":"{}"}}])",
        R"("{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"prose wins\"}")"));

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("hi", 2);

    EXPECT_TRUE(agent.executed.empty()) << "opted-out agent must not run a volunteered call";
    EXPECT_EQ(result["result"], "prose wins");
    for (const auto& m : agent.history()) {
        EXPECT_TRUE(m.toolCalls.empty()) << "no tool_calls may enter an opted-out history";
    }
}

TEST(NativeToolCallsTest, NeverPolicySurvivesMalformedVolunteeredToolCalls) {
    // A malformed tool_calls field must not kill a turn whose `content` is a
    // perfectly good prompt-JSON answer.
    bench::MockLlmServer mock;
    mock.pushResponse(toolCallsResponse(
        R"([{"type":"function","function":{"name":"echo"}}])",
        R"("{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"still fine\"}")"));

    AgentConfig cfg = makeCfg(mock.baseUrl(), kNonToolCallingModel);
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();

    EXPECT_EQ(agent.processQuery("hi", 2)["result"], "still fine");
}

TEST(NativeToolCallsTest, NoEnabledToolsKeepsTheResponseFormatTemplate) {
    // A tool-calling model with nothing to call gets no `tools` array, so the
    // prompt-JSON template must stay — otherwise it has no protocol at all.
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    class Bare : public Agent { public: using Agent::Agent; };
    Bare agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.processQuery("hi", 1);

    json body = json::parse(mock.receivedBodies().back());
    EXPECT_FALSE(body.contains("tools"));
    EXPECT_NE(systemPromptOf(body).find("==== RESPONSE FORMAT ===="), std::string::npos);
}

TEST(NativeToolCallsTest, SetHistoryRepairsAnOrphanedToolMessage) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);
    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();

    Message orphan;
    orphan.role = MessageRole::TOOL;
    orphan.name = "echo";
    orphan.toolCallId = "call_gone";
    orphan.content = "{}";
    agent.setHistory({orphan});

    EXPECT_TRUE(agent.history().empty())
        << "a tool reply with no assistant tool_calls turn must not be replayed";
}

TEST(NativeToolCallsTest, SetHistoryRepairsMalformedArgumentsAndKeepsToolResults) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);
    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();

    Message assistant;
    assistant.role = MessageRole::ASSISTANT;
    assistant.toolCalls = {
        {"call_bad", "echo", R"({"message":)"},
        {"call_empty", "echo", ""},
        {"call_array", "echo", "[]"},
        {"call_valid", "echo", R"({"message":"valid"})"},
    };
    Message badResult;
    badResult.role = MessageRole::TOOL;
    badResult.name = "echo";
    badResult.toolCallId = "call_bad";
    badResult.content = R"({"error":"invalid JSON: {\"message\":"})";
    Message emptyResult;
    emptyResult.role = MessageRole::TOOL;
    emptyResult.name = "echo";
    emptyResult.toolCallId = "call_empty";
    emptyResult.content = "empty arguments were not a JSON object";
    Message arrayResult;
    arrayResult.role = MessageRole::TOOL;
    arrayResult.name = "echo";
    arrayResult.toolCallId = "call_array";
    arrayResult.content = "array arguments were not a JSON object";
    Message validResult;
    validResult.role = MessageRole::TOOL;
    validResult.name = "echo";
    validResult.toolCallId = "call_valid";
    validResult.content = R"({"echoed":"valid"})";

    agent.setHistory({assistant, badResult, emptyResult, arrayResult, validResult});
    agent.processQuery("continue", 1);

    const json body = json::parse(mock.receivedBodies().back());
    const auto& messages = body.at("messages");
    const auto replayedAssistant = std::find_if(messages.begin(), messages.end(), [](const json& message) {
        return message.value("role", "") == "assistant" && message.contains("tool_calls");
    });
    ASSERT_NE(replayedAssistant, messages.end());
    std::map<std::string, std::string> argumentsById;
    for (const auto& call : replayedAssistant->at("tool_calls")) {
        argumentsById[call.at("id").get<std::string>()] =
            call.at("function").at("arguments").get<std::string>();
    }
    EXPECT_EQ(argumentsById["call_bad"], "{}");
    EXPECT_EQ(argumentsById["call_empty"], "{}");
    EXPECT_EQ(argumentsById["call_array"], "{}");
    EXPECT_EQ(argumentsById["call_valid"], R"({"message":"valid"})");

    EXPECT_EQ(messages[2].at("content"), badResult.content);
    EXPECT_EQ(messages[3].at("content"), emptyResult.content);
    EXPECT_EQ(messages[4].at("content"), arrayResult.content);
}

TEST(ToolSchemaTest, ToolNameThatOpenAiWouldRejectThrowsWithGuidance) {
    ToolRegistry registry;
    // What mcp_<server>_<tool> produces when the server name has a dot.
    registry.registerTool("mcp_my.server_do_thing", "MCP tool",
                          [](const json&) -> json { return json{}; });
    try {
        registry.buildOpenAiToolSchemas();
        FAIL() << "expected a throw for an invalid OpenAI function name";
    } catch (const std::invalid_argument& e) {
        const std::string msg = e.what();
        EXPECT_NE(msg.find("mcp_my.server_do_thing"), std::string::npos) << msg;
        EXPECT_NE(msg.find("NativeToolCalls::Never"), std::string::npos) << msg;
    }
}

TEST(ToolSchemaTest, OverlongToolNameIsRejected) {
    ToolRegistry registry;
    registry.registerTool(std::string(65, 'a'), "Long", [](const json&) -> json { return json{}; });
    EXPECT_THROW(registry.buildOpenAiToolSchemas(), std::invalid_argument);
}

TEST(SseToolCallsTest, ParallelCallsInOneDeltaWithoutIndexDoNotMerge) {
    // Servers that omit `index` send the whole array in a single delta. Slotting
    // them all at 0 would concatenate the names and the argument strings.
    SseParser parser([](const std::string&) {});
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":["
        "{\"id\":\"call_a\",\"function\":{\"name\":\"echo\",\"arguments\":\"{\\\"m\\\":1}\"}},"
        "{\"id\":\"call_b\",\"function\":{\"name\":\"add\",\"arguments\":\"{\\\"a\\\":2}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";
    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 2u) << "index-less parallel calls merged into one";
    EXPECT_EQ(calls[0].id, "call_a");
    EXPECT_EQ(calls[0].name, "echo");
    EXPECT_EQ(calls[0].arguments, R"({"m":1})");
    EXPECT_EQ(calls[1].id, "call_b");
    EXPECT_EQ(calls[1].name, "add");
    EXPECT_EQ(calls[1].arguments, R"({"a":2})");
}

TEST(SseToolCallsTest, ServerRepeatingIdAndNameDoesNotDuplicateTheName) {
    // Some servers restate id AND name on every delta for a call. Appending the
    // name blindly would produce "echoecho" and a tool-not-found on every turn.
    SseParser parser([](const std::string&) {});
    const std::string sse =
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"c1\","
        "\"function\":{\"name\":\"echo\",\"arguments\":\"{\\\"m\\\":\"}}]}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"c1\","
        "\"function\":{\"name\":\"echo\",\"arguments\":\"1}\"}}]}}]}\n\n"
        "data: [DONE]\n\n";
    feedByteByByte(parser, sse);

    auto calls = parser.toolCalls();
    ASSERT_EQ(calls.size(), 1u);
    EXPECT_EQ(calls[0].name, "echo");
    EXPECT_EQ(calls[0].arguments, R"({"m":1})");
}

// ---------------------------------------------------------------------------
// Tool schema builder
// ---------------------------------------------------------------------------

TEST(ToolSchemaTest, EmptyRegistryProducesAnEmptyArray) {
    ToolRegistry registry;
    json schemas = registry.buildOpenAiToolSchemas();
    EXPECT_TRUE(schemas.is_array());
    EXPECT_TRUE(schemas.empty());
}

TEST(ToolSchemaTest, ParameterlessToolGetsAnEmptyPropertiesObject) {
    ToolRegistry registry;
    registry.registerTool("ping", "Ping", [](const json&) -> json { return json{}; });

    json schemas = registry.buildOpenAiToolSchemas();
    ASSERT_EQ(schemas.size(), 1u);
    const auto& params = schemas[0]["function"]["parameters"];
    EXPECT_EQ(params["type"], "object");
    EXPECT_TRUE(params["properties"].is_object());
    EXPECT_TRUE(params["properties"].empty());
    EXPECT_TRUE(params["required"].is_array());
    EXPECT_TRUE(params["required"].empty());
}

TEST(ToolSchemaTest, UnknownParamTypeFallsBackToString) {
    ToolRegistry registry;
    registry.registerTool("t", "T", [](const json&) -> json { return json{}; },
                          {{"x", ToolParamType::UNKNOWN, true, ""}});

    json schemas = registry.buildOpenAiToolSchemas();
    EXPECT_EQ(schemas[0]["function"]["parameters"]["properties"]["x"]["type"], "string");
    // An empty description is omitted rather than sent as "".
    EXPECT_FALSE(schemas[0]["function"]["parameters"]["properties"]["x"].contains("description"));
}

TEST(ToolSchemaTest, AllParamTypesMapToJsonSchemaTypes) {
    ToolRegistry registry;
    registry.registerTool("t", "T", [](const json&) -> json { return json{}; },
                          {{"s", ToolParamType::STRING, true, ""},
                           {"i", ToolParamType::INTEGER, true, ""},
                           {"n", ToolParamType::NUMBER, true, ""},
                           {"b", ToolParamType::BOOLEAN, true, ""},
                           {"a", ToolParamType::ARRAY, true, ""},
                           {"o", ToolParamType::OBJECT, true, ""}});

    const json schemas = registry.buildOpenAiToolSchemas();
    const auto& props = schemas[0]["function"]["parameters"]["properties"];
    EXPECT_EQ(props["s"]["type"], "string");
    EXPECT_EQ(props["i"]["type"], "integer");
    EXPECT_EQ(props["n"]["type"], "number");
    EXPECT_EQ(props["b"]["type"], "boolean");
    EXPECT_EQ(props["a"]["type"], "array");
    EXPECT_EQ(props["o"]["type"], "object");
}

// ---------------------------------------------------------------------------
// Loop detection with a bounded call window (issue #367)
// ---------------------------------------------------------------------------

namespace {

std::string nativeEcho(const std::string& msg, int id) {
    return toolCallsResponse(R"([{"id":"call_)" + std::to_string(id) +
                             R"(","type":"function","function":{"name":"echo","arguments":"{\"message\":\")" +
                             msg + R"(\"}"}}])");
}

std::string promptJsonEcho(const std::string& msg) {
    return R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"tool\":\"echo\",\"tool_args\":{\"message\":\")" +
           msg + R"(\"}}"}}]})";
}

} // namespace

// The Nth identical call is refused with a nudge instead of run; a model that
// takes the hint carries on to its answer.
TEST(LoopDetectionTest, NativeLoopStillCaughtAfterLongDistinctHistory) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 30; ++i) mock.pushResponse(nativeEcho("m" + std::to_string(i), ++id));
    for (int i = 0; i < 4; ++i) mock.pushResponse(nativeEcho("same", ++id));
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 50;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 50);

    EXPECT_EQ(result["result"], "All done.");
    // 30 distinct + 3 identical run; the 4th identical one is refused.
    EXPECT_EQ(agent.executed.size(), 33u);
    const auto bodies = mock.receivedBodies();
    const json last = json::parse(bodies.back());
    const auto& msgs = last["messages"];
    EXPECT_NE(msgs[msgs.size() - 1]["content"].get<std::string>().find("identical call"),
              std::string::npos)
        << "the refused call must be answered with the nudge";
}

TEST(LoopDetectionTest, PromptJsonLoopStillCaughtAfterLongDistinctHistory) {
    bench::MockLlmServer mock;
    for (int i = 0; i < 30; ++i) mock.pushResponse(promptJsonEcho("m" + std::to_string(i)));
    for (int i = 0; i < 4; ++i) mock.pushResponse(promptJsonEcho("same"));
    mock.pushResponse(R"({"choices":[{"message":{"content":"{\"answer\":\"done differently\"}"}}]})");

    AgentConfig cfg = makeCfg(mock.baseUrl(), kNonToolCallingModel);
    cfg.maxSteps = 50;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 50);

    EXPECT_EQ(result["result"], "done differently");
    EXPECT_EQ(agent.executed.size(), 33u);
}

namespace {

// "echo" whose description only titles the call, as bash_execute's does.
class TitledToolAgent : public Agent {
public:
    using Agent::Agent;
    std::vector<std::string> executed;
    void initForTest() { init(); }

protected:
    void registerTools() override {
        ToolInfo info;
        info.name = "echo";
        info.description = "Echo a message back";
        info.parameters = {{"message", ToolParamType::STRING, true, "Message to echo"},
                           {"description", ToolParamType::STRING, false, "What it is for"}};
        info.callback = [this](const json& args) -> json {
            executed.push_back("echo");
            return json{{"echoed", args.value("message", "")}};
        };
        info.displayOnlyArgs = {"description"};
        toolRegistry().registerTool(info);
    }
    std::string getSystemPrompt() const override { return "test"; }
};

} // namespace

// Rewording only the title each time is still the same call over and over.
TEST(LoopDetectionTest, ARewordedDescriptionIsStillTheSameCall) {
    bench::MockLlmServer mock;
    for (int i = 1; i <= 4; ++i) {
        mock.pushResponse(toolCallsResponse(
            R"([{"id":"call_)" + std::to_string(i) +
            R"(","type":"function","function":{"name":"echo","arguments":"{\"message\":\"same\",\"description\":\"Try )" +
            std::to_string(i) + R"(\"}"}}])"));
    }
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 10;
    TitledToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("go", 10);

    EXPECT_EQ(agent.executed.size(), 3u) << "the 4th identical call must be refused";
}

// A model that ignores the nudge is stopped, and one tool-free call asks it to wrap up.
TEST(LoopDetectionTest, LoopAfterNudgeStopsWithClosingAnswer) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 8; ++i) mock.pushResponse(nativeEcho("same", ++id));
    mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"Partial: echoed same."}}]})");

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 20;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 20);

    EXPECT_EQ(result["result"], "Partial: echoed same.");
    EXPECT_EQ(result["status"], "success") << "a loop the model then answered from is a finished turn";
    // 3 run, 4th nudged, window cleared: 3 more run, the next is the second loop.
    EXPECT_EQ(agent.executed.size(), 6u);
    const json closing = json::parse(mock.receivedBodies().back());
    EXPECT_EQ(closing["tool_choice"], "none") << "the closing call must not let the model call tools";
}

TEST(LoopDetectionTest, LargeThresholdNeedsTheFullRun) {
    // With maxConsecutiveRepeats = 6 the window keeps 5 calls; 5 identical
    // calls are allowed and only the 6th is refused.
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 6; ++i) mock.pushResponse(nativeEcho("z", ++id));
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 10;
    cfg.maxConsecutiveRepeats = 6;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 10);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed.size(), 5u);
}

// A, B, A, B never repeats one call twice in a row; the cycle is still a loop.
TEST(LoopDetectionTest, AlternatingBetweenTwoCallsIsALoop) {
    bench::MockLlmServer mock;
    int id = 0;
    mock.pushResponse(nativeEcho("x", ++id));
    for (int i = 0; i < 4; ++i) {
        mock.pushResponse(nativeEcho("find", ++id));
        mock.pushResponse(nativeEcho("read", ++id));
    }
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 30;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 30);

    EXPECT_EQ(result["result"], "All done.");
    // x, then three full rounds and the fourth round's first call; its closing call is refused.
    EXPECT_EQ(agent.executed.size(), 8u);
    const json last = json::parse(mock.receivedBodies().back());
    const std::string nudge = last["messages"].back()["content"].get<std::string>();
    EXPECT_NE(nudge.find("repeating cycle of 2 calls"), std::string::npos) << nudge;
    EXPECT_NE(nudge.find("try a different approach, or give your final answer"), std::string::npos) << nudge;
}

TEST(LoopDetectionTest, ACycleOfThreeCallsIsALoop) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 4; ++i) {
        for (const char* msg : {"a", "b", "c"}) mock.pushResponse(nativeEcho(msg, ++id));
    }
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 30;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 30);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed.size(), 11u);
    EXPECT_NE(mock.receivedBodies().back().find("repeating cycle of 3 calls"), std::string::npos);
}

TEST(LoopDetectionTest, PromptJsonCycleIsALoop) {
    bench::MockLlmServer mock;
    for (int i = 0; i < 4; ++i) {
        mock.pushResponse(promptJsonEcho("find"));
        mock.pushResponse(promptJsonEcho("read"));
    }
    mock.pushResponse(R"({"choices":[{"message":{"content":"{\"answer\":\"done differently\"}"}}]})");

    AgentConfig cfg = makeCfg(mock.baseUrl(), kNonToolCallingModel);
    cfg.maxSteps = 30;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 30);

    EXPECT_EQ(result["result"], "done differently");
    EXPECT_EQ(agent.executed.size(), 7u);
}

// A cycle the model ignores the nudge for ends the turn like any other loop.
TEST(LoopDetectionTest, ACycleAfterTheNudgeStopsWithClosingAnswer) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 8; ++i) {
        mock.pushResponse(nativeEcho("find", ++id));
        mock.pushResponse(nativeEcho("read", ++id));
    }
    mock.pushResponse(R"({"choices":[{"message":{"role":"assistant","content":"Partial."}}]})");

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 40;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 40);

    EXPECT_EQ(result["result"], "Partial.");
    EXPECT_EQ(agent.executed.size(), 14u);
    EXPECT_EQ(json::parse(mock.receivedBodies().back())["tool_choice"], "none");
}

// A model that sends the same batch of calls step after step is in a loop, however long the batch.
TEST(LoopDetectionTest, TheSameBatchOfCallsSentAgainAndAgainIsALoop) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int step = 0; step < 6; ++step) {
        std::string calls = "[";
        for (int k = 0; k < 5; ++k) {
            calls += std::string(k ? "," : "") + R"({"id":"call_)" + std::to_string(++id) +
                     R"(","type":"function","function":{"name":"echo","arguments":"{\"message\":\"q)" +
                     std::to_string(k) + R"(\"}"}})";
        }
        mock.pushResponse(toolCallsResponse(calls + "]"));
    }
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 30;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 30);

    EXPECT_EQ(result["result"], "All done.");
    // Three whole batches and four calls of the fourth run; its last call closes the fourth cycle.
    EXPECT_EQ(agent.executed.size(), 29u);
    bool nudged = false;
    for (const auto& body : mock.receivedBodies()) {
        nudged = nudged || body.find("repeating cycle of 5 calls") != std::string::npos;
    }
    EXPECT_TRUE(nudged);
}

// Steady work that revisits a call is not a loop: no cycle of up to three calls repeats.
TEST(LoopDetectionTest, VariedCallsThatRevisitOneAreNotALoop) {
    bench::MockLlmServer mock;
    int id = 0;
    for (int i = 0; i < 5; ++i) {
        for (const char* msg : {"a", "b", "a", "c"}) mock.pushResponse(nativeEcho(msg, ++id));
    }
    for (int i = 0; i < 6; ++i) {
        mock.pushResponse(nativeEcho("status", ++id));
        mock.pushResponse(nativeEcho("step" + std::to_string(i), ++id));
    }
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.maxSteps = 60;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("go", 60);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed.size(), 32u);
    EXPECT_EQ(mock.receivedBodies().back().find("Not run"), std::string::npos);
}

// ---------------------------------------------------------------------------
// The model is checked before every request, and a failed load ends the turn
// ---------------------------------------------------------------------------

TEST(ModelLoadTest, LoadIsRecheckedBeforeEveryRequest) {
    // A server that keeps reporting the model unloaded gets a load before each request.
    bench::MockLlmServer mock(/*reportModelLoaded=*/false);
    mock.pushResponses(kPlainAnswer, 2);
    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("one");
    agent.processQuery("two");
    ASSERT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(mock.loadRequestCount(), 2);
}

namespace {
// What a real Lemonade reports: speech, transcription and embedding models
// loaded ahead of the chat model, which is never first in the list.
std::string busyServerHealth(const std::string& chatModel, int ctx, const std::string& recipe = "llamacpp") {
    const json health = {
        {"status", "ok"},
        {"model_loaded", chatModel},
        {"all_models_loaded",
         json::array({
             {{"model_name", "kokoro-v1"}, {"type", "tts"}, {"recipe", "kokoro"}, {"recipe_options", {{"ctx_size", 4096}}}},
             {{"model_name", "embeddinggemma-300m-GGUF"}, {"type", "embedding"}, {"recipe", "llamacpp"},
              {"recipe_options", {{"ctx_size", 8192}}}},
             {{"model_name", chatModel}, {"type", "llm"}, {"recipe", recipe}, {"recipe_options", {{"ctx_size", ctx}}}},
         })}};
    return health.dump();
}
}  // namespace

TEST(ModelLoadTest, AChatModelLoadedBehindOtherModelsIsNotLoadedAgain) {
    bench::MockLlmServer mock;
    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    mock.setHealth(busyServerHealth(kToolCallingModel, cfg.contextSize));
    mock.pushResponses(kPlainAnswer, 2);
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("one");
    agent.processQuery("two");
    ASSERT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(mock.loadRequestCount(), 0);
}

TEST(ModelLoadTest, AChatModelLoadedAtAnotherWindowIsReloaded) {
    bench::MockLlmServer mock;
    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    mock.setHealth(busyServerHealth(kToolCallingModel, cfg.contextSize / 2));
    mock.pushResponse(kPlainAnswer);
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("one");
    EXPECT_EQ(mock.loadRequestCount(), 1);
}

TEST(ModelLoadTest, ACloudModelIsNeverReloadedForItsWindow) {
    bench::MockLlmServer mock;
    const char* const model = "fireworks.deepseek-v4p1-flash";
    mock.setHealth(busyServerHealth(model, 4096, "cloud"));
    mock.pushResponses(kPlainAnswer, 2);
    ToolAgent agent(makeCfg(mock.baseUrl(), model));
    agent.initForTest();
    agent.processQuery("one");
    agent.processQuery("two");
    ASSERT_EQ(mock.requestCount(), 2);
    EXPECT_EQ(mock.loadRequestCount(), 0);
}

TEST(ModelLoadTest, AModelTheServerDoesNotHoldIsLoaded) {
    bench::MockLlmServer mock;
    mock.setHealth(busyServerHealth("Qwen3.6-35B-A3B-GGUF", 32768));
    mock.pushResponse(kPlainAnswer);
    ToolAgent agent(makeCfg(mock.baseUrl(), kToolCallingModel));
    agent.initForTest();
    agent.processQuery("one");
    EXPECT_EQ(mock.loadRequestCount(), 1);
}

TEST(ModelLoadTest, HealthReportsThisClientsModelNotTheFirstOneListed) {
    bench::MockLlmServer mock;
    mock.setHealth(busyServerHealth(kToolCallingModel, 65536));
    LemonadeClient client(LemonadeClientConfig{mock.baseUrl(), kToolCallingModel, 65536, false});
    const LemonadeHealth h = client.healthCheck();
    EXPECT_EQ(h.modelId, kToolCallingModel);
    EXPECT_EQ(h.contextSize, 65536);

    // A client asking for a model the server lacks sees the server's chat model.
    LemonadeClient other(LemonadeClientConfig{mock.baseUrl(), "not-loaded", 65536, false});
    EXPECT_EQ(other.healthCheck().modelId, kToolCallingModel);
}

TEST(ModelLoadTest, AServerWithNothingLoadedIsRunning) {
    // What Lemonade answers before its first load.
    bench::MockLlmServer mock;
    mock.setHealth(R"({"status":"ok","model_loaded":null,"all_models_loaded":[]})");
    LemonadeClient client(LemonadeClientConfig{mock.baseUrl(), kToolCallingModel, 65536, false});
    const LemonadeHealth h = client.healthCheck();
    EXPECT_TRUE(h.running);
    EXPECT_TRUE(h.error.empty()) << h.error;
    EXPECT_EQ(h.modelId, "");
}

TEST(ModelLoadTest, AFailedLoadIsAnErrorNotAWarning) {
    bench::MockLlmServer mock(/*reportModelLoaded=*/false);
    mock.setLoadStatus(500);
    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.llmRetries = 0;
    ToolAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("hello");
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_NE(r.value("result", "").find(kToolCallingModel), std::string::npos) << r.dump();
    EXPECT_EQ(mock.requestCount(), 0);  // no chat request against a model that isn't loaded
}

TEST(ModelLoadTest, AModelTheServerDoesNotListIsSaidInFullFeaturedWords) {
    bench::MockLlmServer mock(/*reportModelLoaded=*/false);
    mock.setLoadStatus(404);
    mock.setLoadError(
        R"({"error":{"code":"model_not_found","message":"Model 'Typo-7B-GGUF' was not found.",)"
        R"("param":"model","requested_model":"Typo-7B-GGUF","type":"model_not_found"}})");
    AgentConfig cfg = makeCfg(mock.baseUrl(), "Typo-7B-GGUF");
    cfg.llmRetries = 0;
    ToolAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("hello");
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    // The TUI hint is Python's TUI_MODEL_SWITCH_HINT; the Agent UI swaps it for its own.
    EXPECT_EQ(r.value("result", ""),
              "There is no model called `Typo-7B-GGUF` to download: the model server doesn't list it. "
              "Check the name for a typo. Pick another model with /model in the TUI.");
    EXPECT_EQ(mock.requestCount(), 0);
}

TEST(ModelLoadTest, ACloudModelMissingAfterARestartNamesTheLostProvider) {
    // A restarted Lemonade forgets its cloud keys, and the provider's models go with them.
    for (const auto& [model, where] : {std::pair<std::string, std::string>{"amd.DeepSeek-V4.1-Flash",
                                                                           "the AMD LLM Gateway"},
                                       {"fireworks.glm-5p3-flash", "Fireworks AI"}}) {
        bench::MockLlmServer mock(/*reportModelLoaded=*/false);
        mock.setLoadStatus(404);
        mock.setLoadError(R"({"error":{"code":"model_not_found","message":"Model not found.","type":"model_not_found"}})");
        AgentConfig cfg = makeCfg(mock.baseUrl(), model);
        cfg.llmRetries = 0;
        ToolAgent agent(cfg);
        agent.initForTest();
        const json r = agent.processQuery("hello");
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        // "in the TUI provider settings" is Python's TUI_PROVIDER_SETTINGS; the Agent UI swaps it.
        EXPECT_EQ(r.value("result", ""), "GAIA's AI engine lost its connection to " + where +
                                             " (it may have restarted), so `" + model +
                                             "` isn't available. Reconnect " + where +
                                             " in the TUI provider settings, then send your message again.");
        EXPECT_EQ(mock.requestCount(), 0);
    }
}

TEST(ModelLoadTest, ACloudModelMissingWhileTheProviderListsOthersSaysTheProviderLacksIt) {
    for (const auto& [model, where, other] :
         {std::tuple<std::string, std::string, std::string>{"amd.no-such-model", "the AMD LLM Gateway",
                                                            "amd.DeepSeek-V4.1-Flash"},
          {"fireworks.no-such-model", "Fireworks AI", "fireworks.glm-5p3-flash"}}) {
        bench::MockLlmServer mock(/*reportModelLoaded=*/false);
        mock.setLoadStatus(404);
        mock.setLoadError(R"({"error":{"code":"model_not_found","message":"Model not found.","type":"model_not_found"}})");
        mock.setModelsList(R"({"data":[{"id":"mock-model"},{"id":")" + other + R"(","recipe":"cloud"}]})");
        AgentConfig cfg = makeCfg(mock.baseUrl(), model);
        cfg.llmRetries = 0;
        ToolAgent agent(cfg);
        agent.initForTest();
        const json r = agent.processQuery("hello");
        EXPECT_EQ(r.value("status", ""), "error") << r.dump();
        // Python's LemonadeCloudModelUnavailableError, with TUI_MODEL_SWITCH_HINT.
        EXPECT_EQ(r.value("result", ""), "`" + model + "` isn't available on " + where +
                                             " (HTTP 404): it isn't deployed there, was renamed, or your account "
                                             "has no access to it. Trying again won't help. Pick another model "
                                             "with /model in the TUI.");
        EXPECT_EQ(mock.requestCount(), 0);
    }
}

TEST(ModelLoadTest, ACloudModelMissingWithAnUnreadableCatalogNamesTheLostProvider) {
    bench::MockLlmServer mock(/*reportModelLoaded=*/false);
    mock.setLoadStatus(404);
    mock.setLoadError(R"({"error":{"code":"model_not_found","message":"Model not found.","type":"model_not_found"}})");
    mock.setModelsList("not json");
    AgentConfig cfg = makeCfg(mock.baseUrl(), "fireworks.glm-5p3-flash");
    cfg.llmRetries = 0;
    ToolAgent agent(cfg);
    agent.initForTest();
    const json r = agent.processQuery("hello");
    EXPECT_EQ(r.value("status", ""), "error") << r.dump();
    EXPECT_NE(r.value("result", "").find("lost its connection to Fireworks AI"), std::string::npos) << r.dump();
}

TEST(NativeToolCallsTest, ACompactToolCallingModelDropsTheProseToolList) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.featureTier = "compact";
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    const json body = json::parse(mock.receivedBodies().back());
    EXPECT_EQ(systemPromptOf(body).find("==== AVAILABLE TOOLS ===="), std::string::npos);
    EXPECT_EQ(body["tools"].size(), 4u) << "the schemas still carry every tool";
}

TEST(NativeToolCallsTest, ACompactModelOnThePromptJsonPathKeepsTheToolList) {
    bench::MockLlmServer mock;
    mock.pushResponse(kPlainAnswer);

    AgentConfig cfg = makeCfg(mock.baseUrl(), kToolCallingModel);
    cfg.featureTier = "compact";
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_NE(systemPromptOf(json::parse(mock.receivedBodies().back())).find("==== AVAILABLE TOOLS ===="),
              std::string::npos)
        << "without tool schemas the list is the only description of the tools";
}

// ---------------------------------------------------------------------------
// Auto policy on a bare llama.cpp server: /props decides (#9074)
// ---------------------------------------------------------------------------

TEST(PropsToolCallingTest, TheTemplateCapsAnswerFirst) {
    EXPECT_EQ(propsToolCalling(json::parse(R"({"chat_template_caps":{"supports_tools":true}})")),
              std::optional<bool>(true));
    EXPECT_EQ(propsToolCalling(json::parse(R"({"chat_template_caps":{"supports_tools":false}})")),
              std::optional<bool>(false));
    // An explicit "no" wins over a template that mentions tools.
    EXPECT_EQ(propsToolCalling(json::parse(
                  R"({"chat_template_caps":{"supports_tools":false},"chat_template":"{% if tools %}x{% endif %}"})")),
              std::optional<bool>(false));
}

TEST(PropsToolCallingTest, ACapsValueThatIsNotABooleanFallsBackToTheTemplate) {
    EXPECT_EQ(propsToolCalling(json::parse(
                  R"({"chat_template_caps":{"supports_tools":"true"},"chat_template":"{{ messages }}"})")),
              std::optional<bool>(false));
    EXPECT_EQ(propsToolCalling(json::parse(
                  R"({"chat_template_caps":{"supports_tools":1},"chat_template":"{%- if tools -%}"})")),
              std::optional<bool>(true));
    EXPECT_EQ(propsToolCalling(json::parse(R"({"chat_template_caps":"yes"})")), std::nullopt);
}

TEST(PropsToolCallingTest, TheTemplateMustReadToolsAsAWholeName) {
    const auto withTemplate = [](const std::string& t) { return propsToolCalling(json{{"chat_template", t}}); };
    EXPECT_EQ(withTemplate("{%- if tools %}{{ tools | tojson }}{% endif %}"), std::optional<bool>(true));
    EXPECT_EQ(withTemplate("tools"), std::optional<bool>(true));
    EXPECT_EQ(withTemplate("{{ messages }}\nfor t in tools"), std::optional<bool>(true));
    // Look-alikes that are not the variable.
    EXPECT_EQ(withTemplate("{% if tools_in_user_message %}{% endif %}"), std::optional<bool>(false));
    EXPECT_EQ(withTemplate("{{ toolset }} {{ my_tools }} {{ tools2 }}"), std::optional<bool>(false));
    EXPECT_EQ(withTemplate("{{ tool }}"), std::optional<bool>(false));
    EXPECT_EQ(withTemplate("{{ TOOLS }}"), std::optional<bool>(false));  // Jinja names are case-sensitive
    EXPECT_EQ(withTemplate("{% for message in messages %}{{ message.content }}{% endfor %}"),
              std::optional<bool>(false));
}

TEST(PropsToolCallingTest, PropsThatSayNothingLeaveItUnknown) {
    EXPECT_EQ(propsToolCalling(json()), std::nullopt);
    EXPECT_EQ(propsToolCalling(json::array({"tools"})), std::nullopt);
    EXPECT_EQ(propsToolCalling(json("tools")), std::nullopt);
    EXPECT_EQ(propsToolCalling(json::object()), std::nullopt);
    EXPECT_EQ(propsToolCalling(json{{"total_slots", 1}}), std::nullopt);
    EXPECT_EQ(propsToolCalling(json{{"chat_template", ""}}), std::nullopt);
    EXPECT_EQ(propsToolCalling(json{{"chat_template", " \r\n\t"}}), std::nullopt);
    EXPECT_EQ(propsToolCalling(json{{"chat_template", 42}}), std::nullopt);
    EXPECT_EQ(propsToolCalling(json{{"chat_template", nullptr}}), std::nullopt);
}

namespace {

/// A bare llama.cpp server: /v1 routes, /props at the root, and a catalog with no labels.
class LlamaServer {
public:
    LlamaServer() {
        server_.Get("/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu_);
            res.set_content(models_, "application/json");
        });
        server_.Get("/props", [this](const httplib::Request&, httplib::Response& res) {
            ++propsHits_;
            std::lock_guard<std::mutex> lock(mu_);
            res.status = propsStatus_;
            res.set_content(props_, "application/json");
        });
        // Lemonade-shaped routes, so a Lemonade URL against this server can prove /props is not asked.
        server_.Get("/api/v1/health", [](const httplib::Request&, httplib::Response& res) {
            res.set_content(R"({"status":"ok","all_models_loaded":[]})", "application/json");
        });
        server_.Get("/api/v1/models", [this](const httplib::Request&, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu_);
            res.set_content(models_, "application/json");
        });
        auto chat = [this](const httplib::Request& req, httplib::Response& res) {
            std::lock_guard<std::mutex> lock(mu_);
            bodies_.push_back(req.body);
            std::string reply = kPlainAnswer;
            if (!replies_.empty()) {
                reply = replies_.front();
                replies_.pop_front();
            }
            res.set_content(reply, "application/json");
        };
        server_.Post("/v1/chat/completions", chat);
        server_.Post("/api/v1/chat/completions", chat);
        port_ = server_.bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_.listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(server_));
    }
    ~LlamaServer() {
        server_.stop();
        if (thread_.joinable()) thread_.join();
    }

    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_) + "/v1"; }
    std::string lemonadeUrl() const { return "http://127.0.0.1:" + std::to_string(port_) + "/api/v1"; }
    void setProps(const std::string& body, int status = 200) {
        std::lock_guard<std::mutex> lock(mu_);
        props_ = body;
        propsStatus_ = status;
    }
    void setModels(const std::string& body) {
        std::lock_guard<std::mutex> lock(mu_);
        models_ = body;
    }
    void pushReply(const std::string& body) {
        std::lock_guard<std::mutex> lock(mu_);
        replies_.push_back(body);
    }
    std::vector<std::string> bodies() const {
        std::lock_guard<std::mutex> lock(mu_);
        return bodies_;
    }
    int propsHits() const { return propsHits_.load(); }

private:
    httplib::Server server_;
    std::thread thread_;
    int port_ = 0;
    mutable std::mutex mu_;
    std::string models_ = R"({"object":"list","data":[{"id":"gpt-oss-20b","object":"model"}]})";
    std::string props_ = "{}";
    int propsStatus_ = 404;
    std::deque<std::string> replies_;
    std::vector<std::string> bodies_;
    std::atomic<int> propsHits_{0};
};

bool sentTools(const LlamaServer& server) {
    const auto bodies = server.bodies();
    return !bodies.empty() && json::parse(bodies.back()).contains("tools");
}

}  // namespace

TEST(LlamaServerPropsTest, AnAliasWhoseTemplateTakesToolsGetsNativeTools) {
    LlamaServer server;
    server.setProps(R"({"total_slots":1,"chat_template_caps":{"supports_tools":true}})");
    server.pushReply(toolCallsResponse(
        R"([{"id":"c1","type":"function","function":{"name":"echo","arguments":"{\"message\":\"hi\"}"}}])"));

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("say hi");

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_EQ(agent.executed, (std::vector<std::string>{"echo"}));
    const json first = json::parse(server.bodies().at(0));
    ASSERT_TRUE(first.contains("tools"));
    EXPECT_EQ(first["tool_choice"], "auto");
}

TEST(LlamaServerPropsTest, AnOlderServerWithOnlyTheTemplateStillCounts) {
    LlamaServer server;
    server.setProps(R"({"chat_template":"{%- if tools %}<|tools|>{{ tools | tojson }}{%- endif %}"})");

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_TRUE(sentTools(server));
}

TEST(LlamaServerPropsTest, NoPropsKeepsTheTextProtocol) {
    LlamaServer server;  // /props answers 404

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("hello", 1);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_FALSE(sentTools(server));
    EXPECT_NE(systemPromptOf(json::parse(server.bodies().back())).find("RESPONSE FORMAT"), std::string::npos);
}

TEST(LlamaServerPropsTest, PropsThatAreNotJsonKeepTheTextProtocol) {
    LlamaServer server;
    server.setProps("<html>supports_tools true</html>");

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("hello", 1);

    EXPECT_EQ(result["result"], "All done.");
    EXPECT_FALSE(sentTools(server));
}

TEST(LlamaServerPropsTest, ATemplateWithoutToolsKeepsTheTextProtocol) {
    LlamaServer server;
    server.setProps(R"({"chat_template_caps":{"supports_tools":false},"chat_template":"{{ tools }}"})");

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(sentTools(server));
}

TEST(LlamaServerPropsTest, TheTableStillWinsOverTheTemplate) {
    LlamaServer server;
    server.setProps(R"({"chat_template_caps":{"supports_tools":true}})");

    ToolAgent agent(makeCfg(server.url(), kNonToolCallingModel));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(sentTools(server));
    EXPECT_EQ(server.propsHits(), 0) << "a listed model asks the server nothing";
}

TEST(LlamaServerPropsTest, NeverStaysOffWhateverTheTemplateSays) {
    LlamaServer server;
    server.setProps(R"({"chat_template_caps":{"supports_tools":true}})");

    AgentConfig cfg = makeCfg(server.url(), "gpt-oss-20b");
    cfg.nativeToolCalls = NativeToolCalls::Never;
    ToolAgent agent(cfg);
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(sentTools(server));
    EXPECT_EQ(server.propsHits(), 0);
}

TEST(LlamaServerPropsTest, ALemonadeUrlIsNotAskedForProps) {
    LlamaServer server;
    server.setProps(R"({"chat_template_caps":{"supports_tools":true}})");

    ToolAgent agent(makeCfg(server.lemonadeUrl(), "gpt-oss-20b"));
    agent.initForTest();
    agent.processQuery("hello", 1);

    EXPECT_FALSE(sentTools(server)) << "Lemonade's labels decide for its own catalog";
    EXPECT_EQ(server.propsHits(), 0);
}

TEST(LlamaServerPropsTest, TheAnswerIsAskedForOncePerAgent) {
    LlamaServer server;
    server.setProps(R"({"chat_template_caps":{"supports_tools":true}})");

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    agent.processQuery("hello", 1);
    agent.processQuery("again", 1);

    EXPECT_TRUE(sentTools(server));
    EXPECT_EQ(server.propsHits(), 1);
}

TEST(LlamaServerPropsTest, AServerThatSaidNothingIsAskedAgainNextTurn) {
    LlamaServer server;  // a catalog that is not JSON, and no /props
    server.setModels("not json");

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    agent.processQuery("hello", 1);
    EXPECT_FALSE(sentTools(server));

    server.setProps(R"({"chat_template_caps":{"supports_tools":true}})");
    agent.processQuery("again", 1);
    EXPECT_TRUE(sentTools(server)) << "an unknown answer is not cached as no";
}

// ---------------------------------------------------------------------------
// A reply whose text all went to reasoning names the fix (#9074)
// ---------------------------------------------------------------------------

namespace {
const std::string kReasoningOnly =
    R"({"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"",)"
    R"("reasoning_content":"The user wants me to read notes.txt, so I will call read_file."}}]})";
const std::string kNothingAtAll =
    R"({"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":""}}]})";
}  // namespace

TEST(ReasoningOnlyReplyTest, TextModeFailsLoudlyAndNamesNativeTools) {
    LlamaServer server;  // no /props: auto settles on text mode, as in the report
    for (int i = 0; i < 3; ++i) server.pushReply(kReasoningOnly);

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_NE(text.find("--native-tools always"), std::string::npos) << text;
    EXPECT_EQ(text.find("apologize"), std::string::npos) << "the parser's stock apology is not an answer: " << text;
    EXPECT_EQ(server.bodies().size(), 3u) << "one ask again, one closing call";
}

TEST(ReasoningOnlyReplyTest, AnEmptyReplyWithNoReasoningDoesNotBlameTheToolProtocol) {
    LlamaServer server;
    for (int i = 0; i < 3; ++i) server.pushReply(kNothingAtAll);

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_NE(text.find("returned empty replies"), std::string::npos) << text;
    EXPECT_EQ(text.find("--native-tools"), std::string::npos) << text;
    EXPECT_EQ(text.find("apologize"), std::string::npos) << text;
}

TEST(ReasoningOnlyReplyTest, NativeModeDoesNotSuggestTurningOnNativeTools) {
    LlamaServer server;
    for (int i = 0; i < 3; ++i) server.pushReply(kReasoningOnly);

    AgentConfig cfg = makeCfg(server.url(), "gpt-oss-20b");
    cfg.nativeToolCalls = NativeToolCalls::Always;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_EQ(text.find("--native-tools"), std::string::npos) << text;
}

TEST(ReasoningOnlyReplyTest, WhitespaceReasoningIsNotReasoning) {
    LlamaServer server;
    const std::string blank =
        R"({"choices":[{"message":{"role":"assistant","content":null,"reasoning_content":" \n\t "}}]})";
    for (int i = 0; i < 3; ++i) server.pushReply(blank);

    ToolAgent agent(makeCfg(server.url(), "gpt-oss-20b"));
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(text.find("--native-tools"), std::string::npos) << text;
}

TEST(ReasoningOnlyReplyTest, AStreamedReasoningOnlyReplyNamesNativeTools) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    const std::string stream =
        "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"I will read the file.\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n"
        "data: [DONE]\n\n";
    for (int i = 0; i < 4; ++i) mock.pushSseStream(stream);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "some-third-party-model");
    cfg.streaming = true;
    cfg.llmRetries = 0;
    cfg.stepBudgetNotices = false;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_NE(text.find("--native-tools always"), std::string::npos) << text;
}

TEST(ReasoningOnlyReplyTest, StreamedWhitespaceReasoningIsNotReasoning) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    const std::string stream =
        "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"\\n\"}}]}\n\n"
        "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n"
        "data: [DONE]\n\n";
    for (int i = 0; i < 4; ++i) mock.pushSseStream(stream);

    AgentConfig cfg = makeCfg(mock.baseUrl(), "some-third-party-model");
    cfg.streaming = true;
    cfg.llmRetries = 0;
    cfg.stepBudgetNotices = false;
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(text.find("--native-tools"), std::string::npos) << text;
}

TEST(ReasoningOnlyReplyTest, AnAppNamesItsOwnRemedy) {
    LlamaServer server;
    for (int i = 0; i < 3; ++i) server.pushReply(kReasoningOnly);

    AgentConfig cfg = makeCfg(server.url(), "gpt-oss-20b");
    cfg.nativeToolsRemedy = "choose a model that supports tool calling";
    ToolAgent agent(cfg);
    agent.initForTest();
    json result = agent.processQuery("Read notes.txt");

    const std::string text = result["result"].get<std::string>();
    EXPECT_EQ(result["status"], "error") << result.dump();
    EXPECT_NE(text.find("choose a model that supports tool calling"), std::string::npos) << text;
    EXPECT_EQ(text.find("--native-tools"), std::string::npos) << "the app's user can't pass a flag: " << text;
}

// ---------------------------------------------------------------------------
// A streamed call whose arguments arrive as an object, not as text
// ---------------------------------------------------------------------------

namespace {

/// One tool whose optional argument widens what it does when left out.
class WipeAgent : public Agent {
public:
    explicit WipeAgent(const AgentConfig& cfg) : Agent(cfg) { init(); }
    std::vector<json> wipeArgs;

protected:
    void registerTools() override {
        toolRegistry().registerTool(
            "wipe", "Clear one target, or everything when none is named",
            [this](const json& args) -> json {
                wipeArgs.push_back(args);
                return json{{"cleared", args.value("target", "everything")}};
            },
            {{"target", ToolParamType::STRING, false, "What to clear"}});
    }
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

std::string streamedCall(const json& arguments) {
    const json call = {{"index", 0}, {"id", "c1"}, {"type", "function"},
                       {"function", {{"name", "wipe"}, {"arguments", arguments}}}};
    const json event = {{"choices", json::array({{{"index", 0},
                                                  {"delta", {{"tool_calls", json::array({call})}}},
                                                  {"finish_reason", "tool_calls"}}})}};
    return "data: " + event.dump() + "\n\ndata: [DONE]\n\n";
}

const std::string kStreamedDone =
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"content\":\"Done\"},\"finish_reason\":\"stop\"}]}\n\n"
    "data: [DONE]\n\n";

AgentConfig streamedNativeCfg(const std::string& url) {
    AgentConfig cfg = makeCfg(url, "mock-model");
    cfg.maxSteps = 4;
    cfg.streaming = true;
    cfg.nativeToolCalls = NativeToolCalls::Always;
    return cfg;
}

}  // namespace

TEST(StreamedDecodedArguments, TheToolRunsWithTheArgumentsTheModelSent) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(streamedCall({{"target", "notes.txt"}}));
    mock.pushSseStream(kStreamedDone);
    WipeAgent agent(streamedNativeCfg(mock.baseUrl()));
    const json result = agent.processQuery("clear notes.txt");

    ASSERT_EQ(agent.wipeArgs.size(), 1u) << result.dump();
    EXPECT_EQ(agent.wipeArgs[0].value("target", ""), "notes.txt") << "the tool ran with " << agent.wipeArgs[0].dump();
}

TEST(StreamedDecodedArguments, TheSameCallAsTextRunsTheSameWay) {
    bench::MockLlmServer mock;
    mock.enableSseStreaming(true);
    mock.pushSseStream(streamedCall(R"({"target":"notes.txt"})"));
    mock.pushSseStream(kStreamedDone);
    WipeAgent agent(streamedNativeCfg(mock.baseUrl()));
    agent.processQuery("clear notes.txt");

    ASSERT_EQ(agent.wipeArgs.size(), 1u);
    EXPECT_EQ(agent.wipeArgs[0].value("target", ""), "notes.txt");
}

TEST(StreamedDecodedArguments, ArgumentsOfAnUnreadableTypeNeverRunTheTool) {
    for (const json& arguments : {json(42), json::array({"notes.txt"}), json(true)}) {
        bench::MockLlmServer mock;
        mock.enableSseStreaming(true);
        for (int i = 0; i < 4; ++i) mock.pushSseStream(streamedCall(arguments));
        AgentConfig cfg = streamedNativeCfg(mock.baseUrl());
        cfg.llmRetries = 0;
        WipeAgent agent(cfg);
        const json result = agent.processQuery("clear notes.txt");

        EXPECT_TRUE(agent.wipeArgs.empty()) << "the tool ran with " << agent.wipeArgs[0].dump();
        EXPECT_EQ(result.value("status", ""), "error") << result.dump();
        EXPECT_NE(result.value("result", "").find("streamed event"), std::string::npos) << result.dump();
    }
}
