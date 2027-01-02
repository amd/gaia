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

TEST_F(PythonServiceTest, ASkillCanBeLoadedInTheTurnThatInstalledIt) {
    testsupport::EnvGuard python("GAIA_SKILL_PYTHON");
    python.set(MCP_HOSTILE_SERVER_BIN);
    const auto folder = dir / "skills" / "notes";
    SkillLibrary library({SkillRoot{"user", "skills", true, false}});
    ASSERT_THROW(library.loadFull("notes"), std::runtime_error);

    ToolRegistry tools;
    const json reply = {{"status", "success"}, {"name", "notes"}, {"version", "1.0.0"},
                        {"next_step", "Call load_skill to use its instructions now."}};
    const auto clear = registerSkillPackages(tools, library, true, [&] {
        return json{{"arguments", {{"script", json::array({{{"reply", reply}}})}}}};
    });
    std::function<void()> change;
    // The helper only answers, so the folder changes where the real one would change it.
    tools.setConfirmCallback([&](const std::string&, const json&) {
        change();
        return ToolConfirmResult::ALLOW_ONCE;
    });
    const auto write = [&] {
        std::filesystem::create_directories(folder);
        std::ofstream(folder / "SKILL.md") << "---\nname: notes\ndescription: Take notes\n---\n\nWrite it down.\n";
    };
    const auto erase = [&] { std::filesystem::remove_all(folder); };

    const std::vector<std::pair<std::string, json>> operations = {
        {"install_skill", json{{"name", "notes"}}}, {"capture_skill", json{{"source", "notes.zip"}}}};
    for (const auto& [tool, args] : operations) {
        change = write;
        const auto installed = tools.executeTool(tool, args);
        EXPECT_EQ(installed.at("status"), "success") << tool;
        EXPECT_EQ(installed.at("next_step"), reply.at("next_step")) << tool;
        EXPECT_NO_THROW(library.loadFull("notes")) << tool;
        change = erase;
        EXPECT_EQ(tools.executeTool("remove_skill", {{"name", "notes"}}).at("status"), "success");
        EXPECT_EQ(library.skills().count("notes"), 0u) << tool;
    }

    // A successful install can coexist with a built-in copy. Loading still opens the built-in one.
    const auto bundled = dir / "bundled" / "notes";
    std::filesystem::create_directories(bundled);
    std::ofstream(bundled / "SKILL.md") << "---\nname: notes\ndescription: Take notes\n---\n\nUse the starter.\n";
    library.setRoots({SkillRoot{"agent-bundled", "bundled", true, false}, SkillRoot{"user", "skills", true, false}});
    for (const auto& [tool, args] : operations) {
        change = write;
        const auto installed = tools.executeTool(tool, args);
        EXPECT_EQ(installed.at("status"), "success") << tool;
        const auto hint = installed.at("next_step").get<std::string>();
        EXPECT_NE(hint.find("load_skill opens the built-in instructions"), std::string::npos) << tool;
        EXPECT_EQ(library.loadFull("notes").root, "agent-bundled") << tool;
        EXPECT_TRUE(std::filesystem::exists(folder / "SKILL.md")) << tool;
        change = erase;
        EXPECT_EQ(tools.executeTool("remove_skill", {{"name", "notes"}}).at("status"), "success");
        EXPECT_EQ(library.loadFull("notes").root, "agent-bundled") << tool;
    }
    clear();
}

TEST(EngineeringTools, OnlyTheEvaluatedModelMayUseTheService) {
    EXPECT_TRUE(developerModel(" FIREWORKS.accounts/fireworks/models/deepseek-v4p1-flash-1214 "));
    EXPECT_FALSE(developerModel("fireworks.accounts/elsewhere/models/deepseek-v4p1-flash-1214"));
    EXPECT_FALSE(developerModel("deepseek-v4p1-flash-1214"));
    EXPECT_FALSE(developerModel("fireworks.deepseek-v4p1-flash"));
    EXPECT_FALSE(developerModel("fireworks.accounts/fireworks/models/deepseek-v4p1-flash"));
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
    EXPECT_EQ(tools.buildOpenAiToolSchemas().size(), 8u);
    EXPECT_EQ(tools.executeTool("engineering_status", json::object())["status"], "ok");
    model = "local";
    EXPECT_EQ(tools.executeTool("engineering_status", json::object())["status"], "error");
    EXPECT_EQ(invoked, 1);
    tools.withholdTools({"start_gaia_fix"});
    EXPECT_TRUE(updateEngineeringTools(tools, false));
    EXPECT_TRUE(updateEngineeringTools(tools, true));
    EXPECT_FALSE(tools.hasTool("start_gaia_fix"));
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
                           "approve_engineering_code", "start_gaia_fix", "open_engineering_app", "revoke_engineering_context"})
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
