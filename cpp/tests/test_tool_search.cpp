// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/tool_search.h"
#include "support/env.h"
#include "support/mock_llm_server.h"

using namespace gaia;
namespace fs = std::filesystem;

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

TEST(SearchToolsTest, AnOnDemandToolIsListedOnlyOnceASearchFindsIt) {
    ToolRegistry r = sampleRegistry();
    ToolInfo rare = tool("sleep", "Wait before continuing until a rate limit resets.");
    rare.onDemand = true;
    r.registerTool(rare);
    int rebuilt = 0;
    r.registerTool(searchToolsTool(r, nullptr, nullptr, [&rebuilt] { ++rebuilt; }));

    EXPECT_EQ(r.formatForPrompt().find("- sleep("), std::string::npos);
    EXPECT_FALSE(r.isListed("sleep"));
    EXPECT_TRUE(r.isEnabled("sleep")) << "callable from the start";

    json miss = r.executeTool("search_tools", json{{"query", "read a file"}});
    ASSERT_EQ(miss["status"], "success");
    EXPECT_FALSE(r.isListed("sleep")) << "a search that did not find it leaves it hidden";
    EXPECT_EQ(rebuilt, 0);

    json hit = r.executeTool("search_tools", json{{"query", "wait for the rate limit"}});
    ASSERT_EQ(hit["status"], "success");
    EXPECT_EQ(hit["tools"][0], "sleep");
    EXPECT_TRUE(r.isListed("sleep"));
    EXPECT_NE(r.formatForPrompt().find("- sleep("), std::string::npos);
    EXPECT_EQ(rebuilt, 1);

    (void)r.executeTool("search_tools", json{{"query", "wait for the rate limit"}});
    EXPECT_EQ(rebuilt, 1) << "already listed: nothing to rebuild";
}

// Listing a tool changes the prompt, so only the hits whose docs the model was shown are listed.
TEST(SearchToolsTest, OnlyTheHitsShownWithTheirDocsAreListed) {
    ToolRegistry r = sampleRegistry();
    for (const char* name : {"zebra_one", "zebra_two", "zebra_three", "zebra_four"}) {
        ToolInfo rare = tool(name, "Zebra crossing helper.");
        rare.onDemand = true;
        r.registerTool(rare);
    }
    r.registerTool(searchToolsTool(r, nullptr, nullptr, nullptr));
    json hit = r.executeTool("search_tools", json{{"query", "zebra crossing"}});
    ASSERT_EQ(hit["status"], "success");
    ASSERT_GE(hit["tools"].size(), 3u) << hit.dump();
    int listed = 0;
    for (const char* name : {"zebra_one", "zebra_two", "zebra_three", "zebra_four"}) listed += r.isListed(name) ? 1 : 0;
    EXPECT_EQ(listed, 2) << "the weaker hits stay callable but unlisted";
}

// capture_skill is on demand, so it must come back, with its docs, for the words a person or
// model uses to add a skill: every skill tool shares "skill", so the rest of the words decide.
TEST(SearchToolsTest, AddingASkillFindsCaptureSkillWithItsDocs) {
    testsupport::EnvGuard hostPython("GAIA_TOOLHOST_PYTHON");
    hostPython.set("python3");
    testsupport::EnvGuard gaiaHome("GAIA_HOME");
    const fs::path home = fs::temp_directory_path() / ("gaia-search-capture-" + std::to_string(std::random_device{}()));
    gaiaHome.set(home.u8string());
    fs::create_directories(home / "skills" / "standup-notes");
    std::ofstream(home / "skills" / "standup-notes" / "SKILL.md")
        << "---\nname: standup-notes\ndescription: Turn standup notes into Yesterday, Today and Blockers.\n---\n\nBody\n";
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Gemma-4-E4B-it-GGUF";
    c.silentMode = true;
    GaiaAgent::Options o;
    o.webTools = false;
    o.memoryPath = ":memory:";
    {
        GaiaAgent agent(c, o);
        ASSERT_TRUE(agent.tools().hasTool("capture_skill"));
        for (const char* query : {"add install new skill into GAIA skills folder",
                                  "create a new skill, add a skill to the skills folder",
                                  "add a skill from pasted text or a file", "save this as a new skill",
                                  "add this skill from a link"}) {
            const json out = agent.toolRegistry().executeTool("search_tools", json{{"query", query}});
            ASSERT_EQ(out.value("status", ""), "success") << out.dump();
            const json& hits = out["tools"];
            const bool shown = (hits.size() > 0 && hits[0] == "capture_skill") || (hits.size() > 1 && hits[1] == "capture_skill");
            EXPECT_TRUE(shown) << query << ": " << hits.dump();
        }
        // The model lists skills before adding one, so the list says how.
        const json listed = agent.toolRegistry().executeTool("list_skills", json::object());
        ASSERT_EQ(listed.value("status", ""), "success") << listed.dump();
        EXPECT_NE(listed.value("to_add", "").find("capture_skill"), std::string::npos) << listed.dump();
        // A request for the hub still finds the hub's own tools first.
        for (const char* query : {"install a skill from the GAIA skill hub", "search the skill hub"}) {
            const json out = agent.toolRegistry().executeTool("search_tools", json{{"query", query}});
            ASSERT_FALSE(out["tools"].empty()) << query;
            EXPECT_NE(out["tools"][0], "capture_skill") << query << ": " << out["tools"].dump();
        }
    }
    std::error_code ec;
    fs::remove_all(home, ec);
}
