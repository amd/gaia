// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What a custom agent built directly on gaia::Agent gets: a provider at
// construction, a failure that names who serves the model, a validated model
// switch, a conversation saved turn by turn, a cancel with its own last word,
// a tool that asks the user, and a tool allow-list.

#include <gtest/gtest.h>

#include <gaia/agent.h>
#include <gaia/hosted_models.h>
#include <gaia/session.h>

#include <cstdlib>
#include <filesystem>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

void setEnv(const char* name, const char* value) {
#ifdef _WIN32
    _putenv_s(name, value ? value : "");
#else
    if (value) setenv(name, value, 1);
    else unsetenv(name);
#endif
}

class PlainAgent : public Agent {
public:
    explicit PlainAgent(const AgentConfig& config) : Agent(config) { init(); }
    ToolRegistry& tools() { return toolRegistry(); }

protected:
    void registerTools() override {
        toolRegistry().registerTool("echo", "Echo back the message",
                                    [](const json& args) -> json { return json{{"echoed", args.value("message", "")}}; });
        toolRegistry().registerTool("add", "Add two numbers", [](const json&) -> json { return json{{"sum", 3}}; });
    }
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

AgentConfig cfgFor(const bench::MockLlmServer& mock) {
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "mock-model";
    cfg.maxSteps = 5;
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    return cfg;
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string toolCall(const std::string& tool, const json& args) {
    const json envelope = {{"thought", "t"}, {"goal", "g"}, {"tool", tool}, {"tool_args", args}};
    return answer(envelope.dump());
}

const char* kCatalog = R"({"data":[
    {"id":"mock-model","downloaded":true,"labels":["chat"]},
    {"id":"other-model","downloaded":true,"labels":["chat"]},
    {"id":"finetune","downloaded":true,"labels":["chat"]},
    {"id":"not-here","downloaded":false,"labels":["chat"]},
    {"id":"embedder","downloaded":true,"labels":["embeddings"]}
]})";

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& name) : path(fs::temp_directory_path() / testsupport::perProcess(name)) {
        fs::remove_all(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

}  // namespace

// ---- provider ----

TEST(AgentProvider, AHostedProviderIsAppliedWhenTheAgentIsBuilt) {
    setEnv("FIREWORKS_API_KEY", "fw_test");
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.provider = "fireworks";
    cfg.modelId = "accounts/fireworks/models/glm-4p6";
    PlainAgent agent(cfg);
    setEnv("FIREWORKS_API_KEY", nullptr);

    const AgentConfig applied = agent.config();
    EXPECT_EQ(applied.baseUrl, kFireworksBaseUrl);
    EXPECT_EQ(applied.contextSize, kHostedContextSize);
    EXPECT_EQ(applied.apiKey, "fw_test");
    EXPECT_EQ(agent.modelServiceLabel(), "Fireworks AI");
}

TEST(AgentProvider, AnUnusableProviderStopsConstruction) {
    setEnv("FIREWORKS_API_KEY", nullptr);
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.provider = "fireworks";
    cfg.modelId = "accounts/fireworks/models/glm-4p6";
    EXPECT_THROW(PlainAgent agent(cfg), HostedProviderError);
}

// ---- failure label ----

TEST(AgentFailureLabel, AFailedModelCallNamesTheServer) {
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":"boom"})", 500);
    PlainAgent agent(cfgFor(mock));

    const json r = agent.processQuery("go");

    const std::string text = r["result"].get<std::string>();
    const std::string expected =
        "Unable to complete task due to LLM error: The model server at 127.0.0.1:" + std::to_string(mock.port()) + ": ";
    EXPECT_EQ(text.rfind(expected, 0), 0u) << text;
}

TEST(AgentFailureLabel, ASubclassCanLeaveTheMessageUnlabelled) {
    class Quiet : public PlainAgent {
    public:
        using PlainAgent::PlainAgent;
        std::string modelServiceLabel() const override { return ""; }
    };
    bench::MockLlmServer mock;
    mock.pushResponse(R"({"error":"boom"})", 500);
    Quiet agent(cfgFor(mock));

    const std::string text = agent.processQuery("go")["result"].get<std::string>();

    EXPECT_EQ(text.rfind("Unable to complete task due to LLM error: ", 0), 0u) << text;
    EXPECT_EQ(text.find("The model server at"), std::string::npos) << text;
}

// ---- switchModel ----

TEST(AgentSwitchModel, SwitchesToAListedModelAndKeepsTheConversation) {
    bench::MockLlmServer mock;
    mock.setModelsList(kCatalog);
    mock.pushResponse(answer("Paris."));
    mock.pushResponse(answer("About 2.1 million."));
    PlainAgent agent(cfgFor(mock));
    agent.processQuery("Capital of France?");

    EXPECT_EQ(agent.switchModel("other-model"), "other-model");
    agent.processQuery("Its population?");

    EXPECT_EQ(agent.config().modelId, "other-model");
    const json second = json::parse(mock.receivedBodies().back());
    EXPECT_EQ(second.value("model", ""), "other-model");
    EXPECT_NE(second.dump().find("Capital of France?"), std::string::npos);
}

TEST(AgentSwitchModel, UsesTheServersSpellingOfAUserModel) {
    bench::MockLlmServer mock;
    mock.setModelsList(kCatalog);
    PlainAgent agent(cfgFor(mock));
    EXPECT_EQ(agent.switchModel("user.finetune"), "finetune");
}

TEST(AgentSwitchModel, AnUnlistedOrUndownloadedModelIsRefusedAndNothingMoves) {
    bench::MockLlmServer mock;
    mock.setModelsList(kCatalog);
    PlainAgent agent(cfgFor(mock));

    for (const char* target : {"nope", "not-here", "embedder", ""}) {
        try {
            agent.switchModel(target);
            FAIL() << "expected a refusal for '" << target << "'";
        } catch (const std::runtime_error& e) {
            if (std::string(target).empty()) continue;
            EXPECT_NE(std::string(e.what()).find("Unknown model"), std::string::npos) << e.what();
            EXPECT_NE(std::string(e.what()).find("other-model"), std::string::npos) << e.what();
        }
        EXPECT_EQ(agent.config().modelId, "mock-model");
    }
}

TEST(AgentSwitchModel, AServerThatCannotListModelsIsNamed) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"nothing":"here"})");
    PlainAgent agent(cfgFor(mock));
    try {
        agent.switchModel("other-model");
        FAIL() << "expected a refusal";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("did not list its models"), std::string::npos) << e.what();
        EXPECT_NE(std::string(e.what()).find(mock.baseUrl()), std::string::npos) << e.what();
    }
    EXPECT_EQ(agent.config().modelId, "mock-model");
}

// ---- session history ----

TEST(AgentSessionHistory, EveryTurnIsSavedAndANewAgentResumesIt) {
    TempDir dir("gaia_agent_session");
    auto store = std::make_shared<SessionStore>(dir.path.string());
    bench::MockLlmServer mock;
    mock.pushResponse(answer("Paris."));
    {
        PlainAgent first(cfgFor(mock));
        first.startSessionHistory(store, "chat-1");
        first.processQuery("Capital of France?");
    }
    ASSERT_TRUE(store->exists("chat-1"));

    mock.pushResponse(answer("About 2.1 million."));
    PlainAgent second(cfgFor(mock));
    second.startSessionHistory(store, "chat-1");
    EXPECT_FALSE(second.history().empty());
    second.processQuery("Its population?");

    const std::string sent = mock.receivedBodies().back();
    EXPECT_NE(sent.find("Capital of France?"), std::string::npos);
    EXPECT_NE(sent.find("Paris."), std::string::npos);
    EXPECT_GE(store->load("chat-1").size(), 4u);
}

TEST(AgentSessionHistory, TwoSessionsStayApart) {
    TempDir dir("gaia_agent_sessions_apart");
    auto store = std::make_shared<SessionStore>(dir.path.string());
    bench::MockLlmServer mock;
    mock.pushResponse(answer("One."));
    PlainAgent a(cfgFor(mock));
    PlainAgent b(cfgFor(mock));
    a.startSessionHistory(store, "chat-a");
    b.startSessionHistory(store, "chat-b");

    a.processQuery("first question");

    EXPECT_TRUE(store->exists("chat-a"));
    EXPECT_FALSE(store->exists("chat-b"));
    EXPECT_TRUE(b.history().empty());
}

TEST(AgentSessionHistory, StoppingKeepsTheConversationButSavesNoMore) {
    TempDir dir("gaia_agent_session_stop");
    auto store = std::make_shared<SessionStore>(dir.path.string());
    bench::MockLlmServer mock;
    mock.pushResponse(answer("One."));
    mock.pushResponse(answer("Two."));
    PlainAgent agent(cfgFor(mock));
    agent.startSessionHistory(store, "chat-1");
    agent.processQuery("first");
    const size_t saved = store->load("chat-1").size();

    agent.stopSessionHistory();
    agent.processQuery("second");

    EXPECT_EQ(store->load("chat-1").size(), saved);
    EXPECT_GT(agent.history().size(), saved);
}

TEST(AgentSessionHistory, ABadSessionIdIsRefusedBeforeAnythingChanges) {
    TempDir dir("gaia_agent_session_bad");
    auto store = std::make_shared<SessionStore>(dir.path.string());
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    EXPECT_THROW(agent.startSessionHistory(store, "../escape"), std::exception);
    EXPECT_THROW(agent.startSessionHistory(nullptr, "chat-1"), std::invalid_argument);
}

TEST(AgentSessionHistory, ACutIsReportedToTheCallback) {
    bench::MockLlmServer mock;
    AgentConfig cfg = cfgFor(mock);
    cfg.maxHistoryMessages = 2;
    PlainAgent agent(cfg);
    int dropped = 0;
    agent.setHistoryCutCallback([&](int turns) { dropped += turns; });
    for (int i = 0; i < 3; ++i) {
        mock.pushResponse(answer("answer " + std::to_string(i)));
        agent.processQuery("question " + std::to_string(i));
    }
    EXPECT_GT(dropped, 0);
}

TEST(AgentHistory, ReadingAndReplacingHistoryFromOtherThreadsIsSafe) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    Message m;
    m.role = MessageRole::USER;
    m.content = "hello";
    std::vector<std::thread> threads;
    for (int t = 0; t < 4; ++t) {
        threads.emplace_back([&] {
            for (int i = 0; i < 200; ++i) {
                agent.setHistory({m, m});
                (void)agent.history();
                agent.clearHistory();
            }
        });
    }
    for (auto& t : threads) t.join();
    EXPECT_LE(agent.history().size(), 2u);
}

// ---- cancel ----

TEST(AgentCancel, ACancelCanCarryTheTurnsLastWord) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCall("stop_here", json::object()));
    mock.pushResponse(answer("never sent"));
    PlainAgent agent(cfgFor(mock));
    agent.tools().registerTool("stop_here", "Stops the turn", [&](const json&) -> json {
        agent.requestCancel("Stopped at your request.");
        return json{{"ok", true}};
    });

    const json r = agent.processQuery("go");

    EXPECT_EQ(r["result"], "Stopped at your request.");
    EXPECT_EQ(mock.requestCount(), 1);
}

TEST(AgentCancel, APlainCancelKeepsItsDefaultAnswerAndTheMessageDoesNotLeakIntoTheNextTurn) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCall("stop_here", json::object()));
    PlainAgent agent(cfgFor(mock));
    bool withMessage = true;
    agent.tools().registerTool("stop_here", "Stops the turn", [&](const json&) -> json {
        if (withMessage) agent.requestCancel("first stop");
        else agent.requestCancel();
        return json{{"ok", true}};
    });
    EXPECT_EQ(agent.processQuery("go")["result"], "first stop");

    withMessage = false;
    mock.pushResponse(toolCall("stop_here", json::object()));
    const std::string second = agent.processQuery("again")["result"].get<std::string>();
    EXPECT_EQ(second.rfind("[Cancelled after", 0), 0u) << second;
}

// ---- asking the user ----

TEST(AgentUserInput, TheModelsQuestionReachesTheCallbackAndTheAnswerComesBack) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    std::string asked;
    std::vector<std::string> offered;
    agent.setUserInputCallback([&](const std::string& q, const std::vector<std::string>& c) {
        asked = q;
        offered = c;
        return std::optional<std::string>("green");
    });

    const json result = agent.tools().executeTool(
        "request_user_input", json{{"message", "Blue or green?"}, {"choices", json::array({"blue", "green"})}});

    EXPECT_EQ(result, json("green"));
    EXPECT_EQ(asked, "Blue or green?");
    EXPECT_EQ(offered, (std::vector<std::string>{"blue", "green"}));
    EXPECT_NE(agent.systemPrompt().find("request_user_input"), std::string::npos);
}

TEST(AgentUserInput, SilenceIsNeverReturnedAsAnAnswer) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.setUserInputCallback(
        [](const std::string&, const std::vector<std::string>&) { return std::optional<std::string>(); });

    const json result = agent.tools().executeTool("request_user_input", json{{"message", "Delete them?"}});

    ASSERT_TRUE(result.is_string());
    EXPECT_EQ(result.get<std::string>().rfind("__NO_RESPONSE__", 0), 0u);
}

TEST(AgentUserInput, AnAgentWithoutACallbackHasNoSuchTool) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    EXPECT_FALSE(agent.tools().hasTool("request_user_input"));
    EXPECT_THROW(agent.setUserInputCallback(nullptr), std::invalid_argument);
}

// ---- tool scope ----

TEST(AgentToolScope, OnlyToolsInScopeRunOrAreOffered) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));

    agent.setToolScope({"echo"});

    EXPECT_TRUE(agent.tools().isEnabled("echo"));
    EXPECT_FALSE(agent.tools().isEnabled("add"));
    EXPECT_EQ(agent.tools().executeTool("add", json::object()).value("status", ""), "error");
    const std::string prompt = agent.systemPrompt();
    EXPECT_NE(prompt.find("echo"), std::string::npos);
    EXPECT_EQ(prompt.find("Add two numbers"), std::string::npos);
}

TEST(AgentToolScope, AnUnknownNameIsRefusedAndNothingIsTurnedOff) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    EXPECT_THROW(agent.setToolScope({"echo", "no_such_tool"}), std::invalid_argument);
    EXPECT_TRUE(agent.tools().isEnabled("add"));
}

// ---- tool docs after an invalid call ----

namespace {

class StrictAgent : public Agent {
public:
    explicit StrictAgent(const AgentConfig& config) : Agent(config) { init(); }

protected:
    void registerTools() override {
        ToolParameter term;
        term.name = "term";
        term.type = ToolParamType::STRING;
        term.required = true;
        term.description = "What to look up.";
        toolRegistry().registerTool("lookup", "Look a term up", [](const json&) -> json { return json{{"ok", true}}; },
                                    {term});
    }
    std::string getSystemPrompt() const override { return "You are a test agent."; }
};

size_t countOf(const std::string& text, const std::string& needle) {
    size_t n = 0;
    for (size_t at = text.find(needle); at != std::string::npos; at = text.find(needle, at + 1)) ++n;
    return n;
}

}  // namespace

TEST(AgentToolDocs, AnInvalidCallGetsTheToolsDocsOncePerTurnWhenAskedFor) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCall("lookup", json::object()));
    mock.pushResponse(toolCall("lookup", json::object()));
    mock.pushResponse(answer("done"));
    AgentConfig cfg = cfgFor(mock);
    cfg.toolDocsOnInvalidCall = true;
    StrictAgent agent(cfg);

    agent.processQuery("look it up");

    const std::string last = mock.receivedBodies().back();
    EXPECT_EQ(countOf(last, "[Tool docs: lookup]"), 1u) << last;
    EXPECT_NE(last.find("term (string, required)"), std::string::npos) << last;
}

TEST(AgentToolDocs, ByDefaultAnInvalidCallGetsOnlyTheError) {
    bench::MockLlmServer mock;
    mock.pushResponse(toolCall("lookup", json::object()));
    mock.pushResponse(answer("done"));
    StrictAgent agent(cfgFor(mock));

    agent.processQuery("look it up");

    const std::string last = mock.receivedBodies().back();
    EXPECT_NE(last.find("Invalid arguments for"), std::string::npos) << last;
    EXPECT_EQ(last.find("[Tool docs:"), std::string::npos) << last;
}
