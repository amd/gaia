// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/skill_tool_host.h"

using namespace gaia;

TEST(SkillToolHost, TheHostIsStartedAsAStdioMcpServerHeldToTheChatsFolders) {
    const json config = skillToolHostConfig("/opt/gaia/bin/gaia", "/home/u/.gaia/skills/rss-digest", {"/work/a", "/work/b c"});
    EXPECT_EQ(config["type"], "stdio");
    EXPECT_EQ(config["command"], "/opt/gaia/bin/gaia");
    EXPECT_EQ(config["args"], (json{"skill", "tool-host", "--skill-dir", "/home/u/.gaia/skills/rss-digest", "--allow-dir",
                                    "/work/a", "--allow-dir", "/work/b c"}));
    EXPECT_EQ(skillToolHostConfig("gaia", "/s", {})["args"], (json{"skill", "tool-host", "--skill-dir", "/s"}))
        << "no folder named: the host allows none";
    EXPECT_EQ(config["timeout"], kSkillToolCallSeconds) << "a tool may run a program for 15 minutes";
    EXPECT_EQ(skillToolHostConfig("gaia", "/s", {}, true)["args"],
              (json{"skill", "tool-host", "--skill-dir", "/s", "--private"}));
}

TEST(SkillToolHost, OnlyACommandThatAnswersTheProbeCounts) {
    EXPECT_TRUE(isSkillToolHostProbe("gaia-skill-tool-host\n"));
    EXPECT_FALSE(isSkillToolHostProbe("usage: gaia skill [-h] <subcommand>\n"));
    EXPECT_FALSE(isSkillToolHostProbe(""));
}

TEST(SkillToolHost, AServerNameThatKeepsItsToolsInsideAFunctionName) {
    EXPECT_EQ(skillToolHostServer("rss-digest"), "skill-rss-digest");
    EXPECT_EQ(skillToolHostToolName("rss-digest", "fetch_rss"), "mcp_skill-rss-digest_fetch_rss");
    EXPECT_EQ(skillToolHostLabel("mcp_skill-rss-digest_fetch_rss"), "Run fetch_rss from the rss-digest skill");
    EXPECT_EQ(skillToolHostLabel("mcp_github_create_issue"), "") << "a connector's tool is not a skill's";
    EXPECT_EQ(skillToolHostLabel("mcp_skill-broken"), "");
    EXPECT_EQ(skillToolHostLabel("bash_execute"), "");
}
