// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How the user's MCP servers start: side by side, a slow one never holding up the first answer.

#include "../agents/gaiacpp/gaia_agent.h"
#include "support/mock_llm_server.h"
#include "support/recording_console.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <signal.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

namespace {

double secondsSince(Clock::time_point start) { return std::chrono::duration<double>(Clock::now() - start).count(); }

bool processAlive(long pid) {
#ifdef _WIN32
    HANDLE h = OpenProcess(SYNCHRONIZE, FALSE, static_cast<DWORD>(pid));
    if (h == nullptr) return false;
    const bool alive = WaitForSingleObject(h, 0) == WAIT_TIMEOUT;
    CloseHandle(h);
    return alive;
#else
    return kill(static_cast<pid_t>(pid), 0) == 0 || errno != ESRCH;
#endif
}

std::string answer(const std::string& text) {
    return json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", text}}}}})}}.dump();
}

std::string toolCall(const std::string& name, const json& args) {
    const json call = {{"id", "c1"}, {"type", "function"}, {"function", {{"name", name}, {"arguments", args.dump()}}}};
    const json msg = {{"role", "assistant"}, {"content", nullptr}, {"tool_calls", json::array({call})}};
    return json{{"choices", json::array({{{"message", msg}}})}}.dump();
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

// A home with an mcp_servers.json of stand-in servers. A held server answers nothing until release().
class McpStartupTest : public ::testing::Test {
protected:
    McpStartupTest() : dir_(fs::temp_directory_path() / testsupport::perProcess("gaia-mcp-startup")) {
        fs::remove_all(dir_);
        fs::create_directories(dir_ / "work");
    }
    ~McpStartupTest() override {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }

    void server(const std::string& name, bool held, json extra = json::object()) {
        if (held) std::ofstream(hold(name)) << "x";
#ifdef _WIN32
        const std::string command = StdioTransport::quoteArgument(MCP_HOSTILE_SERVER_BIN, true);
#else
        const std::string command = "exec " + StdioTransport::quoteArgument(MCP_HOSTILE_SERVER_BIN, false);
#endif
        json entry = {{"command", command}, {"args", {log(name).string(), hold(name).string()}}};
        entry.update(extra);
        servers_[name] = entry;
        std::ofstream(dir_ / "mcp_servers.json") << json{{"mcpServers", servers_}}.dump();
    }
    void release(const std::string& name) {
        // Windows refuses while the server is looking at the file.
        testsupport::waitUntil(
            [&] {
                std::error_code ec;
                fs::remove(hold(name), ec);
                return !ec;
            },
            "the hold file to be removed");
    }

    std::unique_ptr<GaiaAgent> agent(size_t toolLimit = 0) {
        AgentConfig c;
        c.baseUrl = mock_.baseUrl();
        c.modelId = "Gemma-4-E4B-it-GGUF";
        c.silentMode = true;
        c.streaming = false;
        c.maxSteps = 6;
        GaiaAgent::Options o;
        o.mcpToolLimit = toolLimit;
        o.skills = false;
        o.webTools = false;
        o.workspaceRoots = {(dir_ / "work").u8string()};
        o.memoryPath = ":memory:";
        auto made = std::make_unique<GaiaAgent>(c, o);
        auto console = std::make_unique<Warnings>();
        warnings_ = console.get();
        made->setOutputHandler(std::move(console));
        return made;
    }
    std::string connect(GaiaAgent& a) {
        return a.connectUserMcpServers((dir_ / "mcp_servers.json").u8string(), (dir_ / "ledger.json").u8string());
    }
    std::string ask(GaiaAgent& a, const std::string& text = "hi") {
        mock_.pushResponse(answer("ok"));
        a.processQuery(text);
        return mock_.receivedBodies().back();
    }
    // What a chat's first request sends before the conversation: the part a model server can reuse.
    static std::string sentStart(const std::string& body) {
        const json sent = json::parse(body);
        return sent["messages"][0].dump() + sent.value("tools", json::array()).dump();
    }
    std::vector<long> pids(const std::string& name) const {
        std::vector<long> out;
        std::ifstream in(log(name));
        for (std::string line; std::getline(in, line);) {
            if (line.rfind("pid ", 0) == 0) out.push_back(std::stol(line.substr(4)));
        }
        return out;
    }

    fs::path hold(const std::string& name) const { return dir_ / (name + ".hold"); }
    fs::path log(const std::string& name) const { return dir_ / (name + ".log"); }

    fs::path dir_;
    bench::MockLlmServer mock_;
    json servers_ = json::object();
    Warnings* warnings_ = nullptr;
};

}  // namespace

TEST_F(McpStartupTest, ServersStartSideBySideSoTheWaitIsThatOfTheSlowest) {
    for (const char* name : {"a", "b", "c", "d"}) server(name, true, {{"timeout", 3}});
    Agent agent;
    const auto start = Clock::now();
    const auto failed = agent.connectMcpServers(MCPRegistry(std::vector<std::string>{(dir_ / "mcp_servers.json").string()}),
                                                [](const std::string&) { return true; });
    EXPECT_LT(secondsSince(start), 8.0) << "one after another is 12 s";
    EXPECT_EQ(failed.size(), 4u);
}

TEST_F(McpStartupTest, ASilentServerHoldsTheFirstAnswerForSecondsAndIsNamed) {
    server("good", false);
    server("silent", true);
    auto a = agent();
    const auto start = Clock::now();
    connect(*a);
    EXPECT_LT(secondsSince(start), 15.0) << "its own timeout is 30 s";
    EXPECT_TRUE(a->toolRegistry().hasTool("mcp_good_get_script"));
    const std::string body = ask(*a);
    EXPECT_NE(body.find("silent"), std::string::npos) << "the model is told";
    ASSERT_EQ(warnings_->said.size(), 1u);
    EXPECT_NE(warnings_->said[0].find("silent"), std::string::npos);
}

TEST_F(McpStartupTest, ASlowServerJoinsAtTheNextMessage) {
    server("slow", true);
    auto a = agent();
    connect(*a);
    EXPECT_EQ(a->startingMcpServers(), std::vector<std::string>{"slow"});
    const std::string first = ask(*a);
    EXPECT_EQ(sentStart(first).find("mcp_slow_get_script"), std::string::npos);
    EXPECT_NE(first.find("still starting: slow"), std::string::npos) << "the model is told";
    ASSERT_EQ(warnings_->keys, std::vector<std::string>{"chat.mcpStillStarting"});

    release("slow");
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(log("slow"));
            const std::string all(std::istreambuf_iterator<char>(in), {});
            return all.find("tools/list") != std::string::npos;
        },
        "the handshake to reach tools/list"));
    // The reply to tools/list is still on its way to the worker when the log has the request.
    ASSERT_TRUE(testsupport::waitUntil(
        [&] { return sentStart(ask(*a)).find("mcp_slow_get_script") != std::string::npos; }, "the tools to be offered",
        testsupport::kWaitTimeout, std::chrono::milliseconds(200)));
    EXPECT_TRUE(a->startingMcpServers().empty());
    // The first turn's own note stays in the history.
    const json sent = json::parse(mock_.receivedBodies().back());
    EXPECT_EQ(sent["messages"].back().dump().find("still starting"), std::string::npos);
    EXPECT_EQ(warnings_->said.size(), 1u);
}

TEST_F(McpStartupTest, TheFirstRequestStartsTheSameWhicheverServerAnswersFirst) {
    std::vector<std::string> starts;
    for (const char* slower : {"a", "b"}) {
        server("a", std::string(slower) == "a");
        server("b", std::string(slower) == "b");
        auto chat = agent();
        std::thread later([&] {
            std::this_thread::sleep_for(std::chrono::milliseconds(600));
            release(slower);
        });
        EXPECT_EQ(connect(*chat), "");
        later.join();
        ASSERT_TRUE(chat->startingMcpServers().empty()) << slower;
        starts.push_back(sentStart(ask(*chat)));
        EXPECT_NE(starts.back().find("mcp_a_get_script"), std::string::npos);
    }
    EXPECT_EQ(starts[0], starts[1]);
}

TEST_F(McpStartupTest, CollidingToolNamesKeepTheirOwnerInEitherArrivalOrder) {
    for (const std::string slow : {"a.b", "a_b"}) {
        SCOPED_TRACE(slow);
        server("a.b", slow == "a.b");
        server("a_b", slow == "a_b");
        server("other", false);
        auto a = agent();
        ASSERT_TRUE(a->startMcpServers({{"a.b", servers_["a.b"]}, {"a_b", servers_["a_b"]}}).empty());
        // Pause only after the fast handshake has completed, before either server's tools are taken in.
        ASSERT_TRUE(testsupport::waitUntil([&] { return !a->pauseMcpServers().empty(); }, "the fast server to answer"));
        ASSERT_TRUE(a->startMcpServers({{"other", servers_["other"]}}).empty());
        ASSERT_TRUE(a->finishMcpServers(std::nullopt, {"other"}).empty());
        EXPECT_TRUE(a->tools().hasTool("mcp_other_get_script"));
        EXPECT_EQ(a->tools().hasTool("mcp_a_b_get_script"), slow == "a_b");

        release(slow);
        // Waiting just for a_b still respects a.b's earlier claim on the same name.
        ASSERT_TRUE(a->finishMcpServers(std::nullopt, {"a_b"}).empty());
        EXPECT_TRUE(a->startingMcpServers().empty());
        const auto* tool = a->tools().findTool("mcp_a_b_get_script");
        ASSERT_NE(tool, nullptr);
        EXPECT_EQ(tool->mcpServer, "a.b");
    }
}

TEST_F(McpStartupTest, SearchCannotExposeAToolOverTheCombinedLimit) {
    server("first", false);
    server("tracker", true);
    auto a = agent(1);
    ASSERT_TRUE(a->startMcpServers({{"first", servers_["first"]}, {"tracker", servers_["tracker"]}}).empty());
    ASSERT_TRUE(a->finishMcpServers(std::nullopt, {"first"}).empty());
    a->applyLaunchConfig({});
    ASSERT_TRUE(a->tools().hasTool("mcp_first_get_script"));
    release("tracker");
    const json found = a->toolRegistry().executeTool("search_tools", {{"query", "tracker script"}});
    EXPECT_NE(found.value("mcp_servers", "").find("2 tools, over the limit of 1"), std::string::npos) << found;
    EXPECT_EQ(found.dump().find("mcp_tracker_get_script"), std::string::npos);
    EXPECT_FALSE(a->tools().hasTool("mcp_tracker_get_script"));
    EXPECT_FALSE(a->tools().hasTool("mcp_first_get_script"));
    const auto call = a->toolRegistry().executeTool(
        "call_tool", {{"name", "mcp_tracker_get_script"}, {"arguments", json::object()}});
    EXPECT_TRUE(call.contains("error")) << call;
    EXPECT_EQ(warnings_->keys, std::vector<std::string>{"chat.mcpOverLimit"});
    EXPECT_EQ(sentStart(ask(*a)).find("mcp_tracker_get_script"), std::string::npos);
    EXPECT_EQ(warnings_->keys.size(), 1u);
}

TEST_F(McpStartupTest, ASearchThatNamesAStartingServerWaitsForItWithoutChangingTheSentList) {
    server("tracker", true);
    server("other", true);
    auto a = agent();
    connect(*a);
    std::vector<std::string> asked;
    a->setToolConfirmCallback([&](const std::string& tool, const json&) {
        asked.push_back(tool);
        return ToolConfirmResult::ALLOW_ONCE;
    });
    std::thread later([&] {
        testsupport::waitUntil([&] { return mock_.requestCount() > 0; }, "the first request");
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        release("tracker");
    });
    mock_.pushResponse(toolCall("search_tools", {{"query", "tracker script"}}));
    mock_.pushResponse(toolCall("call_tool", {{"name", "mcp_tracker_get_script"}, {"arguments", {{"x", 7}}}}));
    mock_.pushResponse(answer("done"));
    const auto start = Clock::now();
    a->processQuery("what is in the tracker?");
    later.join();
    EXPECT_LT(secondsSince(start), 20.0) << "'other' is not waited for";
    const auto bodies = mock_.receivedBodies();
    ASSERT_GE(bodies.size(), 3u);
    EXPECT_NE(bodies[bodies.size() - 2].find("mcp_tracker_get_script"), std::string::npos) << "found";
    EXPECT_NE(bodies.back().find("echo"), std::string::npos) << "and run: " << bodies.back().substr(bodies.back().size() / 2);
    EXPECT_EQ(sentStart(bodies[bodies.size() - 3]), sentStart(bodies.back())) << "the model reads nothing again";
    EXPECT_EQ(a->startingMcpServers(), std::vector<std::string>{"other"});

    EXPECT_NE(sentStart(ask(*a)).find("mcp_tracker_get_script"), std::string::npos) << "listed from the next message";
}

TEST_F(McpStartupTest, SearchWithoutACallerLeavesLateToolsForTheNextMessage) {
    server("tracker", true);
    auto a = agent();
    connect(*a);
    a->toolRegistry().withholdTools({"call_tool"});
    const auto first = ask(*a);
    ASSERT_NE(first.find("still starting: tracker"), std::string::npos);
    ASSERT_TRUE(a->tools().isListed("search_tools"));
    ASSERT_FALSE(a->tools().hasTool("call_tool"));

    // Finish startup after the request went out. A name match must not bring a tool
    // into search results when the model has no way to call it on this turn.
    release("tracker");
    const auto result = a->toolRegistry().executeTool("search_tools", {{"query", "tracker script"}});
    EXPECT_EQ(result.dump().find("mcp_tracker_get_script"), std::string::npos) << result;
    EXPECT_NE(result.value("mcp_servers", "").find("next message"), std::string::npos) << result;
    EXPECT_FALSE(a->tools().hasTool("mcp_tracker_get_script"));
    EXPECT_TRUE(testsupport::waitUntil(
        [&] { return sentStart(ask(*a)).find("mcp_tracker_get_script") != std::string::npos; },
        "the next message to offer the connector directly", testsupport::kWaitTimeout, std::chrono::milliseconds(200)));
}

TEST_F(McpStartupTest, ARefusedFourthSearchDoesNotWaitForTheServerItNames) {
    server("tracker", true);
    auto a = agent();
    connect(*a);
    for (const char* query : {"weather", "calendar", "books", "tracker script"}) {
        mock_.pushResponse(toolCall("search_tools", {{"query", query}}));
    }
    mock_.pushResponse(answer("done"));

    // Release the server only once the model sees the refusal, or to unblock a regression.
    bool replied = false;
    std::thread later([&] {
        replied = testsupport::waitUntil([&] { return mock_.requestCount() >= 5; }, "the refused search",
                                         std::chrono::seconds(10));
        release("tracker");
    });
    a->processQuery("look for the tracker");
    later.join();

    const auto bodies = mock_.receivedBodies();
    ASSERT_TRUE(replied);
    EXPECT_EQ(a->startingMcpServers(), std::vector<std::string>{"tracker"});
    ASSERT_GE(bodies.size(), 5u);
    EXPECT_NE(bodies.back().find("Searched 3 times this turn"), std::string::npos);
}

TEST_F(McpStartupTest, ASearchForSomethingElseDoesNotWait) {
    server("silent", true);
    auto a = agent();
    connect(*a);
    const auto start = Clock::now();
    const json found = a->toolRegistry().executeTool("search_tools", {{"query", "take a screenshot"}});
    EXPECT_LT(secondsSince(start), 3.0);
    EXPECT_NE(found.value("mcp_servers", "").find("Still starting: silent"), std::string::npos) << found.dump();
}

TEST_F(McpStartupTest, ASearchSharingOneWordOfAServersNameDoesNotWait) {
    server("brave-search", true);
    auto a = agent();
    connect(*a);
    const auto start = Clock::now();
    a->toolRegistry().executeTool("search_tools", {{"query", "search my files"}});
    EXPECT_LT(secondsSince(start), 3.0);
}

TEST_F(McpStartupTest, AServerThatFailsLateIsNamedAtTheNextMessage) {
    server("silent", true, {{"timeout", 5}});
    auto a = agent();
    connect(*a);
    ask(*a);
    ASSERT_EQ(warnings_->keys, std::vector<std::string>{"chat.mcpStillStarting"});
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            ask(*a);
            return warnings_->said.size() > 1;
        },
        "the failure to be told", testsupport::kWaitTimeout, std::chrono::milliseconds(500)));
    EXPECT_EQ(warnings_->keys.back(), "chat.mcpFailedHandAddedOne");
    EXPECT_NE(warnings_->said.back().find("silent (Error during initialization: MCP server did not answer"),
              std::string::npos)
        << warnings_->said.back();
}

TEST_F(McpStartupTest, EndingTheChatStopsTheServersStillStarting) {
    for (const char* name : {"a", "b", "c"}) server(name, true);
    auto a = agent();
    connect(*a);
    std::vector<long> started;
    for (const char* name : {"a", "b", "c"}) {
        const auto one = pids(name);
        started.insert(started.end(), one.begin(), one.end());
    }
    ASSERT_EQ(started.size(), 3u);
    const auto start = Clock::now();
    a.reset();
    EXPECT_LT(secondsSince(start), 10.0);
    for (const long pid : started) EXPECT_FALSE(processAlive(pid)) << pid;
}

TEST_F(McpStartupTest, AStartingServerCanBeDisconnectedAndStartedAgain) {
    server("a", true);
    auto a = agent();
    connect(*a);
    EXPECT_THROW(a->connectMcpServer("a", servers_["a"]), std::invalid_argument);
    a->disconnectMcpServer("a");
    EXPECT_TRUE(a->startingMcpServers().empty());
    EXPECT_FALSE(processAlive(pids("a").front()));
    release("a");
    EXPECT_TRUE(a->connectMcpServer("a", servers_["a"]));
}

TEST_F(McpStartupTest, AServerThatAnsweredIntoAnIdleChatIsPausedToo) {
    server("a", true);
    auto a = agent();
    connect(*a);
    release("a");
    ASSERT_TRUE(testsupport::waitUntil([&] { return a->pauseMcpServers() == std::vector<std::string>{"a"}; },
                                       "the answered server to be paused"));
    EXPECT_FALSE(processAlive(pids("a").front()));
    ask(*a);
    ASSERT_TRUE(a->toolRegistry().hasTool("mcp_a_get_script"));
    const json r = a->toolRegistry().executeTool("mcp_a_get_script", {{"x", 7}});
    EXPECT_NE(r.dump().find("echo"), std::string::npos) << r.dump();
}

TEST_F(McpStartupTest, AToolListNamingAStartingServerWaitsForItsRealNames) {
    server("slow", true);
    server("silent", true);
    auto a = agent();
    connect(*a);
    std::thread later([&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        release("slow");
    });
    a->applyLaunchConfig({"mcp_slow_get_*"});
    later.join();
    EXPECT_TRUE(a->toolRegistry().isWithheld("mcp_slow_get_script"));
    EXPECT_FALSE(a->toolRegistry().hasTool("mcp_slow_get_script"));
    EXPECT_EQ(a->startingMcpServers(), std::vector<std::string>{"silent"}) << "only the one it names";
    EXPECT_THROW(a->applyLaunchConfig({"no_such_tool"}), std::runtime_error);
}
