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

#include <fstream>
#include <filesystem>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include "support/env.h"
#include "support/mock_llm_server.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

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
    testsupport::EnvGuard key("FIREWORKS_API_KEY");
    key.set("fw_test");
    AgentConfig cfg;
    cfg.silentMode = true;
    cfg.provider = "fireworks";
    cfg.modelId = "accounts/fireworks/models/glm-4p6";
    PlainAgent agent(cfg);

    const AgentConfig applied = agent.config();
    EXPECT_EQ(applied.baseUrl, kFireworksBaseUrl);
    EXPECT_EQ(applied.contextSize, kHostedContextSize);
    EXPECT_EQ(applied.apiKey, "fw_test");
    EXPECT_EQ(agent.modelServiceLabel(), "Fireworks AI");
}

TEST(AgentProvider, AnUnusableProviderStopsConstruction) {
    testsupport::EnvGuard key("FIREWORKS_API_KEY");
    key.clear();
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

TEST(AgentProvider, ALocalPinChecksTheCatalogBeforeTheFirstTurn) {
    for (const auto* catalog : {R"({"data":[{"id":"mock-model","labels":["cloud","chat"]}]})",
                                R"({"data":[{"id":"mock-model","cloud_provider":"partner"}]})",
                                R"({"data":[]})"}) {
        bench::MockLlmServer mock;
        mock.setModelsList(catalog);
        auto cfg = cfgFor(mock);
        cfg.provider = "lemonade";
        PlainAgent agent(cfg);
        EXPECT_THROW(agent.processQuery("stay on the selected server"), std::runtime_error);
        EXPECT_TRUE(mock.receivedBodies().empty());
    }
}

TEST(AgentProvider, LocalPinUsesTheServersOwnSpellingForARegisteredModel) {
    for (bool prefix : {false, true}) {
        bench::MockLlmServer mock;
        const std::string listed = prefix ? "user.finetune" : "finetune";
        const json model = {{"id", listed}, {"recipe", "llamacpp"}, {"downloaded", true}};
        mock.setModelsList(json{{"data", json::array({model})}}.dump());
        auto cfg = cfgFor(mock);
        cfg.modelId = prefix ? "finetune" : "user.finetune";
        cfg.provider = "lemonade";
        PlainAgent agent(cfg);
        mock.pushResponse(answer("Local."));
        EXPECT_EQ(agent.processQuery("Where?").at("result"), "Local.");
        ASSERT_FALSE(mock.receivedBodies().empty());
        EXPECT_EQ(json::parse(mock.receivedBodies().back()).at("model"), listed);
    }
}

TEST(AgentResendReasoning, LocalPinsReusePrivateFieldsOnlyForTheSameResolvedModel) {
    for (bool changed : {false, true}) {
        TempDir dir("gaia_alias_replay");
        auto store = std::make_shared<SessionStore>(dir.path.u8string());
        bench::MockLlmServer mock;
        mock.setModelsList(kCatalog);
        auto cfg = cfgFor(mock);
        cfg.provider = "lemonade";
        cfg.modelId = "user.finetune";
        cfg.resendReasoning = cfg.resendReasoningAcrossRequests = true;
        PlainAgent agent(cfg);
        agent.startSessionHistory(store, "chat");
        auto first = json::parse(answer("First."));
        first["choices"][0]["message"]["reasoning_content"] = "private replay field";
        mock.pushResponse(first.dump());
        agent.processQuery("question 1");
        EXPECT_EQ(agent.config().modelId, "finetune");
        if (changed) {
            mock.setModelsList(R"({"data":[{"id":"user.finetune","recipe":"llamacpp","downloaded":true}]})");
        }
        mock.pushResponse(answer("Second."));
        agent.processQuery("question 2");
        const auto sent = mock.receivedBodies();
        ASSERT_GE(sent.size(), 2u);
        EXPECT_EQ(sent.back().find("private replay field") == std::string::npos, changed);
        EXPECT_EQ(agent.config().modelId, changed ? "user.finetune" : "finetune");
        for (const auto& m : agent.history()) EXPECT_FALSE(m.reasoning.has_value());
        for (const auto& m : store->load("chat")) EXPECT_FALSE(m.reasoning.has_value());
    }
}

TEST(AgentProvider, ALocalAliasCannotOverrideAnExactCloudEntry) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"user.mock-model","recipe":"llamacpp"},
                                   {"id":"mock-model","recipe":"cloud"}]})");
    auto cfg = cfgFor(mock);
    cfg.provider = "lemonade";
    PlainAgent agent(cfg);
    EXPECT_THROW(agent.processQuery("stay local"), std::runtime_error);
    EXPECT_TRUE(mock.receivedBodies().empty());
}

TEST(AgentSwitchModel, ACloudLabelAloneCannotSwitchALocalAgent) {
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"mock-model","labels":["chat"],"downloaded":true},
                                   {"id":"remote","labels":["cloud","chat"],"downloaded":false}]})");
    auto cfg = cfgFor(mock);
    cfg.provider = "lemonade";
    PlainAgent agent(cfg);
    EXPECT_THROW(agent.switchModel("remote"), std::runtime_error);
    EXPECT_EQ(agent.config().modelId, "mock-model");
    mock.pushResponse(answer("Still local."));
    EXPECT_EQ(agent.processQuery("Where?").at("result"), "Still local.");
}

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
        EXPECT_NE(std::string(e.what()).find("127.0.0.1:" + std::to_string(mock.port())), std::string::npos) << e.what();
    }
    EXPECT_EQ(agent.config().modelId, "mock-model");
}

TEST(AgentSwitchModel, ACloudRecipeIsRefusedUnderLocalOnlyEvenWithoutAProviderPrefix) {
    TempDir dir("gaia_agent_switch_local");
    fs::create_directories(dir.path);
    testsupport::EnvGuard policy("GAIA_POLICY_FILE");
    const auto file = dir.path / "policy.json";
    std::ofstream(file) << R"({"network_policy":"local_ai_only"})";
    policy.set(file.u8string());
    bench::MockLlmServer mock;
    mock.setModelsList(R"({"data":[{"id":"another","recipe":"cloud","downloaded":false}]})");
    PlainAgent agent(cfgFor(mock));
    EXPECT_THROW(agent.switchModel("another"), std::runtime_error);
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

TEST(AgentSessionHistory, AResumeKeepsTheFolderLabelOnlyOnThatSession) {
    TempDir dir("gaia_agent_folder");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    const auto before = fs::current_path();
    const auto label = (dir.path / "a project").u8string();
    store->save("project", {}, label);
    agent.startSessionHistory(store, "project");
    mock.pushResponse(answer("First reply."));
    agent.processQuery("first");
    agent.startSessionHistory(store, "new");
    mock.pushResponse(answer("Second reply."));
    agent.processQuery("second");
    EXPECT_EQ(fs::current_path(), before);
    const auto sessions = store->list();
    ASSERT_EQ(sessions.size(), 2u);
    for (const auto& item : sessions) {
        EXPECT_EQ(item.workingDirectory, item.id == "project" ? label : "") << item.id;
    }
}

TEST(AgentSessionHistory, ImportKeepsTheOriginalAndOnlySavesPublicMessages) {
    TempDir dir("gaia_agent_import");
    fs::create_directories(dir.path);
    const auto original = dir.path / "original.json";
    const std::string source =
        R"({"chat_history":[{"role":"user","content":"Paris?"}],"working_directory":"old-folder","metadata":{"extra":"retain me"}})";
    std::ofstream(original, std::ios::binary) << source;
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    auto cfg = cfgFor(mock);
    cfg.resendReasoning = cfg.resendReasoningAcrossRequests = true;
    PlainAgent agent(cfg);
    const auto saved = agent.startSessionHistory(store, "original");
    ASSERT_NE(saved, "original");
    json response = json::parse(answer("France."));
    response["choices"][0]["message"]["reasoning_content"] = "private test field";
    mock.pushResponse(response.dump());
    ASSERT_EQ(agent.processQuery("Which country?").at("result"), "France.");
    ASSERT_TRUE(store->exists(saved));
    std::ifstream in(original, std::ios::binary);
    EXPECT_EQ(std::string(std::istreambuf_iterator<char>(in), {}), source);
    std::ifstream out(dir.path / (saved + ".json"), std::ios::binary);
    const std::string raw(std::istreambuf_iterator<char>(out), {});
    EXPECT_EQ(raw.find("private test field"), std::string::npos);
    EXPECT_EQ(raw.find("retain me"), std::string::npos);
    EXPECT_EQ(raw.find("old-folder"), std::string::npos);
    EXPECT_NE(raw.find("France."), std::string::npos);
    EXPECT_NE(raw.find("Paris?"), std::string::npos);
    for (const auto& msg : agent.history()) EXPECT_FALSE(msg.reasoning.has_value());
}

TEST(AgentSessionHistory, AnUnreadableReplacementLeavesThePreviousSessionActive) {
    TempDir dir("gaia_agent_switch");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    ASSERT_EQ(agent.startSessionHistory(store, "one"), "one");
    mock.pushResponse(answer("Only in the first."));
    agent.processQuery("first");
    std::ofstream(dir.path / "bad.json") << "broken";
    EXPECT_THROW(agent.startSessionHistory(store, "bad"), std::runtime_error);
    const auto before = store->load("one");
    EXPECT_EQ(agent.history().size(), before.size());
    mock.pushResponse(answer("Still in the first."));
    agent.processQuery("another");
    EXPECT_GT(store->load("one").size(), before.size());
    ASSERT_EQ(agent.startSessionHistory(store, "two"), "two");
    ASSERT_TRUE(agent.history().empty());
    mock.pushResponse(answer("Another chat."));
    agent.processQuery("start");
    EXPECT_EQ(mock.receivedBodies().back().find("Only in the first."), std::string::npos);
    ASSERT_FALSE(store->load("two").empty());
    EXPECT_EQ(store->load("one").back().content, "Still in the first.");
}

TEST(AgentSessionHistory, AnUnwritableSaveReportsTheCompletedTurn) {
    TempDir dir("gaia_agent_unsaved");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.startSessionHistory(store, "chat");
    // A directory at the target is never replaceable, even by a privileged CI worker.
    fs::create_directories(dir.path / "chat.json");
    mock.pushResponse(answer("Done."));
    try {
        agent.processQuery("go");
        FAIL() << "expected save failure";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("could not be saved to session 'chat'"), std::string::npos);
    }
    ASSERT_FALSE(agent.history().empty());
    EXPECT_EQ(agent.history().back().content, "Done.");
    EXPECT_TRUE(fs::is_directory(dir.path / "chat.json"));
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

TEST(AgentSessionHistory, TheSavedTranscriptOutlivesThePromptAndResumeCaps) {
    TempDir dir("gaia_session_cap");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    auto cfg = cfgFor(mock);
    cfg.maxHistoryMessages = 2;
    {
        PlainAgent agent(cfg);
        agent.startSessionHistory(store, "chat");
        for (int i = 0; i < 3; ++i) {
            mock.pushResponse(answer("answer " + std::to_string(i)));
            agent.processQuery("question " + std::to_string(i));
            EXPECT_LE(agent.history().size(), 2u);
        }
    }
    const auto saved = store->load("chat");
    ASSERT_EQ(saved.size(), 6u);
    for (size_t i = 0; i < 3; ++i) {
        EXPECT_EQ(saved[2 * i].content, "question " + std::to_string(i));
        EXPECT_EQ(saved[2 * i + 1].content, "answer " + std::to_string(i));
    }

    PlainAgent resumed(cfg);
    resumed.startSessionHistory(store, "chat");
    EXPECT_LE(resumed.history().size(), 2u);
    mock.pushResponse(answer("answer 3"));
    resumed.processQuery("question 3");
    const std::string sent = mock.receivedBodies().back();
    EXPECT_EQ(sent.find("question 0"), std::string::npos);
    EXPECT_NE(sent.find("question 2"), std::string::npos);
    const auto after = store->load("chat");
    ASSERT_EQ(after.size(), 8u);
    EXPECT_EQ(after.front().content, "question 0");
    EXPECT_EQ(after.back().content, "answer 3");
}

TEST(AgentSessionHistory, ExplicitHistoryReplacementAndClearingAlsoReplaceTheSavedTranscript) {
    TempDir dir("gaia_session_replace");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.startSessionHistory(store, "chat");
    mock.pushResponse(answer("answer 0"));
    agent.processQuery("question 0");

    Message earlier;
    earlier.role = MessageRole::USER;
    earlier.parts = std::vector<ContentPart>{ContentPart::makeText("replacement"),
                                             ContentPart::makeImageUrl("data:image/png;base64,YWJj")};
    earlier.reasoning = "private";
    agent.setHistory({earlier});
    mock.pushResponse(answer("answer 1"));
    agent.processQuery("question 1");
    const auto replaced = store->load("chat");
    ASSERT_EQ(replaced.size(), 3u);
    EXPECT_EQ(replaced.front().content, "replacement");
    EXPECT_FALSE(replaced.front().reasoning.has_value());
    EXPECT_FALSE(replaced.front().parts.has_value());
    agent.startSessionHistory(store, "chat");
    ASSERT_FALSE(agent.history().empty());
    EXPECT_FALSE(agent.history().front().parts.has_value());

    agent.clearHistory();
    mock.pushResponse(answer("answer 2"));
    agent.processQuery("question 2");
    const auto cleared = store->load("chat");
    ASSERT_EQ(cleared.size(), 2u);
    EXPECT_EQ(cleared.front().content, "question 2");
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
    TempDir dir("gaia_agent_stopped");
    auto store = std::make_shared<SessionStore>(dir.path.u8string());
    agent.startSessionHistory(store, "interrupted");
    agent.tools().registerTool("stop_here", "Stops the turn", [&](const json&) -> json {
        EXPECT_THROW(agent.stopSessionHistory(), std::runtime_error);
        agent.requestCancel("Stopped at your request.");
        return json{{"ok", true}};
    });

    const json r = agent.processQuery("go");

    EXPECT_EQ(r["result"], "Stopped at your request.");
    const auto history = store->load("interrupted");
    ASSERT_FALSE(history.empty());
    EXPECT_NE(history.back().content.find("stopped this reply"), std::string::npos);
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
    agent.setUserInputCallback([&](const std::string& q, const std::vector<std::string>& c,
                                   std::chrono::milliseconds timeout) {
        EXPECT_EQ(timeout, std::chrono::seconds(42));
        asked = q;
        offered = c;
        return std::optional<std::string>("green");
    });

    const json result = agent.tools().executeTool(
        "request_user_input", json{{"message", "Blue or green?"}, {"choices", json::array({"blue", "green"})},
                                   {"timeout_seconds", 42}});

    EXPECT_EQ(result, json("green"));
    EXPECT_EQ(asked, "Blue or green?");
    EXPECT_EQ(offered, (std::vector<std::string>{"blue", "green"}));
    EXPECT_NE(agent.systemPrompt().find("request_user_input"), std::string::npos);
}

TEST(AgentUserInput, SilenceIsNeverReturnedAsAnAnswer) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.setUserInputCallback(
        [](const std::string&, const std::vector<std::string>&, std::chrono::milliseconds timeout) {
            EXPECT_EQ(timeout, std::chrono::minutes(5));
            return std::optional<std::string>();
        });

    const json result = agent.tools().executeTool(
        "request_user_input", json{{"message", "Delete them?"}, {"default_if_no_response", "keep"}});

    ASSERT_EQ(result.value("status", ""), "unanswered");
    EXPECT_EQ(result.value("result", "").rfind("__NO_RESPONSE__", 0), 0u);
    EXPECT_EQ(result.value("unconfirmed_suggestion", ""), "keep");
}

TEST(AgentUserInput, InvalidChoicesDoNotReachTheUserAndInvalidAnswersStayOutOfHistory) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    int asked = 0;
    agent.setUserInputCallback([&](const auto&, const auto&, std::chrono::milliseconds) -> std::optional<std::string> {
        ++asked;
        return std::string(8193, 'a');
    });
    const json bad = {{"message", "Choose"}, {"choices", json::array({"a", "b", "c", "d", "e"})}};
    EXPECT_EQ(agent.tools().executeTool("request_user_input", bad).value("status", ""), "error");
    EXPECT_EQ(asked, 0);
    const auto reply = agent.tools().executeTool("request_user_input", json{{"message", "Color?"}});
    EXPECT_EQ(asked, 1);
    EXPECT_EQ(reply.value("status", ""), "error");
    EXPECT_EQ(reply.dump().find("aaaaa"), std::string::npos);
}

TEST(AgentUserInput, AStopDuringTheQuestionKeepsTheCallersLastWord) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.setUserInputCallback([&](const auto&, const auto&, std::chrono::milliseconds) -> std::optional<std::string> {
        agent.requestCancel("The window closed.");
        return "late answer";
    });
    mock.pushResponse(toolCall("request_user_input", {{"message", "Color?"}, {"continue_if_no_response", false}}));
    EXPECT_EQ(agent.processQuery("ask")["result"], "The window closed.");
    EXPECT_EQ(mock.receivedBodies().size(), 1u);
}

TEST(AgentUserInput, AnInvalidResponseAlsoRespectsTheStopOption) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    agent.setUserInputCallback([](const auto&, const auto&, std::chrono::milliseconds) { return std::optional<std::string>("  "); });
    mock.pushResponse(toolCall("request_user_input", {{"message", "Color?"}, {"continue_if_no_response", false}}));
    const auto reply = agent.processQuery("ask").at("result").get<std::string>();
    EXPECT_EQ(reply.rfind("[Cancelled after", 0), 0u);
    EXPECT_EQ(mock.receivedBodies().size(), 1u);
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

TEST(AgentToolScope, NewToolsCannotBroadenThisOrAnEmptyScope) {
    for (const bool empty : {false, true}) {
        bench::MockLlmServer mock;
        PlainAgent agent(cfgFor(mock));
        agent.setToolScope(empty ? std::vector<std::string>{} : std::vector<std::string>{"echo"});
        int runs = 0;
        agent.tools().registerTool("later", "A later tool", [&](const json&) -> json { return ++runs; });
        EXPECT_FALSE(agent.tools().hasTool("later"));
        EXPECT_EQ(agent.tools().executeTool("later", json::object()).value("status", ""), "error");
        EXPECT_EQ(runs, 0);
        EXPECT_EQ(agent.tools().hasTool("echo"), !empty);
        EXPECT_THROW(agent.setUserInputCallback([](const auto&, const auto&, std::chrono::milliseconds) { return std::nullopt; }),
                     std::runtime_error);
    }
}

TEST(AgentToolScope, LiteralToolNamesCannotActAsPatterns) {
    bench::MockLlmServer mock;
    PlainAgent agent(cfgFor(mock));
    for (const std::string name : {"*", "ech?", "[ea]*", "\\echo"}) {
        agent.tools().registerTool(name, "Literal", [](const json&) -> json { return 1; });
        ASSERT_TRUE(agent.tools().hasTool(name));
        EXPECT_THROW(agent.setToolScope({"echo", name}), std::invalid_argument);
        EXPECT_TRUE(agent.tools().isEnabled("add"));
    }
    agent.setToolScope({"echo"});
    EXPECT_TRUE(agent.tools().isEnabled("echo"));
    EXPECT_FALSE(agent.tools().isEnabled("add"));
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
        toolRegistry().registerTool("other_lookup", "A different service", [](const json&) -> json { return 0; });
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
