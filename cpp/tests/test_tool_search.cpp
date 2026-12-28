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
    r.registerTool(tool("search_skill_hub", "Search published skills."));
    out = searchTools(r, {}, "juggle a zebra");
    EXPECT_NE(out["message"].get<std::string>().find("search_skill_hub"), std::string::npos);
}

TEST(SearchToolsTest, AnEmptyQueryIsNotRun) {
    ToolRegistry r = sampleRegistry();
    json out = searchTools(r, {}, "   ");
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["executed"], false);
}

TEST(SearchToolsTest, AFourthSearchInOneTurnIsRefused) {
    ToolRegistry r = sampleRegistry();
    int searches = kMaxToolSearches - 1;
    std::vector<std::string> collected;
    ToolInfo t = searchToolsTool(
        r, nullptr, [&] { return searches; }, nullptr,
        [&](const std::string& query) {
            collected.push_back(query);
            return "Still starting: tracker";
        });
    const json last = t.callback(json{{"query", "screenshot"}});
    EXPECT_EQ(last["mcp_servers"], "Still starting: tracker");
    ++searches;
    const json out = t.callback(json{{"query", "tracker"}});
    EXPECT_EQ(out["status"], "error");
    EXPECT_EQ(out["executed"], false);
    EXPECT_FALSE(out.contains("mcp_servers"));
    EXPECT_EQ(collected, std::vector<std::string>{"screenshot"});
}

TEST(SearchToolsTest, SearchReturnsBothOpenSkillToolsAndConnectorStatus) {
    ToolRegistry r = sampleRegistry();
    r.registerTool(tool("run_skill_tool", "Run an action from an open skill."));
    const json before = r.buildOpenAiToolSchemas();
    ToolInfo search = searchToolsTool(
        r, nullptr, nullptr,
        [] { return std::vector<ToolInfo>{tool("office/check_book", "Recalculate workbook totals.")}; },
        [](const std::string&) { return "Still starting: tracker"; });
    const json found = search.callback(json{{"query", "recalculate workbook"}});

    EXPECT_EQ(found.at("tools"), json::array({"office/check_book"}));
    EXPECT_NE(found.at("next_step").get<std::string>().find("run_skill_tool"), std::string::npos);
    EXPECT_EQ(found.at("mcp_servers"), "Still starting: tracker");
    EXPECT_EQ(r.buildOpenAiToolSchemas(), before);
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

TEST(SearchToolsTest, ARequestPicksTheToolsWhoseNamesItUses) {
    const std::vector<std::string> heldBack = {"file_read", "take_screenshot", "web_search"};
    EXPECT_EQ(toolsForRequest(heldBack, "take screenshots of my screen and search the web"),
              std::vector<std::string>({"take_screenshot", "web_search"}));
    EXPECT_TRUE(toolsForRequest(heldBack, "hello there").empty());
    const std::vector<std::string> files = {"list_files", "get_generation_history"};
    EXPECT_TRUE(toolsForRequest(files, "He loves his garden").empty());
    EXPECT_EQ(toolsForRequest(files, "list his files"), std::vector<std::string>{"list_files"});
}

TEST(SearchToolsTest, AToolHintIsItsSignatureAndOneSentence) {
    ToolInfo t = tool("read_page", "Read a page, e.g. a report.pdf. Costs a request.\nMore.");
    t.parameters.push_back({"pages", ToolParamType::ARRAY, false, "Which pages"});
    EXPECT_EQ(toolHintLine(t), "- read_page(target: string, pages?: array): Read a page, e.g. a report.pdf.");
    t.description = std::string(100, 'a') + " " + std::string(100, 'b');
    EXPECT_EQ(toolHintLine(t), "- read_page(target: string, pages?: array): " + std::string(100, 'a') + "...");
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

TEST(SearchToolsTest, CallToolRefusesReservedArgumentsForAConnectorTool) {
    ToolRegistry r;
    int cards = 0, calls = 0;
    ToolInfo connector = tool("mcp_notes_send", "Send a note.");
    connector.mcpServer = "notes";
    connector.policy = ToolPolicy::CONFIRM;
    connector.listed = false;
    connector.callback = [&](const json&) {
        ++calls;
        return json{{"status", "success"}};
    };
    r.registerTool(connector);
    r.registerTool(callToolTool(r));
    r.setConfirmCallback([&](const std::string&, const json&) {
        ++cards;
        return ToolConfirmResult::ALLOW_ONCE;
    });

    for (const json& value : std::vector<json>{json("note"), json(7)}) {
        json inner = {{"target", "team"}};
        inner["_risk_note"] = value;
        const json out = r.executeTool("call_tool", json{{"name", "mcp_notes_send"}, {"arguments", inner}});
        EXPECT_EQ(out.value("status", ""), "error");
        EXPECT_NE(out.value("error", "").find("_risk_note"), std::string::npos);
    }
    EXPECT_EQ(cards, 0);
    EXPECT_EQ(calls, 0);

    r.executeTool("call_tool", json{{"name", "mcp_notes_send"}, {"arguments", {{"target", "team"}}}});
    EXPECT_EQ(cards, 1);
    EXPECT_EQ(calls, 1);
}

TEST(SearchToolsTest, CallToolRefusesReservedArgumentsForAHeldBackBuiltInTool) {
    ToolRegistry r;
    int cards = 0, calls = 0;
    ToolInfo hidden = tool("take_screenshot", "Capture the screen to an image file.");
    hidden.policy = ToolPolicy::CONFIRM;
    hidden.listed = false;
    hidden.callback = [&](const json&) {
        ++calls;
        return json{{"status", "success"}};
    };
    r.registerTool(hidden);
    r.registerTool(callToolTool(r));
    r.setConfirmCallback([&](const std::string&, const json&) {
        ++cards;
        return ToolConfirmResult::ALLOW_ONCE;
    });

    const json inner = {{"target", "screen"}, {"_risk_note", "note"}};
    const json out = r.executeTool("call_tool", json{{"name", "take_screenshot"}, {"arguments", inner}});
    EXPECT_EQ(out.value("status", ""), "error");
    EXPECT_NE(out.value("error", "").find("_risk_note"), std::string::npos);
    EXPECT_EQ(cards, 0);
    EXPECT_EQ(calls, 0);

    r.executeTool("call_tool", json{{"name", "take_screenshot"}, {"arguments", {{"target", "screen"}}}});
    EXPECT_EQ(cards, 1);
    EXPECT_EQ(calls, 1);
}
