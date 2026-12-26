// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Commands a yes covers one time only, from lists shared with the Python agent's test.

#include <gtest/gtest.h>

#include <fstream>
#include <memory>
#include <string>
#include <vector>

#include <gaia/security.h>
#include <gaia/tool_registry.h>
#include <gaia/types.h>

#include "bash_tools.h"

using namespace gaia;

namespace {

std::vector<std::string> commands(const char* list) {
    std::ifstream in(std::string(GAIA_REPO_FIXTURES_DIR) + "/one_time_commands.json");
    return json::parse(in).at(list).get<std::vector<std::string>>();
}

// bash_execute with a callback that runs nothing.
struct Shell {
    ToolRegistry registry;
    std::shared_ptr<AllowedToolsStore> grants = std::make_shared<AllowedToolsStore>("");
    int asked = 0;
    int ran = 0;

    explicit Shell(ToolConfirmResult answer) {
        ToolInfo tool = BashTools::bashExecute();
        tool.callback = [this](const json&) {
            ++ran;
            return json{{"status", "success"}};
        };
        registry.registerTool(std::move(tool));
        registry.setAllowedToolsStore(grants);
        registry.setConfirmCallback([this, answer](const std::string&, const json&) {
            ++asked;
            return answer;
        });
    }
    void run(const std::string& command) { registry.executeTool("bash_execute", {{"command", command}}); }
};

}  // namespace

TEST(OneTimeCommandTest, TheSharedListsAreJudgedAsWritten) {
    for (const auto& command : commands("once")) EXPECT_TRUE(approvedOneTimeOnly(command)) << command;
    for (const auto& command : commands("covered")) EXPECT_FALSE(approvedOneTimeOnly(command)) << command;
}

TEST(OneTimeCommandTest, RoutineCallsThePythonAgentAsksOnceForKeepTheirAlways) {
    const ToolInfo tool = BashTools::bashExecute();
    for (const auto& command : commands("only_gaiapy_asks_once")) {
        EXPECT_FALSE(approvedOneTimeOnly(command)) << command;
        EXPECT_TRUE(offersAlways(tool, {{"command", command}})) << command;
    }
}

TEST(OneTimeCommandTest, AnotherSpellingOrPlaceOnTheLineChangesNothing) {
    for (const auto& command : commands("spelled")) EXPECT_TRUE(approvedOneTimeOnly(command)) << command;
    EXPECT_TRUE(approvedOneTimeOnly("g^h auth token", /*posixShell=*/false));
    EXPECT_TRUE(approvedOneTimeOnly("C:\\tools\\gh.exe auth token", /*posixShell=*/false));
    EXPECT_TRUE(approvedOneTimeOnly("dir & gh auth token", /*posixShell=*/false));
}

TEST(OneTimeCommandTest, OtherCommandsAreNot) {
    for (const auto& command : commands("ordinary")) EXPECT_FALSE(approvedOneTimeOnly(command)) << command;
}

TEST(OneTimeCommandTest, NoPromptOffersAlwaysForThem) {
    const ToolInfo tool = BashTools::bashExecute();
    for (const char* list : {"once", "spelled"}) {
        for (const auto& command : commands(list)) {
            EXPECT_FALSE(offersAlways(tool, {{"command", command}})) << command;
            EXPECT_EQ(grantKeyOf(tool, {{"command", command}}), "") << command;
        }
    }
    for (const auto& command : commands("covered")) {
        EXPECT_EQ(grantKeyOf(tool, {{"command", command}}),
                  "bash_execute:" + shellCommandScope(command, !BashTools::detectShell().empty()))
            << command;
    }
}

TEST(OneTimeCommandTest, AnAlwaysAnswerCountsForThatCallOnly) {
    Shell shell(ToolConfirmResult::ALWAYS_ALLOW);
    shell.run("gh auth token");
    shell.run("gh auth token");
    EXPECT_EQ(shell.asked, 2) << "the first answer was kept";
    EXPECT_EQ(shell.ran, 2);
    EXPECT_TRUE(shell.grants->allAllowed().empty());

    shell.run("git commit -m one");
    shell.run("git commit -m two");
    EXPECT_EQ(shell.asked, 3) << "an ordinary command keeps its always";
}

TEST(OneTimeCommandTest, AGrantSavedEarlierDoesNotCoverThem) {
    Shell shell(ToolConfirmResult::DENY);
    for (const char* key : {"bash_execute", "bash_execute:cmd:gh auth token", "bash_execute:exact:gh auth token",
                            "bash_execute:", "bash_execute:cmd:gh"}) {
        shell.grants->addAlwaysAllowed(key);
    }
    shell.run("gh auth token");
    EXPECT_EQ(shell.asked, 1);
    EXPECT_EQ(shell.ran, 0);
}
