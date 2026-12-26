// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/cli_setup.h"
#include "../agents/gaiacpp/engineering_tools.h"
#include "../agents/gaiacpp/mail_tools.h"
#include "support/env.h"

#include <filesystem>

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
