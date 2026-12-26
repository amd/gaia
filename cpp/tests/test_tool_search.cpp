// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>

#include "../agents/gaiacpp/gaia_agent.h"
#include "../agents/gaiacpp/tool_search.h"
#include "settings.h"
#include "support/env.h"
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

TEST(SearchToolsTest, ProjectionRanksRelevantToolsAndRespectsDisabledTools) {
    auto r = sampleRegistry();
    r.registerTool(tool("call_tool", "Run a held-back tool"));
    r.registerTool(tool("search_tools", "Discover tools"));
    r.registerTool(tool("blocked_capture", "Capture the screen"));
    r.setEnabled("blocked_capture", false);
    for (int i = 0; i < 12; ++i) r.registerTool(tool("device_" + std::to_string(i), "Capture"));
    auto selection = selectTurnTools(r, "Capture a screenshot");
    selection.insert("blocked_capture");  // A stale selection cannot re-enable a tool.
    const auto schemas = r.buildOpenAiToolSchemas(&selection);
    EXPECT_EQ(schemas.size(), 9u);  // Four core tools and five ranked matches.
    EXPECT_NE(schemas.dump().find("take_screenshot"), std::string::npos);
    EXPECT_NE(schemas.dump().find("call_tool"), std::string::npos);
    EXPECT_EQ(schemas.dump().find("blocked_capture"), std::string::npos);
    EXPECT_EQ(r.buildOpenAiToolSchemas().size(), 17u);
}

TEST(SearchToolsTest, ConfiguredConnectorsDoNotCompeteForRankedSlots) {
    auto r = sampleRegistry();
    r.registerTool(tool("call_tool", "Run a held-back tool"));
    for (int i = 0; i < 8; ++i) r.registerTool(tool("mcp_calendar_" + std::to_string(i), "Meeting"));
    r.setEnabled("mcp_calendar_7", false);
    r.setListed("mcp_calendar_6", false);
    const auto selected = selectTurnTools(r, "Capture a screenshot");
    EXPECT_TRUE(selected.count("take_screenshot"));
    EXPECT_TRUE(selected.count("call_tool"));
    for (int i = 0; i < 6; ++i) EXPECT_TRUE(selected.count("mcp_calendar_" + std::to_string(i)));
    EXPECT_FALSE(selected.count("mcp_calendar_6"));
    EXPECT_FALSE(selected.count("mcp_calendar_7"));
    const auto later = selectTurnTools(r, "Thanks", true);
    EXPECT_TRUE(later.count("mcp_calendar_5"));
}

TEST(SearchToolsTest, FollowUpsRequireStrongMatchesOrNamedTools) {
    auto r = sampleRegistry();
    r.registerTool(tool("zebra_inventory", "Count animals at the zoo"));
    const std::string recall = "How many invoices did you count for Spain?";
    EXPECT_TRUE(selectTurnTools(r, recall).count("zebra_inventory"));
    EXPECT_FALSE(selectTurnTools(r, recall, true).count("zebra_inventory"));
    EXPECT_FALSE(selectTurnTools(r, "Count animals", true).count("zebra_inventory"));
    EXPECT_TRUE(selectTurnTools(r, "Check zebra inventory", true).count("zebra_inventory"));
    EXPECT_TRUE(selectTurnTools(r, "Count animals in inventory", true).count("zebra_inventory"));
    r.registerTool(tool("archive", "Pack files"));
    EXPECT_TRUE(selectTurnTools(r, "Archive this", true).count("archive"));
    const auto hits = searchTools(r, {}, "count");
    EXPECT_NE(hits.at("tools").dump().find("zebra_inventory"), std::string::npos);
}

TEST(SearchToolsTest, DeferredNativeHitStillRequiresApprovalAndEnabledState) {
    ToolRegistry r;
    int approvals = 0, calls = 0;
    auto guarded = tool("guarded", "Ask first");
    guarded.policy = ToolPolicy::CONFIRM;
    guarded.callback = [&](const json&) { ++calls; return json::object(); };
    r.registerTool(guarded);
    r.setConfirmCallback([&](const std::string& name, const json&) {
        EXPECT_EQ(name, "guarded");
        ++approvals;
        return ToolConfirmResult::DENY;
    });
    const std::set<std::string> deferred{"guarded"};
    const auto wrapper = callToolTool(r, &deferred);
    const json args = {{"name", "guarded"}, {"arguments", {{"target", "west"}}}};
    wrapper.callback(args);
    EXPECT_EQ(approvals, 1);
    r.setEnabled("guarded", false);
    wrapper.callback(args);
    EXPECT_EQ(approvals, 1);
    EXPECT_EQ(calls, 0);
}

TEST(SearchToolsTest, LocalDiscoveryKeepsSchemasStableAndDispatchesOnlyThisTurnsHits) {
    testsupport::EnvGuard mode(settingName(Setting::DynamicTools));
    mode.set("yes");
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "Qwen4-35B-A3B-GGUF";
    c.nativeToolCalls = NativeToolCalls::Always;
    c.streaming = false;
    c.silentMode = true;
    c.llmRetries = 0;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.memoryPath = ":memory:";
    GaiaAgent agent(c, o);
    int calls = 0;
    auto rare = tool("zebra_inventory", "Count zebras");
    rare.policy = ToolPolicy::ALLOW;
    rare.callback = [&](const json& args) {
        ++calls;
        EXPECT_EQ(args.at("target"), "west");
        return json{{"inventory_marker", 17}};
    };
    agent.toolRegistry().registerTool(rare);
    const std::string call = R"({"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":null,"tool_calls":[{"id":"c","type":"function","function":{"name":"call_tool","arguments":"{\"name\":\"zebra_inventory\",\"arguments\":{\"target\":\"west\"}}"}}]}}]})";
    const std::string done = R"({"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Done."}}]})";
    mock.pushResponse(R"({"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":null,"tool_calls":[{"id":"s","type":"function","function":{"name":"search_tools","arguments":"{\"query\":\"zebra_inventory\"}"}}]}}]})");
    mock.pushResponse(call);
    mock.pushResponse(done);
    agent.processQuery("Hello");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 3u);
    const auto schemas = [&](size_t i) { return json::parse(bodies[i]).at("tools"); };
    EXPECT_EQ(schemas(0).dump().find("zebra_inventory"), std::string::npos);
    EXPECT_EQ(schemas(0), schemas(1));
    EXPECT_EQ(schemas(1), schemas(2));
    EXPECT_NE(bodies[1].find("via_call_tool"), std::string::npos);
    EXPECT_NE(bodies[2].find("inventory_marker"), std::string::npos);
    EXPECT_EQ(calls, 1);
    mock.pushResponse(call);
    mock.pushResponse(done);
    agent.processQuery("Again");
    EXPECT_EQ(calls, 1);
}

TEST(SearchToolsTest, WithoutCallToolNativeSearchAddsSchemaAndRefitsHistory) {
    testsupport::EnvGuard mode(settingName(Setting::DynamicTools));
    mode.set("yes");
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "mock-model";
    c.nativeToolCalls = NativeToolCalls::Always;
    c.streaming = false;
    c.silentMode = true;
    c.llmRetries = 0;
    c.historyCompaction = true;
    c.contextSize = 32768;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.memoryPath = ":memory:";
    GaiaAgent agent(c, o);
    auto rare = tool("zebra_inventory", "Count zebras");
    agent.toolRegistry().setEnabled("call_tool", false);
    // Large schema, small search result. Older history fits only before discovery.
    rare.parameters.front().schema = {{"type", "string"}, {"enum", json::array({std::string(140000, 'z')})}};
    Message prior, reply;
    prior.role = MessageRole::USER;
    prior.content = "prior_history_marker" + std::string(8000, 'q');
    reply.role = MessageRole::ASSISTANT;
    reply.content = "Understood.";
    agent.setHistory({prior, reply});
    agent.toolRegistry().registerTool(rare);
    mock.pushResponse(R"({"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":null,"tool_calls":[{"id":"s","type":"function","function":{"name":"search_tools","arguments":"{\"query\":\"zebra_inventory\"}"}}]}}]})");
    const std::string done = R"({"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Done."}}],"usage":{"prompt_tokens":6000,"completion_tokens":2}})";
    mock.pushResponse(done);
    agent.processQuery("Hello");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 2u);
    const auto schemas = [&](size_t i) { return json::parse(bodies[i]).at("tools").dump(); };
    EXPECT_NE(schemas(0).find("search_tools"), std::string::npos);
    EXPECT_EQ(bodies[0].find("zebra_inventory"), std::string::npos);
    EXPECT_NE(schemas(1).find("zebra_inventory"), std::string::npos);
    EXPECT_EQ(schemas(0).find(R"("name":"call_tool")"), std::string::npos);
    EXPECT_EQ(schemas(1).find(R"("name":"call_tool")"), std::string::npos);
    EXPECT_EQ(bodies[1].find("through call_tool"), std::string::npos);
    EXPECT_NE(bodies[0].find("prior_history_marker"), std::string::npos);
    EXPECT_EQ(bodies[1].find("prior_history_marker"), std::string::npos);

    testsupport::ScopedHome home;
    testsupport::EnvGuard file("GAIA_CONFIG_FILE");
    const auto path = home.path() / "config.json";
    file.set(path.u8string());
    std::ofstream(path) << R"({"dynamic_tools":false})";
    mode.clear();
    GaiaAgent full(c, o);
    full.toolRegistry().registerTool(rare);
    mock.pushResponse(done);
    full.processQuery("Hello");
    const auto fullBody = json::parse(mock.receivedBodies().back());
    EXPECT_NE(fullBody.at("tools").dump().find("zebra_inventory"), std::string::npos);

    std::ofstream(path) << R"({"dynamic_tools":null})";
    EXPECT_THROW(GaiaAgent(c, o), std::invalid_argument);
    mode.set("off");
    EXPECT_NO_THROW(GaiaAgent(c, o));  // Explicit override takes precedence over the saved setting.
}

// The tools lead the prompt: a list that changed every turn would have the whole chat read again.
TEST(SearchToolsTest, HostedSearchKeepsFoundToolForTheChatAndANewChatStartsShort) {
    testsupport::EnvGuard mode(settingName(Setting::DynamicTools));
    mode.set("1");
    bench::MockLlmServer mock;
    AgentConfig c;
    c.baseUrl = mock.baseUrl();
    c.modelId = "fireworks.mock-model";
    c.nativeToolCalls = NativeToolCalls::Always;
    c.streaming = false;
    c.silentMode = true;
    c.llmRetries = 0;
    GaiaAgent::Options o;
    o.skills = false;
    o.webTools = false;
    o.memoryPath = ":memory:";
    GaiaAgent agent(c, o);
    agent.toolRegistry().registerTool(tool("zebra_inventory", "Count zebras"));
    mock.pushResponse(R"({"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":null,"tool_calls":[{"id":"s","type":"function","function":{"name":"search_tools","arguments":"{\"query\":\"zebra_inventory\"}"}}]}}]})");
    mock.pushResponses(R"({"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Done."}}]})", 3);
    agent.processQuery("Hello");
    agent.processQuery("Thanks");
    agent.clearHistory();
    agent.processQuery("Hello");
    const auto bodies = mock.receivedBodies();
    ASSERT_EQ(bodies.size(), 4u);
    const auto schemas = [&](size_t i) { return json::parse(bodies[i]).at("tools").dump(); };
    EXPECT_EQ(schemas(0).find("zebra_inventory"), std::string::npos);
    EXPECT_NE(schemas(1).find("zebra_inventory"), std::string::npos);
    EXPECT_NE(schemas(2).find("zebra_inventory"), std::string::npos);
    EXPECT_EQ(schemas(3).find("zebra_inventory"), std::string::npos);
}
