// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>

#include "../agents/gaiacpp/app_help.h"
#include "../agents/gaiacpp/gaia_agent.h"
#include "support/mock_llm_server.h"

using namespace gaia;

TEST(AppHelpTest, AnswersEveryCaseAsThePythonToolDoes) {
    // Written from this checkout's guides just before the test, so they can't be out of date.
    const char* path = std::getenv("GAIA_APP_HELP_CASES");
    if (!path) {
        GTEST_SKIP() << "Run python util/build_app_help.py --cases <file>, then set GAIA_APP_HELP_CASES to that file.";
    }
    std::ifstream in(std::filesystem::path(path), std::ios::binary);
    ASSERT_TRUE(in) << "GAIA_APP_HELP_CASES names no readable file: " << path;
    const json all = json::parse(in)["cases"];
    ASSERT_TRUE(all.is_array() && !all.empty()) << path;
    for (const auto& c : all) {
        // Matching byte counts can hide different instructions.
        const json got = appHelp(c["topic"], c["surface"].get<std::string>());
        EXPECT_EQ(got, c["result"]) << c["surface"] << " / " << c["topic"] << "\ngaiacpp:\n"
                                    << got.dump(2) << "\nPython:\n"
                                    << c["result"].dump(2);
    }
}

TEST(AppHelpTest, TheAgentUiGetsAControlAndAnswersFromItsOwnGuide) {
    json out = appHelp("turn on dark mode", "agent_ui");
    ASSERT_EQ(out["status"], "success");
    ASSERT_FALSE(out["sections"].empty());
    for (const auto& s : out["sections"]) EXPECT_EQ(s["app"], "GAIA desktop app");
    EXPECT_EQ(out["app_card"]["kind"], "app_help");
    EXPECT_EQ(out["app_card"]["items"][0], (json{{"setting", "appearance"}}));
    EXPECT_NE(out["note"].get<std::string>().find("a control for \"Appearance\" (Light, Dark, Match system)"),
              std::string::npos)
        << out["note"];
}

TEST(AppHelpTest, CommandConfirmationFindsThePermissionGuideWithoutChangingTheMode) {
    for (const auto* topic : {"disable command confirmation", "stop asking before running commands"}) {
        const auto out = appHelp(topic, "agent_ui");
        EXPECT_EQ(out.at("app_card").at("items").at(0), (json{{"open", "settings.permissions.full_access"}}));
        EXPECT_NE(out.at("sections").dump().find("Full access"), std::string::npos) << topic;
    }
}

TEST(AppHelpTest, OnlyTheAgentUiGetsACard) {
    for (const std::string surface : {"tui", "cli", ""}) {
        json out = appHelp("turn on dark mode", surface);
        ASSERT_EQ(out["status"], "success") << surface;
        EXPECT_FALSE(out.contains("app_card")) << surface;
        EXPECT_NE(out["note"].get<std::string>().find("You cannot change app settings"), std::string::npos)
            << surface;
    }
    for (const auto& s : appHelp("reopen a session", "tui")["sections"]) EXPECT_EQ(s["app"], "GAIA terminal app");
}

TEST(AppHelpTest, ExternalClientsCanFindAppearanceWithoutGettingAControl) {
    for (const char* topic : {"turn on dark mode", "change the desktop theme", "turn on dark mode in Agent UI"}) {
        const auto out = appHelp(topic, "cli");
        ASSERT_FALSE(out.at("sections").empty()) << topic;
        const auto& first = out.at("sections").at(0);
        EXPECT_EQ(first.at("app"), "GAIA desktop app") << topic;
        EXPECT_NE(first.at("text").get<std::string>().find("Appearance"), std::string::npos) << topic;
        EXPECT_FALSE(out.contains("app_card"));
    }
    const auto terminal = appHelp("dark mode in the terminal", "cli");
    EXPECT_EQ(terminal.at("sections").at(0).at("app"), "GAIA terminal app");
}

TEST(AppHelpTest, NoMatchSaysSoAndPointsAtTheGuide) {
    json ui = appHelp("  xyzzy frobnicate ", "agent_ui");
    EXPECT_EQ(ui["status"], "success");
    EXPECT_TRUE(ui["sections"].empty());
    EXPECT_FALSE(ui.contains("app_card"));
    const std::string note = ui["note"].get<std::string>();
    EXPECT_NE(note.find("No guide section matches 'xyzzy frobnicate'"), std::string::npos) << note;
    EXPECT_NE(note.find("https://amd-gaia.ai/docs/guides/agent-ui"), std::string::npos) << note;
    EXPECT_NE(note.find("Do not guess"), std::string::npos) << note;
    const std::string tui = appHelp("xyzzy frobnicate", "tui")["note"].get<std::string>();
    EXPECT_NE(tui.find("https://amd-gaia.ai/docs/guides/tui"), std::string::npos) << tui;
    const std::string quoted = appHelp("what's xyzzy", "tui")["note"].get<std::string>();
    EXPECT_NE(quoted.find("\"what's xyzzy\""), std::string::npos) << "quoted as Python quotes it: " << quoted;
}

TEST(AppHelpTest, AnEmptyOrMissingTopicIsAnError) {
    for (const json& topic : {json(""), json("   "), json(), json(7), json::array()}) {
        json out = appHelp(topic, "agent_ui");
        EXPECT_EQ(out["status"], "error") << topic.dump();
        EXPECT_NE(out["error"].get<std::string>().find("topic=\"turn on dark mode\""), std::string::npos);
        EXPECT_FALSE(out.contains("sections"));
    }
    EXPECT_NE(appHelp(json(), "")["error"].get<std::string>().find("got None"), std::string::npos);
    EXPECT_NE(appHelp(json(""), "")["error"].get<std::string>().find("got ''"), std::string::npos);
}

TEST(AppHelpTest, TheGaiaAgentOffersItWithoutAskingAndTellsTheModelToUseIt) {
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.memoryPath = ":memory:";
    GaiaAgent agent(c, o);
    ASSERT_TRUE(agent.tools().hasTool("app_help"));
    EXPECT_EQ(agent.tools().findTool("app_help")->policy, ToolPolicy::ALLOW);
    mock.pushResponse(R"({"choices":[{"message":{"content":"Hi."}}]})");
    agent.processQuery("Hello");  // the tool list is fitted to the model when a turn starts
    EXPECT_NE(agent.systemPrompt().find("app_help {\"topic\"}"), std::string::npos) << "the short prompt";
    c.promptSize = "full";
    EXPECT_NE(GaiaAgent(c, o).systemPrompt().find("call app_help first"), std::string::npos);

    json neither = agent.toolRegistry().executeTool("app_help", json{{"topic", "turn on dark mode"}});
    EXPECT_EQ(neither["status"], "success");
    EXPECT_FALSE(neither.contains("app_card")) << "no app named, so no card";

    agent.setAppSurface("agent_ui");
    json ui = agent.toolRegistry().executeTool("app_help", json{{"topic", "turn on dark mode"}});
    EXPECT_EQ(ui["app_card"]["items"][0], (json{{"setting", "appearance"}})) << ui.dump();

    agent.setAppSurface("tui");
    json tui = agent.toolRegistry().executeTool("app_help", json{{"topic", "reopen a session"}});
    EXPECT_FALSE(tui.contains("app_card"));
    ASSERT_FALSE(tui["sections"].empty());
    EXPECT_EQ(tui["sections"][0]["app"], "GAIA terminal app");
}
