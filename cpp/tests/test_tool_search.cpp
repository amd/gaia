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

TEST(SearchToolsTest, OverflowConnectorToolsStaySearchableAndDoNotRejoinTheStartingList) {
    ToolRegistry r;
    r.registerTool(searchToolsTool(r, nullptr, nullptr));
    r.registerTool(callToolTool(r));
    for (const auto& name : {"alpha", "beta", "weather"}) {
        auto t = tool(std::string("mcp_city_") + name, "Lookup.");
        t.mcpServer = "city";
        t.mcpToolName = name;
        t.policy = ToolPolicy::ALLOW;
        if (t.name == "mcp_city_weather") t.parameters[0].schema = {{"enum", {std::string(9000, 'x')}}};
        r.registerTool(std::move(t));
    }
    EXPECT_EQ(r.limitMcpPrompt(8192), "city");
    EXPECT_TRUE(r.hasDeferredMcp());
    EXPECT_TRUE(r.isListed("mcp_city_alpha"));
    EXPECT_FALSE(r.isListed("mcp_city_weather"));
    const auto sent = r.buildOpenAiToolSchemas();
    const auto prose = r.formatForPrompt();
    EXPECT_EQ(r.formatForPrompt().find("mcp_city_weather"), std::string::npos);
    EXPECT_EQ(r.buildOpenAiToolSchemas().dump().find("mcp_city_weather"), std::string::npos);
    EXPECT_EQ(searchTools(r, {}, "weather")["tools"][0], "mcp_city_weather");
    const json called = r.executeTool("call_tool", {{"name", "mcp_city_weather"}, {"arguments", {{"target", "Paris"}}}});
    EXPECT_EQ(called, json::object()) << called;
    // Finding and running a deferred tool must leave the cached list unchanged.
    EXPECT_EQ(r.buildOpenAiToolSchemas(), sent);
    EXPECT_EQ(r.formatForPrompt(), prose);
    r.removeTool("search_tools");
    r.limitMcpPrompt(8192);
    EXPECT_TRUE(r.isListed("mcp_city_weather"));
    EXPECT_FALSE(r.hasDeferredMcp());
    EXPECT_TRUE(r.mcpPromptOverShare());
    EXPECT_NE(r.buildOpenAiToolSchemas().dump().find("mcp_city_weather"), std::string::npos);
    EXPECT_NE(r.formatForPrompt().find("mcp_city_weather"), std::string::npos);
    r.allowOnlyTools({"mcp_city_alpha"});
    r.limitMcpPrompt(8192);
    EXPECT_FALSE(r.mcpPromptOverShare());
    EXPECT_EQ(r.buildOpenAiToolSchemas().size(), 1u);
}

TEST(SearchToolsTest, AnExactShortConnectorNameBeatsOtherToolsFromTheSameServer) {
    ToolRegistry r;
    for (int i = 0; i < 12; ++i) {
        const auto code = "t" + std::to_string(i);
        auto t = tool("mcp_city_" + code, "Lookup.");
        t.mcpServer = "city";
        t.mcpToolName = code;
        t.listed = false;
        r.registerTool(std::move(t));
    }
    for (const auto* query : {"mcp_city_t9", "t9"}) {
        const auto found = searchTools(r, {}, query);
        ASSERT_FALSE(found["tools"].empty());
        EXPECT_EQ(found["tools"][0], "mcp_city_t9");
    }
}

TEST(SearchToolsTest, AnExactConnectorNameKeepsTheOpenSkillResult) {
    ToolRegistry r;
    r.registerTool(callToolTool(r));
    r.registerTool(tool("run_skill_tool", "Run an action from an open skill."));
    auto connector = tool("mcp_city_lookup", "Read city data.");
    connector.mcpServer = "city";
    connector.mcpToolName = "lookup";
    connector.listed = false;
    r.registerTool(std::move(connector));

    const json before = r.buildOpenAiToolSchemas();
    const auto found = searchTools(r, {}, "lookup", {tool("accounting/lookup", "Read a spreadsheet cell.")});
    EXPECT_EQ(found.at("tools"), json::array({"mcp_city_lookup", "accounting/lookup"}));
    EXPECT_NE(found.at("next_step").get<std::string>().find("run_skill_tool"), std::string::npos);
    EXPECT_EQ(r.buildOpenAiToolSchemas(), before);
}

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

TEST(SearchToolsTest, OnlySuggestACatalogSearchTheChatCanUse) {
    ToolRegistry r;
    r.registerTool(tool("search_skill_hub", "Search published skills."));
    const auto named = [&] { return searchTools(r, {}, "published").at("tools").size(); };
    bool compact = false;
    const auto testSearch = searchToolsTool(r, nullptr, nullptr, nullptr, [&] { return compact; });
    const auto guidance = [&] { return testSearch.callback({{"query", "juggle a zebra"}}).value("message", ""); };
    const auto suggested = [&] { return guidance().find("search_skill_hub") != std::string::npos; };
    bool allow = true;
    r.setSettingsCheck([&](const ToolInfo& t, const json&) -> std::optional<json> {
        if (!allow && t.name == "search_skill_hub") return json{{"status", "error"}};
        return std::nullopt;
    });
    EXPECT_NE(guidance().find("call search_skill_hub"), std::string::npos);
    EXPECT_EQ(named(), 1u);
    compact = true;
    EXPECT_FALSE(suggested());
    EXPECT_NE(guidance().find("Settings > Abilities > Skills > Add skills"), std::string::npos);
    compact = false;
    allow = false;
    EXPECT_FALSE(suggested());
    EXPECT_EQ(named(), 0u);
    allow = true;
    ASSERT_TRUE(r.setListed("search_skill_hub", false));
    EXPECT_FALSE(suggested()) << "no call_tool";
    r.registerTool(callToolTool(r));
    EXPECT_NE(guidance().find("call_tool with name search_skill_hub"), std::string::npos);
    EXPECT_EQ(guidance().find("call search_skill_hub"), std::string::npos);
    r.setSettingsCheck([](const ToolInfo& t, const json& args) -> std::optional<json> {
        if (t.name == "call_tool" && args.value("name", "") == "search_skill_hub") return json{{"status", "error"}};
        return std::nullopt;
    });
    EXPECT_FALSE(suggested());
    EXPECT_EQ(named(), 0u);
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
