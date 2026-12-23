// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <random>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/tool_search.h"
#include "support/mock_llm_server.h"

using namespace gaia;

namespace {

ToolInfo tool(const std::string& name, const std::string& description) {
    ToolInfo t;
    t.name = name;
    t.description = description;
    t.parameters = {{"target", ToolParamType::STRING, true, "What to act on"}};
    t.callback = [](const json&) { return json::object(); };
    return t;
}

ToolRegistry sampleRegistry() {
    ToolRegistry r;
    r.registerTool(tool("take_screenshot", "Capture the screen to an image file."));
    r.registerTool(tool("web_search", "Search the web and return result links."));
    r.registerTool(tool("file_read", "Read a file from disk."));
    return r;
}

}  // namespace

TEST(SearchToolsTest, FindsToolsByWhatTheUserWantsToDo) {
    ToolRegistry r = sampleRegistry();
    json out = searchTools(r, {}, "take screenshots of my screen");
    ASSERT_EQ(out["status"], "success");
    ASSERT_FALSE(out["tools"].empty());
    EXPECT_EQ(out["tools"][0], "take_screenshot");
    EXPECT_NE(out["docs"].get<std::string>().find("[Tool docs: take_screenshot]"), std::string::npos);
    EXPECT_NE(out["docs"].get<std::string>().find("- target (string, required): What to act on"), std::string::npos);
}

TEST(SearchToolsTest, SkillsComeBackWithTheirDescription) {
    ToolRegistry r = sampleRegistry();
    json out = searchTools(r, {{"inbox-triage", "Sort the mailbox into what needs a reply"}}, "triage my mailbox");
    ASSERT_EQ(out["skills"].size(), 1u);
    EXPECT_EQ(out["skills"][0]["name"], "inbox-triage");
    EXPECT_EQ(out["skills"][0]["description"], "Sort the mailbox into what needs a reply");
}

TEST(SearchToolsTest, NothingMatchingSaysSoAndASearchIsNotItsOwnHit) {
    ToolRegistry r = sampleRegistry();
    r.registerTool(searchToolsTool(r, nullptr, nullptr));
    json out = searchTools(r, {}, "juggle a zebra");
    EXPECT_EQ(out["status"], "success");
    EXPECT_TRUE(out["tools"].empty());
    EXPECT_NE(out["message"].get<std::string>().find("Nothing matches"), std::string::npos);
    // A search for a skill the user wants installed must not read as "no such skill exists".
    EXPECT_NE(out["message"].get<std::string>().find("Settings > Abilities > Skills > Add skills"), std::string::npos);
}

TEST(SearchToolsTest, AnEmptyQueryIsNotRun) {
    ToolRegistry r = sampleRegistry();
    json out = searchTools(r, {}, "   ");
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["executed"], false);
}

TEST(SearchToolsTest, AFourthSearchInOneTurnIsRefused) {
    ToolRegistry r = sampleRegistry();
    ToolInfo t = searchToolsTool(r, nullptr, [] { return kMaxToolSearches; });
    json out = t.callback(json{{"query", "screenshot"}});
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["executed"], false);
}

TEST(SearchToolsTest, AHeldBackToolIsFoundAndRunThroughCallTool) {
    ToolRegistry r = sampleRegistry();
    ASSERT_TRUE(r.setListed("take_screenshot", false));
    json out = searchTools(r, {}, "take screenshots of my screen");
    ASSERT_FALSE(out["tools"].empty());
    EXPECT_EQ(out["tools"][0], "take_screenshot");

    ToolInfo caller = callToolTool(r);
    json ran = caller.callback(json{{"name", "take_screenshot"}, {"arguments", {{"target", "screen"}}}});
    EXPECT_FALSE(ran.contains("error")) << ran.dump();
    // The sent list did not grow: call_tool is the route, not a re-listing.
    EXPECT_FALSE(r.isListed("take_screenshot"));
}

TEST(SearchToolsTest, StartingSetPicksLongNameMatchesFromTheFirstRequest) {
    ToolRegistry r = sampleRegistry();
    ASSERT_TRUE(r.setListed("take_screenshot", false));
    ASSERT_TRUE(r.setListed("web_search", false));
    const auto picked = startingToolSet(r, "take screenshots of my screen and search the web");
    EXPECT_EQ(picked, std::vector<std::string>({"take_screenshot", "web_search"}));
    EXPECT_TRUE(r.isListed("take_screenshot"));
    // A short or unrelated request picks nothing.
    ToolRegistry quiet = sampleRegistry();
    ASSERT_TRUE(quiet.setListed("take_screenshot", false));
    EXPECT_TRUE(startingToolSet(quiet, "hello there").empty());
}

TEST(SearchToolsTest, AnAllowListListsEveryToolItKeeps) {
    // Without search_tools in the list, a held-back allowed tool has no other way to be found.
    ToolRegistry r = sampleRegistry();
    r.registerTool(tool("get_system_info", "Report the PC's memory, CPU and GPU."));
    r.registerTool(searchToolsTool(r, nullptr, nullptr));
    ASSERT_TRUE(r.setListed("get_system_info", false));
    ASSERT_TRUE(r.setListed("take_screenshot", false));
    r.allowOnlyTools({"get_system_info", "web_search", "file_read"});
    const auto picked = startingToolSet(r, "How much memory does this PC have?");
    EXPECT_EQ(picked, std::vector<std::string>({"get_system_info"}));
    EXPECT_TRUE(r.isListed("get_system_info"));
    EXPECT_FALSE(r.hasTool("search_tools"));
    EXPECT_FALSE(r.hasTool("take_screenshot"));
}

TEST(SearchToolsTest, TheGaiaAgentOffersIt) {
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
    ASSERT_TRUE(agent.tools().hasTool("search_tools"));
    json out = agent.toolRegistry().executeTool("search_tools", json{{"query", "read a file"}});
    ASSERT_EQ(out["status"], "success");
    bool found = false;
    for (const auto& n : out["tools"]) found = found || n == "file_read";
    EXPECT_TRUE(found) << out.dump();
}
