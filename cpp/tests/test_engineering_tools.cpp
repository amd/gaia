// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/cli_setup.h"
#include "../agents/gaiacpp/engineering_tools.h"
#include "../agents/gaiacpp/mail_tools.h"
#include "../agents/gaiacpp/python_service.h"
#include "../agents/gaiacpp/skill_packages.h"
#include "support/env.h"

#include <filesystem>
#include <fstream>
#include <random>

namespace gaia {

TEST(MailTools, ReadingRunsOnTheConnectorsGrant) {
    for (const char* name : {"list_connected_mailboxes", "check_mailbox_access", "list_inbox",
                             "search_email", "read_email", "get_thread", "list_mail_folders", "list_waiting_on_you"}) {
        EXPECT_TRUE(isMailRead(name));
        EXPECT_FALSE(needsPersonToApprove(name));
    }
    testsupport::EnvGuard python("GAIA_MAIL_PYTHON");
    python.set((std::filesystem::temp_directory_path() / "no-such-interpreter").u8string());
    ToolRegistry tools;
    registerMailTools(tools, [] { return json::object(); });
    EXPECT_EQ(tools.allTools().size(), 8u);
    for (const auto& [name, info] : tools.allTools()) EXPECT_EQ(info.policy, ToolPolicy::ALLOW) << name;
    EXPECT_FALSE(isMailRead("send_now"));
    EXPECT_FALSE(isMailRead("send_draft"));
}

class PythonServiceTest : public testing::Test {
protected:
    // The stand-in helper writes a log named after its first argument, "-I", into the working folder.
    std::filesystem::path back = std::filesystem::current_path();
    std::filesystem::path dir;
    void SetUp() override {
        const auto path = std::filesystem::temp_directory_path() / ("gaia-helper-" + std::to_string(std::random_device{}()));
        ASSERT_TRUE(std::filesystem::create_directory(path));
        dir = path;
        std::filesystem::current_path(dir);
    }
    void TearDown() override {
        std::filesystem::current_path(back);
        if (!dir.empty()) std::filesystem::remove_all(dir);
    }

    static json call(PythonService& host, const json& step) {
        return host.request("tools/call", {{"arguments", {{"script", json::array({step})}}}});
    }

    static void expectUnconfirmed(const std::string& said) {
        EXPECT_NE(said.find("may already have succeeded"), std::string::npos) << said;
        EXPECT_NE(said.find("before repeating"), std::string::npos) << said;
        EXPECT_EQ(said.find("MCP"), std::string::npos) << said;
    }

    static void expectFreshRequest(PythonService& host) {
        EXPECT_FALSE(host.running());
        EXPECT_EQ(call(host, {{"reply", {{"ok", true}}}}), json({{"ok", true}}));
        host.clear();
        std::ifstream log("-I");
        ASSERT_TRUE(log);
        int starts = 0, requests = 0;
        for (std::string line; std::getline(log, line);) {
            if (line.rfind("pid ", 0) == 0) ++starts;
            else if (json::parse(line).at("method") == "tools/call") ++requests;
        }
        EXPECT_EQ(starts, 2);
        EXPECT_EQ(requests, 2) << "the failed action must never be replayed";
    }
};

TEST_F(PythonServiceTest, EngineeringHelperAndLastCategoryBelongToTheChat) {
    testsupport::EnvGuard mode("GAIA_DEVELOPER_MODE"), python("GAIA_ENGINEERING_PYTHON");
    mode.set("1");
    python.set(MCP_HOSTILE_SERVER_BIN);
    const auto model = [] { return "fireworks.deepseek-v4p1-flash-1214"; };
    auto chat = std::make_shared<EngineeringSession>();
    std::weak_ptr<PythonService> original;
    {
        ToolRegistry first;
        EngineeringObserver observe;
        registerEngineeringTools(first, model, {}, &observe, chat);
        ASSERT_TRUE(chat->host && observe);
        original = chat->host;
        EXPECT_EQ(call(*chat->host, {{"reply", {{"started", true}}}}), json({{"started", true}}));
        EngineeringTurn turn;
        turn.record("list_inbox", true, 1, false);
        observe(turn);
    }
    // Destruction and reconstruction of the registry is what changing
    // folders does. Neither a new process nor a new chat has this state.
    ASSERT_FALSE(original.expired());
    ToolRegistry rebuilt, unrelated;
    const auto clear = registerEngineeringTools(rebuilt, model, {}, nullptr, chat);
    ASSERT_TRUE(clear);
    ASSERT_EQ(chat->host, original.lock());
    EXPECT_TRUE(chat->host->running());
    EXPECT_EQ(chat->latest, "inbox/feedback");
    EXPECT_EQ(call(*chat->host, {{"reply", {{"status", "verified"}}}}), json({{"status", "verified"}}));
    auto another = std::make_shared<EngineeringSession>();
    registerEngineeringTools(unrelated, model, {}, nullptr, another);
    ASSERT_TRUE(another->host);
    EXPECT_NE(chat->host, another->host);
    EXPECT_FALSE(another->host->running());
    EXPECT_TRUE(another->latest.empty());
    clear();
    EXPECT_FALSE(chat->host->running());
    EXPECT_TRUE(chat->latest.empty());
}

TEST_F(PythonServiceTest, EngineeringClearAndChatExitLetTheHelperFinalize) {
    auto helper = std::make_shared<PythonService>(MCP_HOSTILE_SERVER_BIN, "unused");
    {
        EngineeringSession chat;
        chat.host = helper;
        const json step = {{"reply", {{"ok", true}}}, {"record_eof", true}};
        EXPECT_EQ(call(*helper, step), json({{"ok", true}}));
        chat.clear();
        EXPECT_FALSE(helper->running());
        EXPECT_EQ(call(*helper, step), json({{"ok", true}}));
    }
    EXPECT_FALSE(helper->running());
    std::ifstream log("-I");
    int finished = 0;
    for (std::string line; std::getline(log, line);)
        if (line == "finished on EOF") ++finished;
    EXPECT_EQ(finished, 2);
}

TEST_F(PythonServiceTest, AHelperThatIgnoresEofIsStillStopped) {
    PythonService helper(MCP_HOSTILE_SERVER_BIN, "unused");
    const json script = json::array({{{"reply", {{"ok", true}}}}, {{"sleep_ms", 30000}}});
    ASSERT_EQ(helper.request("tools/call", {{"arguments", {{"script", script}}}}), json({{"ok", true}}));
    const auto started = std::chrono::steady_clock::now();
    helper.clear(std::chrono::milliseconds(50));
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(10));
    EXPECT_FALSE(helper.running());
}

TEST_F(PythonServiceTest, AMissingInterpreterIsAStartupFailure) {
    PythonService host("gaia-test-absent-interpreter-49231", "unused");
    try {
        call(host, json::object());
        FAIL() << "missing interpreter accepted a request";
    } catch (const std::runtime_error& e) {
        const std::string said = e.what();
        EXPECT_NE(said.find("did not run"), std::string::npos) << said;
        EXPECT_EQ(said.find("may already have succeeded"), std::string::npos) << said;
    }
    EXPECT_FALSE(host.running());
}

TEST_F(PythonServiceTest, AHelperThatDiesIsReportedInPlainWordsAndRestarted) {
    PythonService host(MCP_HOSTILE_SERVER_BIN, "unused");
    ToolRegistry tools;
    registerEngineeringTools(tools, [] { return "fireworks.deepseek-v4p1-flash-1214"; },
        [&](const std::string& method, const json& params) {
            if (method == "prepare") return params.at("args");
            return call(host, {{"exit", 3}});
        });
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const auto result = tools.executeTool("start_gaia_fix", {{"problem", "test job"}});
    EXPECT_EQ(result.at("status"), "error");
    const auto said = result.at("error").get<std::string>();
    expectUnconfirmed(said);
    EXPECT_NE(said.find("GAIA's helper program stopped"), std::string::npos) << said;
    expectFreshRequest(host);
}

TEST_F(PythonServiceTest, ATimeoutNamesTheLimitAndKeepsTheTechnicalReasonInTheLog) {
    PythonService host(MCP_HOSTILE_SERVER_BIN, "unused", 1);
    testing::internal::CaptureStderr();
    std::string said;
    try {
        call(host, {{"hang", true}});
    } catch (const ServiceUnansweredError& e) {
        said = e.what();
    }
    const auto diagnostic = testing::internal::GetCapturedStderr();
    expectUnconfirmed(said);
    EXPECT_NE(said.find("timed out after 1 second"), std::string::npos) << said;
    EXPECT_EQ(said.find("restart"), std::string::npos) << said;
    EXPECT_EQ(said.find("mcp_servers.json"), std::string::npos) << said;
    EXPECT_NE(diagnostic.find("request id"), std::string::npos) << diagnostic;
    EXPECT_NE(diagnostic.find("within 1s"), std::string::npos) << diagnostic;
    expectFreshRequest(host);
}

TEST_F(PythonServiceTest, AnUnreadableReplyRetiresTheHelperEvenIfItIsStillRunning) {
    PythonService host(MCP_HOSTILE_SERVER_BIN, "unused");
    EXPECT_THROW(call(host, {{"line", "not JSON"}}), ServiceUnansweredError);
    expectFreshRequest(host);
}

TEST_F(PythonServiceTest, AReplyWithNoResultOrErrorCannotConfirmAnAction) {
    PythonService host(MCP_HOSTILE_SERVER_BIN, "unused");
    EXPECT_THROW(call(host, {{"line", R"({"jsonrpc":"2.0","id":0})"}}), ServiceUnansweredError);
    expectFreshRequest(host);
}

TEST_F(PythonServiceTest, AReportedErrorKeepsItsMeaningAndStopRemainsCancellation) {
    bool stop = false;
    PythonService host(MCP_HOSTILE_SERVER_BIN, "unused", 3, [&] { return stop; });
    try {
        host.request("missing", json::object());
        FAIL() << "the helper rejected this method";
    } catch (const std::runtime_error& e) {
        EXPECT_STREQ(e.what(), "no missing");
    }
    EXPECT_TRUE(host.running());
    stop = true;
    EXPECT_THROW(call(host, {{"hang", true}}), MCPCancelledError);
    EXPECT_FALSE(host.running());
}

TEST_F(PythonServiceTest, AnInstallCheckWithNoResultInstallsNothingAndAsksNobody) {
    testsupport::EnvGuard python("GAIA_SKILL_PYTHON");
    python.set(MCP_HOSTILE_SERVER_BIN);
    const auto install = [](const json& params) {
        ToolRegistry tools;
        SkillLibrary library({SkillRoot{"user", "skills", true, false}});
        const auto clear = registerSkillPackages(tools, library, true, [&] { return params; });
        int asked = 0;
        tools.setConfirmCallback([&](const std::string&, const json&) {
            ++asked;
            return ToolConfirmResult::ALLOW_ONCE;
        });
        const auto result = tools.executeTool("install_skill", {{"name", "notes"}});
        clear();
        EXPECT_EQ(asked, 0);
        EXPECT_EQ(result.at("executed"), false);
        return result.at("error").get<std::string>();
    };
    // A helper too old to know the check refuses it, and is never sent the install.
    EXPECT_EQ(install(json::object()), "no check_skill_install");
    const auto said = install({{"arguments", {{"script", json::array({{{"exit", 3}}})}}}});
    EXPECT_NE(said.find("nothing was installed"), std::string::npos) << said;
    EXPECT_EQ(said.find("may already have succeeded"), std::string::npos) << said;
}

TEST(EngineeringTools, OnlyTheEvaluatedModelMayUseTheService) {
    const std::string path = "accounts/fireworks/models/deepseek-v4p1-flash-1214";
    EXPECT_FALSE(developerModel(engineeringModelId(path, "http://localhost:8000/v1")));
    EXPECT_TRUE(developerModel(engineeringModelId(path, "https://api.fireworks.ai/inference/v1")));
    EXPECT_FALSE(developerModel(engineeringModelId(path, "https://api.fireworks.ai/inference/v1/other")));
    EXPECT_TRUE(developerModel(" FIREWORKS.accounts/fireworks/models/deepseek-v4p1-flash-1214 "));
    EXPECT_FALSE(developerModel("fireworks.accounts/elsewhere/models/deepseek-v4p1-flash-1214"));
    EXPECT_FALSE(developerModel("deepseek-v4p1-flash-1214"));
    EXPECT_FALSE(developerModel("fireworks.deepseek-v4p1-flash"));
    EXPECT_FALSE(developerModel("fireworks.accounts/fireworks/models/deepseek-v4p1-flash"));
    const std::string fast = "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast";
    EXPECT_TRUE(developerModel("fireworks." + fast));
    EXPECT_TRUE(developerModel(engineeringModelId(fast, "https://api.fireworks.ai/inference/v1")));
    EXPECT_FALSE(developerModel(engineeringModelId(fast, "http://localhost:8000/v1")));
    EXPECT_FALSE(developerModel("fireworks.accounts/elsewhere/routers/deepseek-v4p1-flash-1214-ultrafast"));
    EXPECT_FALSE(developerModel("fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214-ultrafast"));
    EXPECT_FALSE(developerModel("fireworks.deepseek-v4p1-flash-1214-ultrafast"));
    ToolRegistry tools;
    int invoked = 0;
    std::string model = "local";
    auto current = [&] { return model; };
    auto service = [&](const std::string&, const json&) {
        ++invoked;
        return json{{"status", "ok"}};
    };
    registerEngineeringTools(tools, current, service);
    EXPECT_TRUE(tools.buildOpenAiToolSchemas().empty());
    model = "fireworks.deepseek-v4p1-flash-1214";
    ASSERT_TRUE(updateEngineeringTools(tools, developerModel(model)));
    EXPECT_EQ(tools.buildOpenAiToolSchemas().size(), 9u);
    EXPECT_TRUE(tools.isEnabled("start_gaia_self_test"));
    EXPECT_EQ(tools.executeTool("engineering_status", json::object())["status"], "ok");
    model = "local";
    EXPECT_EQ(tools.executeTool("engineering_status", json::object())["status"], "error");
    EXPECT_EQ(invoked, 1);
    tools.withholdTools({"start_gaia_fix"});
    EXPECT_TRUE(updateEngineeringTools(tools, false));
    EXPECT_TRUE(updateEngineeringTools(tools, true));
    EXPECT_FALSE(tools.hasTool("start_gaia_fix"));
}

TEST(EngineeringTools, CategorizesOnlyKnownToolsAndKeepsHealthyTurnsLocal) {
    ToolRegistry tools;
    EngineeringObserver observe;
    std::string model = "fireworks.deepseek-v4p1-flash-1214";
    std::vector<json> received;
    auto clear = registerEngineeringTools(tools, [&] { return model; },
        [&](const std::string& method, const json& params) {
            EXPECT_EQ(method, "observe");
            received.push_back(params);
            return json::object();
        }, &observe);
    ASSERT_TRUE(observe);
    EngineeringTurn turn;
    turn.record("private-tool-label", false, 80, true);
    turn.record("load_skill", true, 1, false);
    EXPECT_EQ(turn.latest, "skills/feedback");
    turn.record("list_inbox", true, 2, false);
    turn.record("list_skills", true, 2, false);
    observe(turn);
    EXPECT_TRUE(received.empty());
    EXPECT_EQ(turn.latest, "inbox/feedback");
    turn.record("read_email", false, 1, true);
    turn.record("list_inbox", true, 2, false);
    EXPECT_EQ(turn.latest, "mail-read/timeout");
    turn.record("read_email", false, 2, false);
    turn.record("file_search", true, 31, false);
    turn.record("load_skill", false, 2, false);
    observe(turn);
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0].size(), 2u);
    EXPECT_EQ(received[0]["codes"], json::array({"files/slow","mail-read/repeated","skills/failed"}));
    model = "local";
    observe(turn);
    EXPECT_EQ(received.size(), 1u);
    clear();
}

TEST(EngineeringTools, MessageAndThreadFailuresAreNotRetriesOfOneOperation) {
    EngineeringTurn turn;
    turn.record("read_email", false, 1, false);
    EXPECT_EQ(turn.latest, "mail-read/failed");
    turn.record("get_thread", false, 1, false);
    EXPECT_EQ(turn.latest, "mail-thread/failed");
    ASSERT_EQ(turn.failures.size(), 2u);
    EXPECT_EQ(turn.failures.at("mail-read"), "failed");
    EXPECT_EQ(turn.failures.at("mail-thread"), "failed");
    turn.record("get_thread", false, 1, false);
    EXPECT_EQ(turn.latest, "mail-thread/repeated");
    EXPECT_EQ(turn.failures.at("mail-read"), "failed");
}

TEST(EngineeringTools, OnlyKnownTurnStopsBecomeFindings) {
    EngineeringTurn turn;
    for (const char* code : {"", "error", "cancelled", "cap", "time", "private-synthetic-4272"}) {
        turn.finish(code);
        EXPECT_TRUE(turn.latest.empty());
        EXPECT_TRUE(turn.failures.empty());
    }
    turn.finish("empty");
    EXPECT_EQ(turn.latest, "response/empty");
    EXPECT_EQ(turn.failures.at("response"), "empty");
    turn = {};
    turn.record("list_inbox", true, 2, false);
    turn.finish("loop");
    EXPECT_EQ(turn.latest, "response/repeated");
    EXPECT_EQ(turn.failures.at("response"), "repeated");
    turn = {};
    turn.finish("tool_call_format");
    EXPECT_EQ(turn.latest, "response/failed");
    turn = {};
    turn.record("list_inbox", false, 2, true);
    turn.finish("empty");
    EXPECT_EQ(turn.latest, "inbox/timeout");
    EXPECT_EQ(turn.failures.size(), 1u);
}

TEST(EngineeringTools, MissingFilesAreNotFailedRetries) {
    EngineeringTurn turn;
    turn.record("file_read", false, 0.3, false, true);
    turn.record("file_search", false, 0.3, false, true);
    EXPECT_EQ(turn.latest, "files/missing");
    EXPECT_EQ(turn.failures.at("files"), "missing");
    turn.record("file_read", false, 10, true);
    EXPECT_EQ(turn.latest, "files/timeout");
    turn.record("list_inbox", false, 1, false);
    turn.record("file_read", false, 0.3, false, true);
    EXPECT_EQ(turn.latest, "inbox/failed");
}

TEST(EngineeringTools, RepairPagesHaveExactContinuationAndFullFileHash) {
    std::string body;
    for (int i = 0; i < 200; ++i) body += std::string(49, 'x') + "\n";
    json page{{"content", body}, {"lines", 350}, {"content_hash", "anchor"}};
    compactRepairResult("file_read", {{"start_line", 45}}, page);
    EXPECT_EQ(page["content"], body.substr(0, 5399));
    EXPECT_EQ(page["content_hash"], "anchor");
    EXPECT_EQ(page["lines"], 350);
    EXPECT_EQ(page["next_start_line"], 153);
    EXPECT_EQ(page["truncated"], true);
    page = {{"content", std::string(5399, 'x') + "\xe2\x82\xac"}};
    compactRepairResult("file_read", json::object(), page);
    EXPECT_EQ(page["content"], std::string(5399, 'x'));
    EXPECT_EQ(page["next_start_line"], 2);
    page = {{"content", body.substr(0, 9000)}};
    compactRepairResult("file_read", {{"end_line", 180}}, page);
    EXPECT_FALSE(page.contains("truncated"));
}

TEST(EngineeringTools, ExplicitRepairRequestsUseTheManagedHost) {
    EXPECT_TRUE(requestsGaiaRepair("Please fix this bug in GAIA, it clipped the label."));
    EXPECT_TRUE(requestsGaiaRepair("Please repair GAIA's sidebar."));
    EXPECT_TRUE(requestsGaiaRepair("Fix yourself after that timeout"));
    EXPECT_TRUE(requestsGaiaRepair("Fix this issue in GAIA, don't push."));
    EXPECT_FALSE(requestsGaiaRepair("GAIA, fix this bug in my script"));
    EXPECT_FALSE(requestsGaiaRepair("Please fix gaiax in this folder"));
    EXPECT_FALSE(requestsGaiaRepair("How can I fix GAIA?"));
    EXPECT_FALSE(requestsGaiaRepair("Do not fix GAIA, explain this."));
    EXPECT_FALSE(requestsGaiaRepair("Show my inbox and list issues"));
}

TEST(EngineeringTools, ExplicitSkillRequestsNarrowTheTaskWithoutSendingUserText) {
    ToolRegistry tools;
    auto session = std::make_shared<EngineeringSession>();
    session->latest = "files/missing";
    std::string request = "Fix duplicate threads in GAIA's Inbox-Triage skill for private-example";
    std::vector<json> received;
    registerEngineeringTools(tools, [] { return "fireworks.deepseek-v4p1-flash-1214"; },
        [&](const std::string& method, const json& params) {
            if (method == "prepare") received.push_back(params);
            return params.at("args");
        }, nullptr, session, [&]() -> const std::string& { return request; });
    tools.setConfirmCallback([](const std::string&, const json&) { return ToolConfirmResult::ALLOW_ONCE; });
    const json args = {{"problem", "Inbox triage"}};
    tools.executeTool("start_gaia_fix", args);
    request = "Please fix the inbox triage skill for private-example.";
    tools.executeTool("start_gaia_fix", args);
    request = "I used inbox triage. Fix list_inbox for private-example.";
    tools.executeTool("start_gaia_fix", args);
    request = "I saw a message twice. Fix that in the inbox triage skill.";
    tools.executeTool("start_gaia_fix", args);
    ASSERT_EQ(received.size(), 4u);
    EXPECT_EQ(received[0].at("inbox_skill"), true);
    EXPECT_EQ(received[0].at("previous"), "inbox-skill/duplicate");
    EXPECT_EQ(received[1].at("inbox_skill"), true);
    EXPECT_EQ(received[1].at("previous"), "files/missing");
    EXPECT_FALSE(received[2].contains("inbox_skill"));
    EXPECT_EQ(received[2].at("previous"), "files/missing");
    EXPECT_EQ(received[3].at("previous"), "inbox-skill/duplicate");
    EXPECT_EQ(session->latest, "files/missing");
    for (const auto& params : received) EXPECT_EQ(params.dump().find("private-example"), std::string::npos);
}

TEST(EngineeringTools, RepairRequestsAcceptPronounInGaia) {
    EXPECT_TRUE(requestsGaiaRepair("Please fix that in GAIA's inbox-triage skill and test it."));
    EXPECT_TRUE(requestsGaiaRepair("Fix it in GAIA"));
    EXPECT_TRUE(requestsGaiaRepair("Repair this in GAIA."));
    EXPECT_FALSE(requestsGaiaRepair("How can I fix it in GAIA?"));
    EXPECT_FALSE(requestsGaiaRepair("Do not fix that in GAIA"));
    EXPECT_FALSE(requestsGaiaRepair("Fix it in my project using GAIA"));
    EXPECT_FALSE(requestsGaiaRepair("Fix my project in GAIA"));
    EXPECT_FALSE(requestsGaiaRepair("fix in GAIA"));
    EXPECT_FALSE(requestsGaiaRepair("fix that without GAIA"));
}

TEST(EngineeringTools, RepairRequestsAcceptNamedInboxTriageSkill) {
    EXPECT_TRUE(requestsGaiaRepair("Fix duplicate threads in GAIA's inbox-triage skill."));
    EXPECT_TRUE(requestsGaiaRepair("Please fix duplicate replies in the inbox triage skill"));
    EXPECT_TRUE(requestsGaiaRepair("Fix the inbox-triage skill"));
    EXPECT_TRUE(requestsGaiaRepair("Repair the previous example in GAIA's inbox-triage skill"));
    EXPECT_TRUE(requestsGaiaRepair("Improve GAIA's inbox triage skill"));
    EXPECT_TRUE(requestsGaiaRepair("Fix duplicate threads in GAIA\xe2\x80\x99s inbox-triage skill."));
    EXPECT_TRUE(requestsGaiaRepair("I saw two copies. Please fix duplicate threads in GAIA's inbox-triage skill."));
    EXPECT_TRUE(requestsGaiaRepair("Fix duplicate threads in hub/skills/inbox-triage/SKILL.md"));
    EXPECT_TRUE(requestsGaiaRepair("Fix the skill inbox-triage"));
    EXPECT_FALSE(requestsGaiaRepair("Don\xe2\x80\x99t debug the inbox-triage skill."));
    EXPECT_FALSE(requestsGaiaRepair("Explain how to fix duplicate threads in the inbox triage skill."));
    EXPECT_FALSE(requestsGaiaRepair("Fix my project using GAIA's inbox-triage skill"));
    EXPECT_FALSE(requestsGaiaRepair("Fix my project in GAIA"));
    EXPECT_FALSE(requestsGaiaRepair("How can I fix duplicate threads in GAIA's inbox-triage skill?"));
    EXPECT_FALSE(requestsGaiaRepair("Do not fix duplicate threads in the inbox triage skill"));
    EXPECT_FALSE(requestsGaiaRepair("Fix this without editing the inbox-triage skill"));
    EXPECT_FALSE(requestsGaiaRepair("Do not improve GAIA's inbox-triage skill"));
    EXPECT_FALSE(requestsGaiaRepair("Don't patch GAIA's inbox-triage skill"));
    EXPECT_FALSE(requestsGaiaRepair("use the inbox-triage skill"));
}

TEST(EngineeringTools, DiscussionAppliesOnlyToTheRepairItIntroduces) {
    EXPECT_TRUE(requestsGaiaRepair("Fix that in GAIA's inbox-triage skill and show me how to test it."));
    EXPECT_TRUE(requestsGaiaRepair("Fix GAIA and tell me how I can check it. Don't edit my files."));
    EXPECT_TRUE(requestsGaiaRepair("Fix GAIA. How can I verify it?"));
    EXPECT_TRUE(requestsGaiaRepair("How do I use GAIA? Please fix GAIA's sidebar too."));
    EXPECT_TRUE(requestsGaiaRepair("Explain how to fix GAIA. Then fix GAIA's sidebar."));
    EXPECT_FALSE(requestsGaiaRepair("Show me how to fix GAIA's sidebar."));
    EXPECT_FALSE(requestsGaiaRepair("How could we fix GAIA?"));
    EXPECT_FALSE(requestsGaiaRepair("Please do not fix GAIA or retry anything."));
    EXPECT_FALSE(requestsGaiaRepair("How should I fix that in GAIA's inbox-triage skill?"));
    EXPECT_FALSE(requestsGaiaRepair("Do not edit or fix GAIA. Read my notes."));
    EXPECT_FALSE(requestsGaiaRepair("Please don't edit, debug, or patch GAIA."));
    EXPECT_FALSE(requestsGaiaRepair("Never alter or try to fix GAIA."));
    EXPECT_FALSE(requestsGaiaRepair("Do not edit my notes or fix GAIA."));
    EXPECT_FALSE(requestsGaiaRepair("How can I edit, repair or improve GAIA?"));
    EXPECT_TRUE(requestsGaiaRepair("Do not edit my notes. Fix GAIA."));
    EXPECT_TRUE(requestsGaiaRepair("Please do not edit my project, but fix GAIA."));
    EXPECT_TRUE(requestsGaiaRepair("Never mind the issue in the project. Please fix GAIA."));
}

TEST(EngineeringTools, RepairRequestsAcceptShortFeatureDescriptors) {
    EXPECT_TRUE(requestsGaiaRepair("Fix that search problem in GAIA."));
    EXPECT_TRUE(requestsGaiaRepair("Please fix the inbox sorting bug in GAIA"));
    EXPECT_TRUE(requestsGaiaRepair("Fix GAIA"));
    EXPECT_TRUE(requestsGaiaRepair("Fix yourself after that timeout"));
    EXPECT_FALSE(requestsGaiaRepair("How can I fix that search problem in GAIA?"));
    EXPECT_FALSE(requestsGaiaRepair("Fix that search problem in my script"));
    EXPECT_FALSE(requestsGaiaRepair("Fix my project using GAIA."));
    EXPECT_FALSE(requestsGaiaRepair("Fix the issue without GAIA."));
}

TEST(EngineeringTools, RepairSearchOpensOneExactRelativeFile) {
    namespace fs = std::filesystem;
    const auto dir = fs::path("repair-search-" + std::to_string(std::random_device{}()));
    ASSERT_TRUE(fs::create_directory(dir));
    std::ofstream(dir / "only.cpp") << "first\nfind this symbol\n";
    const auto search = repairFileSearch().callback;
    const auto result = search({{"pattern", (dir / "only.cpp").generic_u8string()},
                                {"content_pattern", "symbol"}});
    EXPECT_EQ(result.at("total"), 1);
    EXPECT_EQ(result.at("matches").at(0).at("line"), 2);
    EXPECT_EQ(fs::u8path(result.at("searched").get<std::string>()).filename(), "only.cpp");
    EXPECT_TRUE(search({{"path", dir.u8string()}, {"pattern", "../outside.cpp"}}).contains("error"));
    EXPECT_TRUE(search({{"path", dir.u8string()}, {"pattern", ".git/config"}}).contains("error"));
    EXPECT_TRUE(fs::remove(dir / "only.cpp"));
    EXPECT_TRUE(fs::remove(dir));
}

TEST(EngineeringTools, RepairLimitsLargeDirectoryListingsAndSizeMaps) {
    json results{{"files", std::vector<std::string>(1200, "file.py")},
                 {"directories", {"nested"}}, {"file_sizes", {{"file.py", 99}}}, {"total", 1201}};
    compactRepairResult("list_files", json::object(), results);
    EXPECT_EQ(results["files"].size(), 64);
    EXPECT_EQ(results["directories"].size(), 1);
    EXPECT_EQ(results["total"], 1201);
    EXPECT_TRUE(results["truncated"]);
    EXPECT_FALSE(results.contains("file_sizes"));
}

TEST(EngineeringTools, RepairSearchKeepsTotalAndHonorsExplicitLimits) {
    json results{{"matches", std::vector<int>(50, 1)}, {"total", 123}};
    compactRepairResult("file_search", {{"max_results", 50}}, results);
    EXPECT_EQ(results["matches"].size(), 50);
    compactRepairResult("file_search", json::object(), results);
    EXPECT_EQ(results["matches"].size(), 16);
    EXPECT_EQ(results["total"], 123);
    EXPECT_EQ(results["truncated"], true);
}

TEST(EngineeringTools, RepairReadsSourceOnlyAndReturnsRelativePaths) {
    EXPECT_TRUE(repairFileRequest("file_read", {{"path", "src/gaia/example.py"}}));
    EXPECT_TRUE(repairFileRequest("file_search", {{"path", "."}, {"pattern", "**/*.md"}}));
    for (const auto& path : {"/other", "../outside", "C:\\private", "~/.config", ".git", ".GIT/config",
                             "work/../.git", "src\\.env", "\\\\server\\share"}) {
        EXPECT_FALSE(repairFileRequest("file_search", {{"pattern", path}})) << path;
        EXPECT_FALSE(repairFileRequest("file_edit", {{"path", path}})) << path;
    }
    EXPECT_FALSE(repairFileRequest("bash_execute", {{"command", "git status"}}));
    EXPECT_FALSE(repairFileRequest("start_gaia_fix", {{"problem", "again"}}));
    EXPECT_FALSE(repairFileRequest("read_email", json::object()));
    json result = {{"matches", json::array({{{"path", "/private/user/work/src/test.py"}, {"line", 7}}})},
                   {"error", "Could not read /private/user/work. In /private/user/work."}};
    makeRepairPathsRelative(result, "/private/user/work");
    EXPECT_EQ(result["matches"][0]["path"], "./src/test.py");
    EXPECT_EQ(result["matches"][0]["line"], 7);
    EXPECT_EQ(result.dump().find("private"), std::string::npos);
}

TEST(EngineeringTools, ApprovalCoversThePreparedJobOnceAndRechecksTheModel) {
    ToolRegistry tools;
    std::string model = "fireworks.deepseek-v4p1-flash-1214";
    int asked = 0, executed = 0;
    registerEngineeringTools(tools, [&] { return model; }, [&](const std::string& method, const json& params) {
        if (method == "prepare") return json{{"job_id", "job"}, {"revision", 7}};
        EXPECT_EQ(params.at("args").at("revision"), 7);
        ++executed;
        return json{{"status", "ok"}};
    });
    for (const auto name : {"share_engineering_context", "append_engineering_context",
                           "approve_engineering_code", "start_gaia_fix", "start_gaia_self_test", "open_engineering_app", "revoke_engineering_context"})
        EXPECT_TRUE(needsPersonToApprove(name));
    const std::string tool = "approve_engineering_code";
    tools.preApprove(tool);
    tools.setConfirmCallback([&](const std::string&, const json& args) {
        EXPECT_EQ(args.at("revision"), 7);
        if (++asked == 2) model = "local";
        return ToolConfirmResult::ALWAYS_ALLOW;
    });
    EXPECT_EQ(tools.executeTool(tool, {{"job_id", "job"}})["status"], "ok");
    EXPECT_EQ(tools.executeTool(tool, {{"job_id", "job"}})["status"], "error");
    EXPECT_EQ(asked, 2);
    EXPECT_EQ(executed, 1);
}
}  // namespace gaia
