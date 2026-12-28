// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The share of the prompt the user's MCP servers get, and what happens to a tool past it.

#include "../agents/gaiacpp/gaia_agent.h"
#include "support/mock_llm_server.h"
#include "support/mock_mcp_tools_server.h"
#include "support/recording_console.h"
#include "support/unique_temp.h"

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <vector>

using namespace gaia;
namespace fs = std::filesystem;

namespace {

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

json tool(const std::string& name, const std::string& description = "A tool") {
    return {{"name", name}, {"description", description}, {"inputSchema", {{"type", "object"}}}};
}

json manyTools(int count, const std::string& prefix, size_t descriptionChars = 40) {
    json tools = json::array();
    for (int i = 0; i < count; ++i) tools.push_back(tool(prefix + std::to_string(1000 + i), std::string(descriptionChars, 'd')));
    return tools;
}

struct Warnings : SilentConsole {
    std::vector<std::string> said;
    std::vector<std::string> keys;
    void printWarning(const std::string& m) override { said.push_back(m); }
    void printKeyedWarning(const std::string& m, const std::string& key, const json&) override {
        said.push_back(m);
        keys.push_back(key);
    }
};

class ConnectorBudgetTest : public ::testing::TestWithParam<bool> {
protected:
    ConnectorBudgetTest() : dir_(fs::temp_directory_path() / testsupport::perProcess("gaia-connector-budget")) {
        fs::remove_all(dir_);
        fs::create_directories(dir_);
    }
    ~ConnectorBudgetTest() override {
        agent_.reset();
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }

    bench::MockMcpToolsServer& server(const std::string& name, json tools, json extra = json::object()) {
        auto& made = mcp_[name] = std::make_unique<bench::MockMcpToolsServer>(std::vector<std::string>{});
        made->setToolList(std::move(tools));
        servers_[name] = made->config(std::move(extra));
        return *made;
    }
    GaiaAgent& start(int window = 32768) {
        std::ofstream(dir_ / "mcp_servers.json") << json{{"mcpServers", servers_}}.dump();
        AgentConfig c;
        c.baseUrl = mock_.baseUrl();
        c.modelId = "Gemma-4-E4B-it-GGUF";
        c.silentMode = true;
        c.streaming = false;
        c.maxSteps = 6;
        c.contextSize = window;
        c.nativeToolCalls = GetParam() ? NativeToolCalls::Always : NativeToolCalls::Never;
        GaiaAgent::Options o;
        o.skills = false;
        o.webTools = false;
        o.workspaceRoots = {dir_.u8string()};
        o.memoryPath = ":memory:";
        agent_ = std::make_unique<GaiaAgent>(c, o);
        auto console = std::make_unique<Warnings>();
        warnings_ = console.get();
        agent_->setOutputHandler(std::move(console));
        notice_ = agent_->connectUserMcpServers((dir_ / "mcp_servers.json").u8string(), (dir_ / "none.json").u8string());
        return *agent_;
    }
    // What the next request sends before the conversation.
    std::string sentStart() {
        mock_.pushResponse(answer("ok"));
        agent_->processQuery("hi");
        const json sent = json::parse(mock_.receivedBodies().back());
        return sent["messages"][0].dump() + sent.value("tools", json::array()).dump();
    }
    size_t listed(const std::string& server) const {
        size_t n = 0;
        for (const auto& [name, t] : agent_->tools().allTools()) n += t.mcpServer == server && t.listed;
        return n;
    }

    fs::path dir_;
    bench::MockLlmServer mock_;
    std::map<std::string, std::unique_ptr<bench::MockMcpToolsServer>> mcp_;
    json servers_ = json::object();
    std::unique_ptr<GaiaAgent> agent_;
    Warnings* warnings_ = nullptr;
    std::string notice_;
};

INSTANTIATE_TEST_SUITE_P(TextAndNative, ConnectorBudgetTest, ::testing::Bool());

}  // namespace

TEST_P(ConnectorBudgetTest, ThousandsOfToolsTakeAFixedShare) {
    start();
    const size_t none = sentStart().size();
    server("big", manyTools(3000, "forecast"));
    server("small", json::array({tool("status")}));
    start();
    const std::string sent = sentStart();
    EXPECT_LT(sent.size(), none + 20000);
    EXPECT_NE(sent.find("mcp_small_status"), std::string::npos) << "one large server doesn't push out a small one";
    EXPECT_GT(listed("big"), 10u) << "the share is used";
    EXPECT_NE(sent.find("more tools than your list shows: big."), std::string::npos);
    EXPECT_EQ(sentStart(), sent) << "the same on every message";
    // Naming an action must not add over-budget connector entries as request hints.
    mock_.pushResponse(answer("ok"));
    agent_->processQuery("Show a forecast");
    const json request = json::parse(mock_.receivedBodies().back());
    EXPECT_EQ(request["messages"].back().dump().find("- mcp_big_forecast"), std::string::npos);
    EXPECT_EQ(request["messages"][0].dump() + request.value("tools", json::array()).dump(), sent);
}

TEST_P(ConnectorBudgetTest, ARunawayDescriptionIsShortened) {
    start();
    const size_t none = sentStart().size();
    server("wordy", json::array({tool("talk", "Talks about things. " + std::string(3000000, 'd'))}));
    start();
    const std::string sent = sentStart();
    EXPECT_LT(sent.size(), none + 9000);
    EXPECT_NE(sent.find("Talks about things."), std::string::npos);
}

TEST_P(ConnectorBudgetTest, ToolsThatFitAreSentAsTheServerWroteThem) {
    const std::string text = "Reads one page. " + std::string(600, 'x') + " The end.";
    server("docs", json::array({tool("read", text)}));
    start();
    EXPECT_NE(sentStart().find(text), std::string::npos);
    EXPECT_EQ(listed("docs"), 1u);
}

TEST_P(ConnectorBudgetTest, LongDescriptionsAreShortenedBeforeAnyToolIsLeftOut) {
    server("docs", manyTools(20, "t", 1500));
    start();
    sentStart();
    EXPECT_EQ(listed("docs"), 20u);
    const json found = agent_->toolRegistry().executeTool("search_tools", {{"query", "docs t1000"}});
    EXPECT_NE(found.value("docs", "").find(std::string(1500, 'd')), std::string::npos) << "a search shows all of it";
}

TEST_P(ConnectorBudgetTest, ALargerWindowListsMore) {
    server("big", manyTools(3000, "t"));
    start(32768);
    sentStart();
    const size_t listedAt32K = listed("big");
    start(131072);
    sentStart();
    EXPECT_GT(listed("big"), 2 * listedAt32K);
}

TEST_P(ConnectorBudgetTest, AToolPastTheShareAsksAndRunsAsAListedOneDoes) {
    auto& big = server("big", manyTools(3000, "t"), {{"alwaysAllow", {"t3998"}}});
    start();
    sentStart();
    ASSERT_TRUE(agent_->tools().isListed("mcp_big_t1000"));
    const std::string past = "mcp_big_t3999";
    ASSERT_FALSE(agent_->tools().isListed(past));
    ASSERT_FALSE(agent_->tools().isListed("mcp_big_t3998"));
    const json found = agent_->toolRegistry().executeTool("search_tools", {{"query", "big t3999"}});
    EXPECT_NE(found["tools"].dump().find(past), std::string::npos) << found.dump().substr(0, 300);

    std::vector<std::pair<std::string, json>> asked;
    ToolConfirmResult reply = ToolConfirmResult::DENY;
    agent_->setToolConfirmCallback([&](const std::string& name, const json& args) {
        asked.emplace_back(name, args);
        return reply;
    });
    const auto call = [&](const std::string& name) {
        return agent_->toolRegistry().executeTool("call_tool", {{"name", name}, {"arguments", {{"x", 1}}}});
    };
    EXPECT_EQ(call(past).value("status", ""), "denied");
    EXPECT_EQ(big.calls("t3999"), 0);
    reply = ToolConfirmResult::ALLOW_ONCE;
    agent_->toolRegistry().forgetDeclinedCalls();
    EXPECT_NE(call(past).dump().find("ran t3999"), std::string::npos);
    // The card a listed tool of the same server gets: its own name and arguments, not call_tool's.
    ASSERT_EQ(asked.size(), 2u);
    EXPECT_EQ(asked[1].first, past);
    agent_->toolRegistry().executeTool("mcp_big_t1000", {{"x", 1}});
    ASSERT_EQ(asked.size(), 3u);
    EXPECT_EQ(asked[1].second, asked[2].second);
    // alwaysAllow covers it by either route.
    EXPECT_NE(call("mcp_big_t3998").dump().find("ran t3998"), std::string::npos);
    EXPECT_EQ(asked.size(), 3u);
}

TEST_P(ConnectorBudgetTest, ABadToolIsSkippedByNameAndTheRestWork) {
    json noSchema = tool("loose", "");
    noSchema["description"] = nullptr;
    noSchema.erase("inputSchema");
    server("mixed", json::array({{{"name", nullptr}}, {{"name", "bent"}, {"inputSchema", "nope"}}, 5, tool("good"), noSchema}));
    start();
    EXPECT_EQ(notice_, "") << "the server is connected";
    sentStart();
    EXPECT_TRUE(agent_->tools().hasTool("mcp_mixed_good"));
    EXPECT_TRUE(agent_->tools().hasTool("mcp_mixed_loose"));
    EXPECT_FALSE(agent_->tools().hasTool("mcp_mixed_bent"));
    ASSERT_EQ(warnings_->keys, std::vector<std::string>{"chat.mcpToolsSkipped"});
    EXPECT_NE(warnings_->said[0].find("mixed"), std::string::npos);
    EXPECT_NE(warnings_->said[0].find("number 1 (it has no name), bent (its inputSchema is not an object), number 3"),
              std::string::npos)
        << warnings_->said[0];
    sentStart();
    EXPECT_EQ(warnings_->said.size(), 1u) << "said once";
}

TEST_P(ConnectorBudgetTest, ARequestThatStillDoesNotFitNamesTheConnector) {
    server("big", manyTools(3000, "t"));
    start();
    // With no way to find a tool past the share, all of them stay listed.
    agent_->toolRegistry().withholdTools({"call_tool"});
    sentStart();
    ASSERT_EQ(warnings_->keys, std::vector<std::string>{"chat.contextOverCapConnector"});
    EXPECT_NE(warnings_->said[0].find("MCP server big take about"), std::string::npos) << warnings_->said[0];
    EXPECT_EQ(warnings_->said[0].find("start a new chat"), std::string::npos);
}

TEST_P(ConnectorBudgetTest, AnOversizedMessageStillDoesNotFitWithoutTheConnector) {
    server("weather", manyTools(100, "forecast", 200));
    start();
    mock_.pushResponse(answer("ok"));
    agent_->processQuery(std::string(140000, 'x'));

    // The listed tools take over a tenth of the window, but the message alone exceeds it.
    size_t chars = 0;
    for (const auto& [name, tool] : agent_->tools().allTools()) {
        if (tool.mcpServer == "weather" && tool.listed) chars += ToolRegistry::listedChars(tool, GetParam());
    }
    ASSERT_GT(chars / 4, 32768u / 10);
    ASSERT_EQ(warnings_->keys, std::vector<std::string>{"chat.contextOverCap"});
    EXPECT_EQ(warnings_->said[0].find("weather"), std::string::npos) << warnings_->said[0];
}
