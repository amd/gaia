// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// How long an MCP call may run, and how it ends early: the per-server "timeout",
// cancellation (Stop), progress notifications as liveness, and what the server is
// told when the client gives up. Stdio cases drive tests/support/mcp_hostile_server,
// a scriptable server that misbehaves on request; HTTP cases an in-process server.

#include "../src/mcp_limits.h"
#include "support/mock_llm_server.h"
#include "support/recording_console.h"
#include "support/unique_temp.h"
#include "support/wait_until.h"
#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/console.h>
#include <gaia/mcp_client.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <limits>
#include <memory>
#include <mutex>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include <httplib.h>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <signal.h>
#include <sys/wait.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

namespace {

double secondsSince(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now() - start).count();
}

::testing::AssertionResult contains(const std::string& haystack, const std::string& needle) {
    if (haystack.find(needle) != std::string::npos) return ::testing::AssertionSuccess();
    return ::testing::AssertionFailure() << "expected \"" << needle << "\" in:\n" << haystack;
}

#ifdef _WIN32
constexpr bool kWindows = true;
#else
constexpr bool kWindows = false;
#endif

std::string hostileCommand() { return StdioTransport::quoteArgument(MCP_HOSTILE_SERVER_BIN, kWindows); }

/// The server with no shell in front of it: dash outlives the server it ran for a moment, and the
/// transport counts the server as running until the shell is gone.
std::string hostileCommandWithoutShell() { return (kWindows ? "" : "exec ") + hostileCommand(); }

/// A fresh log file per test; the server appends every line it reads to it.
class ServerLog {
public:
    explicit ServerLog(const std::string& tag)
        : dir_(fs::temp_directory_path() / testsupport::perProcess("gaia-mcp-liveness-" + tag)) {
        fs::create_directories(dir_);
        path_ = dir_ / "server.log";
        fs::remove(path_);
    }
    ~ServerLog() {
        std::error_code ec;
        fs::remove_all(dir_, ec);
    }
    std::string path() const { return path_.string(); }
    std::vector<std::string> lines() const {
        std::vector<std::string> out;
        std::ifstream in(path_);
        for (std::string line; std::getline(in, line);) out.push_back(line);
        return out;
    }
    std::vector<long> pids() const {
        std::vector<long> out;
        for (const auto& line : lines()) {
            if (line.rfind("pid ", 0) == 0) out.push_back(std::stol(line.substr(4)));
        }
        return out;
    }

private:
    fs::path dir_;
    fs::path path_;
};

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

/// True once `pid` has exited. A child of this process is not reaped here, so it is
/// still seen as exited while the transport keeps it unreaped.
bool processExited(long pid) {
#ifdef _WIN32
    return !processAlive(pid);
#else
    siginfo_t info{};
    if (waitid(P_PID, static_cast<id_t>(pid), &info, WEXITED | WNOHANG | WNOWAIT) == 0) return info.si_pid != 0;
    return !processAlive(pid);  // not this process's child
#endif
}

json hostileConfig(const ServerLog& log, json extra = json::object()) {
    json config = {{"command", hostileCommand()}, {"args", {log.path()}}};
    for (auto& [k, v] : extra.items()) config[k] = v;
    return config;
}

json call(const json& script) { return {{"name", "get_script"}, {"arguments", {{"script", script}}}}; }

/// A cancel check that fires `ms` after it is made.
std::function<bool()> cancelAfterMs(int ms) {
    const auto at = Clock::now() + std::chrono::milliseconds(ms);
    return [at] { return Clock::now() >= at; };
}

const json kHang = json::array({{{"hang", true}}});

}  // namespace

// ---- Gap 1: the per-server timeout ----

TEST(MCPServerTimeoutTest, AbsentOrNullKeepsTheFallback) {
    EXPECT_EQ(mcpServerTimeout("s", json::object(), 30), 30);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", nullptr}}, 30), 30);
    EXPECT_EQ(mcpServerTimeout("s", {{"command", "x"}}, 7), 7);
}

TEST(MCPServerTimeoutTest, PositiveNumbersUpTo600AreRoundedUpToWholeSeconds) {
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 1}}, 30), 1);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 120}}, 30), 120);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 600}}, 30), 600);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 600.0}}, 30), 600);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 0.001}}, 30), 1);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 2.5}}, 30), 3);
    EXPECT_EQ(mcpServerTimeout("s", {{"timeout", 599.01}}, 30), 600);
}

TEST(MCPServerTimeoutTest, EveryOtherValueIsAnErrorNamingTheServerAndTheFile) {
    const double inf = std::numeric_limits<double>::infinity();
    const std::vector<json> bad = {
        "30",  "",    true,      false,      0,       0.0,      -0.0,   -1,   -600,
        600.0000001, 601, 1e308, inf, -inf, std::nan(""), json::array({30}), json::object(),
        json((std::numeric_limits<uint64_t>::max)()), json((std::numeric_limits<int64_t>::min)())};
    for (const json& value : bad) {
        try {
            mcpServerTimeout("weather", {{"timeout", value}}, 30);
            ADD_FAILURE() << "accepted timeout " << value.dump();
        } catch (const std::invalid_argument& e) {
            EXPECT_TRUE(contains(e.what(), "'weather'"));
            EXPECT_TRUE(contains(e.what(), "mcp_servers.json"));
            EXPECT_TRUE(contains(e.what(), "at most 600"));
        }
    }
}

TEST(MCPServerTimeoutTest, FromConfigRejectsABadTimeoutForEitherTransport) {
    EXPECT_THROW(MCPClient::fromConfig("s", {{"command", "x"}, {"timeout", "60"}}), std::invalid_argument);
    EXPECT_THROW(MCPClient::fromConfig("s", {{"url", "http://127.0.0.1:9/mcp"}, {"timeout", -5}}),
                 std::invalid_argument);
    EXPECT_THROW(MCPClient::fromConfig("s", {{"type", "http"}, {"url", "http://127.0.0.1:9/mcp"},
                                             {"timeout", 601}}),
                 std::invalid_argument);
    EXPECT_NO_THROW(MCPClient::fromConfig("s", {{"url", "http://127.0.0.1:9/mcp"}, {"timeout", 600}}));
}

TEST(MCPServerTimeoutTest, AStdioServersOwnTimeoutReplacesTheDefault) {
    ServerLog log("own-timeout");
    MCPClient client = MCPClient::fromConfig("h", hostileConfig(log, {{"timeout", 1}}), 30);
    ASSERT_TRUE(client.connect()) << client.lastError();
    const auto start = Clock::now();
    try {
        client.callTool("get_script", {{"script", kHang}});
        FAIL() << "a hung call must time out";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "within 1s"));
        EXPECT_TRUE(contains(e.what(), "request id"));
    }
    EXPECT_LT(secondsSince(start), 10.0) << "the 30 s default was used, not the server's 1 s";
}

TEST(MCPServerTimeoutTest, TheTotalLimitIsTenTimesTheTimeoutAtMostAnHour) {
    EXPECT_EQ(detail::mcpTotalCallLimit(1), 10);
    EXPECT_EQ(detail::mcpTotalCallLimit(30), 300);
    EXPECT_EQ(detail::mcpTotalCallLimit(359), 3590);
    EXPECT_EQ(detail::mcpTotalCallLimit(360), 3600);
    EXPECT_EQ(detail::mcpTotalCallLimit(600), 3600);
}

// ---- Gap 3: progress ----

TEST(MCPProgressTest, NoCallbackMeansNoProgressTokenIsSent) {
    ServerLog log("no-token");
    StdioTransport transport(hostileCommand(), {log.path()}, 5, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("tools/call", call(json::array({{{"reply", {{"ok", true}}}}})));
    transport.setProgressCallback([](const json&) {});
    transport.sendRequest("tools/call", call(json::array({{{"reply", {{"ok", true}}}}})));
    transport.sendRequest("tools/list");
    transport.disconnect();

    std::vector<json> requests;
    for (const auto& line : log.lines()) {
        if (line.rfind("pid", 0) != 0) requests.push_back(json::parse(line));
    }
    ASSERT_EQ(requests.size(), 3u);
    EXPECT_FALSE(requests[0]["params"].contains("_meta")) << "off must mean byte-for-byte what it was";
    EXPECT_EQ(requests[1]["params"]["_meta"]["progressToken"], "gaia-1");
    EXPECT_FALSE(requests[2]["params"].contains("_meta")) << "only tools/call asks for progress";
}

TEST(MCPProgressTest, AProgressTokenKeepsTheCallersOtherMeta) {
    ServerLog log("meta");
    StdioTransport transport(hostileCommand(), {log.path()}, 5, false);
    transport.setProgressCallback([](const json&) {});
    ASSERT_TRUE(transport.connect());
    json params = call(json::array({{{"reply", json::object()}}}));
    params["_meta"] = {{"trace", "abc"}};
    transport.sendRequest("tools/call", params);
    transport.disconnect();
    const json sent = json::parse(log.lines().at(1));
    EXPECT_EQ(sent["params"]["_meta"]["trace"], "abc");
    EXPECT_EQ(sent["params"]["_meta"]["progressToken"], "gaia-0");
}

TEST(MCPProgressTest, StdioProgressIsSurfacedAndRestartsTheTimeout) {
    ServerLog log("progress");
    StdioTransport transport(hostileCommand(), {log.path()}, 1, false);
    std::vector<json> seen;
    transport.setProgressCallback([&](const json& p) { seen.push_back(p); });
    ASSERT_TRUE(transport.connect());
    json script = json::array();
    for (int i = 1; i <= 6; ++i) {
        script.push_back({{"sleep_ms", 400}});
        script.push_back({{"progress", {{"own_token", true},
                                        {"params", {{"progress", i}, {"total", 6}, {"message", "step"}}}}}});
    }
    script.push_back({{"reply", {{"done", true}}}});
    const json reply = transport.sendRequest("tools/call", call(script));
    EXPECT_EQ(reply["result"]["done"], true) << "2.4 s of work outlived the 1 s timeout by reporting progress";
    ASSERT_EQ(seen.size(), 6u);
    for (int i = 0; i < 6; ++i) EXPECT_EQ(seen[i]["progress"], i + 1);
}

TEST(MCPProgressTest, ProgressForAnotherTokenNeitherSurfacesNorKeepsTheCallAlive) {
    ServerLog log("wrong-token");
    StdioTransport transport(hostileCommand(), {log.path()}, 1, false);
    int seen = 0;
    transport.setProgressCallback([&](const json&) { ++seen; });
    ASSERT_TRUE(transport.connect());
    json script = json::array();
    const std::vector<json> wrong = {"gaia-1", "gaia-00", 0, nullptr, false, json::array({"gaia-0"})};
    for (int i = 0; i < 12; ++i) {
        script.push_back({{"sleep_ms", 250}});
        json params = {{"progress", i}};
        if (i % 7 != 6) params["progressToken"] = wrong[i % wrong.size()];
        script.push_back({{"progress", {{"params", params}}}});
    }
    script.push_back({{"reply", json::object()}});
    EXPECT_THROW(transport.sendRequest("tools/call", call(script)), std::runtime_error);
    EXPECT_EQ(seen, 0);
    EXPECT_FALSE(transport.isConnected());
}

TEST(MCPProgressTest, AProgressFloodWithTheRightTokenStillEndsOnCancel) {
    ServerLog log("flood");
    StdioTransport transport(hostileCommand(), {log.path()}, 2, false);
    size_t seen = 0;
    transport.setProgressCallback([&](const json&) { ++seen; });
    ASSERT_TRUE(transport.connect());
    transport.setCancelCheck(cancelAfterMs(500));  // from here: starting the server can take longer than that
    const json script = json::array(
        {{{"repeat", 2000000}, {"progress", {{"own_token", true}, {"params", {{"progress", 1}}}}}}});
    const auto start = Clock::now();
    EXPECT_THROW(transport.sendRequest("tools/call", call(script)), MCPCancelledError);
    EXPECT_LT(secondsSince(start), 5.0);
    EXPECT_GT(seen, 0u);
    EXPECT_FALSE(transport.isConnected());
}

// ---- Gap 2: cancellation over stdio ----

TEST(MCPCancelTest, StdioCancelEndsAHungCallPromptlyAndStopsTheServer) {
    ServerLog log("cancel");
    StdioTransport transport(hostileCommand(), {log.path()}, 60, false);
    ASSERT_TRUE(transport.connect());
    transport.setCancelCheck(cancelAfterMs(300));
    const auto start = Clock::now();
    try {
        transport.sendRequest("tools/call", call(kHang));
        FAIL() << "the call must end on cancel";
    } catch (const MCPCancelledError& e) {
        EXPECT_TRUE(contains(e.what(), "cancelled"));
        EXPECT_TRUE(contains(e.what(), "request id 0"));
    }
    EXPECT_LT(secondsSince(start), 3.0);
    EXPECT_FALSE(transport.isConnected());
    for (long pid : log.pids()) EXPECT_FALSE(processAlive(pid)) << pid;
}

TEST(MCPCancelTest, AlreadyCancelledEndsTheCallAtOnce) {
    ServerLog log("precancelled");
    StdioTransport transport(hostileCommand(), {log.path()}, 60, false);
    ASSERT_TRUE(transport.connect());
    transport.setCancelCheck([] { return true; });
    const auto start = Clock::now();
    EXPECT_THROW(transport.sendRequest("tools/call", call(kHang)), MCPCancelledError);
    EXPECT_LT(secondsSince(start), 2.0);
}

TEST(MCPCancelTest, ALateReplyAfterCancelIsNeverTakenForTheNextAnswer) {
    ServerLog log("late");
    MCPClient client = MCPClient::fromConfig("h", hostileConfig(log), 30);
    ASSERT_TRUE(client.connect());
    client.setCancelCheck(cancelAfterMs(200));
    EXPECT_THROW(client.callTool("get_script", {{"script", {{{"hang", true}, {"late_reply", true}}}}}),
                 MCPCancelledError);
    client.setCancelCheck(nullptr);
    ASSERT_TRUE(client.connect());
    const json result = client.callTool("get_script", {{"script", {{{"reply", {{"mine", true}}}}}}});
    EXPECT_EQ(result.value("mine", false), true) << result.dump();
    EXPECT_FALSE(result.contains("late"));
}

TEST(MCPCancelTest, StressCancelDuringACallLeavesNoServerRunning) {
    ServerLog log("stress");
    MCPClient client = MCPClient::fromConfig("h", hostileConfig(log), 30);
    constexpr int kRounds = 25;
    for (int i = 0; i < kRounds; ++i) {
        client.setCancelCheck(nullptr);
        ASSERT_TRUE(client.connect()) << "round " << i << ": " << client.lastError();
        const auto pids = log.pids();
        ASSERT_EQ(pids.size(), static_cast<size_t>(i + 1));
        const long pid = pids.back();
#ifdef _WIN32
        // Hold the live server's handle across cancellation. By the end of
        // 25 rounds Windows can have assigned its PID to an unrelated test.
        std::unique_ptr<void, decltype(&CloseHandle)> server(
            OpenProcess(SYNCHRONIZE, FALSE, static_cast<DWORD>(pid)), CloseHandle);
        ASSERT_NE(server.get(), nullptr) << pid;
        ASSERT_EQ(WaitForSingleObject(server.get(), 0), WAIT_TIMEOUT) << pid;
#endif
        client.setCancelCheck(cancelAfterMs(i % 5 * 20));
        const auto start = Clock::now();
        EXPECT_THROW(client.callTool("get_script", {{"script", kHang}}), MCPCancelledError) << "round " << i;
        EXPECT_LT(secondsSince(start), 3.0) << "round " << i;
        EXPECT_FALSE(client.isConnected()) << "round " << i;
#ifdef _WIN32
        EXPECT_EQ(WaitForSingleObject(server.get(), 0), WAIT_OBJECT_0) << pid;
#else
        EXPECT_FALSE(processAlive(pid)) << pid;
#endif
    }
    EXPECT_EQ(log.pids().size(), static_cast<size_t>(kRounds));
}

// ---- A hostile stdio server ----

TEST(MCPHostileServerTest, ANonJsonLineIsALoudErrorNamingTheRule) {
    ServerLog log("garbage");
    StdioTransport transport(hostileCommand(), {log.path()}, 5, false);
    ASSERT_TRUE(transport.connect());
    try {
        transport.sendRequest("tools/call", call(json::array({{{"line", "Starting server on port 8080"}}})));
        FAIL() << "garbage must not be skipped silently";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "non-JSON"));
        EXPECT_TRUE(contains(e.what(), "stderr"));
    }
    try {
        transport.sendRequest("tools/call", call(json::array({{{"garbage_bytes", 1 << 20}}})));
        FAIL() << "a megabyte of garbage must not be skipped silently";
    } catch (const std::runtime_error& e) {
        EXPECT_LT(std::string(e.what()).size(), 2000u) << "the error quotes the line, clipped";
    }
}

TEST(MCPHostileServerTest, HugeLinesAndNoiseAroundTheReplyAreReadThrough) {
    ServerLog log("huge");
    StdioTransport transport(hostileCommand(), {log.path()}, 10, false);
    ASSERT_TRUE(transport.connect());
    const json script = json::array({{{"big_note", 8 << 20}},
                                      {{"line", ""}},
                                      {{"line", "   \t"}},
                                      {{"line", "[1,2,3]"}},
                                      {{"line", "42"}},
                                      {{"server_request", 0}},
                                      {{"stale", 7}},
                                      {{"line", R"({"jsonrpc":"2.0","id":0.0,"result":{}})"}},
                                      {{"big_note", 3 << 20}},
                                      {{"reply", {{"which", "mine"}}}}});
    const auto start = Clock::now();
    const json reply = transport.sendRequest("tools/call", call(script));
    EXPECT_EQ(reply["result"]["which"], "mine");
    EXPECT_LT(secondsSince(start), 8.0);
}

TEST(MCPHostileServerTest, LinesWrittenAheadOfTheNextRequestStayForIt) {
    // The server answers request 1 before it is sent; the transport must keep that line.
    ServerLog log("ahead");
    StdioTransport transport(hostileCommand(), {log.path()}, 5, false);
    ASSERT_TRUE(transport.connect());
    const json reply0 = transport.sendRequest(
        "tools/call", call(json::array({{{"reply", {{"n", 0}}}},
                                        {{"line", R"({"jsonrpc":"2.0","id":1,"result":{"n":1}})"}}})));
    EXPECT_EQ(reply0["result"]["n"], 0);
    const json reply1 = transport.sendRequest("tools/call", call(json::array({{{"sleep_ms", 1}}})));
    EXPECT_EQ(reply1["result"]["n"], 1);
}

TEST(MCPHostileServerTest, ServerExitMidCallIsAnErrorNotAHang) {
    ServerLog log("exit");
    StdioTransport transport(hostileCommand(), {log.path()}, 30, false);
    ASSERT_TRUE(transport.connect());
    const auto start = Clock::now();
    EXPECT_THROW(transport.sendRequest("tools/call", call(json::array({{{"exit", 3}}}))), std::runtime_error);
    EXPECT_LT(secondsSince(start), 5.0);
}

// Seeded random JSON-RPC streams around each reply: the transport must return exactly the
// reply to the request it sent and surface exactly the progress meant for it.
TEST(MCPHostileServerTest, FuzzRandomStreamsAroundTheReply) {
    ServerLog log("fuzz");
    StdioTransport transport(hostileCommand(), {log.path()}, 10, false);
    std::vector<json> seen;
    transport.setProgressCallback([&](const json& p) { seen.push_back(p); });
    ASSERT_TRUE(transport.connect());

    std::mt19937 rng(20261203);
    const auto pick = [&rng](int n) { return static_cast<int>(rng() % static_cast<unsigned>(n)); };
    constexpr int kIterations = 2000;
    for (int id = 0; id < kIterations; ++id) {
        json script = json::array();
        int expected = 0;
        const int noise = pick(9);
        for (int k = 0; k < noise; ++k) {
            switch (pick(12)) {
                case 0:
                case 1:
                    script.push_back({{"progress", {{"own_token", true}, {"params", {{"progress", expected}}}}}});
                    ++expected;
                    break;
                case 2: {
                    const std::vector<json> wrong = {"gaia-" + std::to_string(id + 1), id, nullptr, true,
                                                     "gaia-" + std::to_string(id) + " ", json::object()};
                    script.push_back({{"progress", {{"params", {{"progressToken", wrong[pick(6)]}}}}}});
                    break;
                }
                case 3:
                    script.push_back({{"line", pick(2) ? R"({"jsonrpc":"2.0","method":"notifications/progress","params":5})"
                                                       : R"({"jsonrpc":"2.0","method":"notifications/progress"})"}});
                    break;
                case 4:
                    script.push_back({{"line", R"({"jsonrpc":"2.0","method":"notifications/message","params":{"level":"info"}})"}});
                    break;
                case 5:
                    script.push_back({{"stale", pick(2) ? json(id + 1 + pick(100)) : json(std::to_string(id))}});
                    break;
                case 6:
                    script.push_back({{"server_request", id}});
                    break;
                case 7:
                    script.push_back({{"line", pick(2) ? "" : " \t "}});
                    break;
                case 8: {
                    const char* odd[] = {"5", "[]", "null", "\"x\"", "true", "[{\"id\":0}]"};
                    script.push_back({{"line", odd[pick(6)]}});
                    break;
                }
                case 9:
                    script.push_back({{"big_note", pick(20000)}});
                    break;
                case 10:
                    script.push_back({{"line", "{\"jsonrpc\":\"2.0\",\"id\":" + std::to_string(id) + ".5,\"result\":{}}"}});
                    break;
                default:
                    if (id > 0) script.push_back({{"stale", id - 1 - pick(id)}});
                    break;
            }
        }
        const bool errorReply = pick(10) == 0;
        if (errorReply) {
            script.push_back({{"line", "{\"jsonrpc\":\"2.0\",\"id\":" + std::to_string(id) +
                                           ",\"error\":{\"code\":-1,\"message\":\"no\"}}"}});
        } else {
            script.push_back({{"reply", {{"n", id}}}});
        }

        seen.clear();
        const json reply = transport.sendRequest("tools/call", call(script));
        ASSERT_EQ(reply["id"], id) << "iteration " << id << " script " << script.dump();
        if (errorReply) {
            ASSERT_TRUE(reply.contains("error")) << id;
        } else {
            ASSERT_EQ(reply["result"]["n"], id) << id;
        }
        ASSERT_EQ(seen.size(), static_cast<size_t>(expected)) << "iteration " << id << " script " << script.dump();
        for (int k = 0; k < expected; ++k) ASSERT_EQ(seen[k]["progress"], k) << id;
    }
}

// ---- Agent wiring ----

namespace {
using ProgressConsole = bench::RecordingConsole;

class McpTestAgent : public Agent {
public:
    using Agent::Agent;
    void initForTest() { init(); }

protected:
    void registerTools() override {}
};

std::unique_ptr<McpTestAgent> makeAgent(ProgressConsole** console = nullptr) {
    AgentConfig cfg;
    cfg.baseUrl = "http://127.0.0.1:9";
    cfg.silentMode = true;
    auto agent = std::make_unique<McpTestAgent>(cfg);
    agent->initForTest();
    ProgressConsole* attached = ProgressConsole::attach(*agent);
    if (console) *console = attached;
    return agent;
}
}  // namespace

TEST(MCPAgentLivenessTest, StopEndsAnMcpCallAndTheServerComesBackOnNextUse) {
    ServerLog log("agent-stop");
    auto agent = makeAgent();
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log)));
    const size_t tools = agent->toolRegistry().allTools().size();

    std::atomic<bool> stop{false};
    agent->setCancelCheck([&stop] { return stop.load(); });
    const auto callsSent = [&log] {
        size_t n = 0;
        for (const auto& line : log.lines()) n += contains(line, "\"method\":\"tools/call\"") ? 1 : 0;
        return n;
    };
    for (int i = 0; i < 15; ++i) {
        stop = false;
        std::thread stopper([&stop, &callsSent, i] {
            EXPECT_TRUE(testsupport::waitUntil([&] { return callsSent() > static_cast<size_t>(i); },
                                               "the server to receive the call"))
                << "round " << i;
            stop = true;
        });
        const auto start = Clock::now();
        const json result = agent->toolRegistry().executeTool("mcp_h_get_script", {{"script", kHang}});
        stopper.join();
        EXPECT_LT(secondsSince(start), 3.0) << "round " << i;
        EXPECT_TRUE(contains(result.dump(), "cancelled")) << "round " << i;
        EXPECT_EQ(agent->toolRegistry().allTools().size(), tools) << "round " << i;
    }
    stop = false;
    const json result = agent->toolRegistry().executeTool(
        "mcp_h_get_script", {{"script", {{{"reply", {{"content", {{{"type", "text"}, {"text", "back"}}}}}}}}}});
    EXPECT_TRUE(contains(result.dump(), "back"));
    agent->disconnectAllMcp();
    for (long pid : log.pids()) EXPECT_FALSE(processAlive(pid)) << pid;
}

TEST(MCPAgentLivenessTest, AnMcpCallEndedByTheTurnsTimeLimitSaysSo) {
    ServerLog log("agent-budget");
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices",
                            json::array({{{"message",
                                           {{"role", "assistant"},
                                            {"content", nullptr},
                                            {"tool_calls",
                                             json::array({{{"id", "c1"},
                                                           {"type", "function"},
                                                           {"function",
                                                            {{"name", "mcp_h_get_script"},
                                                             {"arguments", json{{"script", kHang}}.dump()}}}}})}}}}})}}
                          .dump());
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";  // native tool calling, settled by the table
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxTurnSeconds = 0.5;
    McpTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("h", hostileConfig(log)));

    const auto start = Clock::now();
    const json r = agent.processQuery("run it");
    EXPECT_LT(secondsSince(start), 10.0);
    EXPECT_EQ(r.value("stop_reason", ""), "time_limit_reached") << r.dump();
    std::string told;
    for (const auto& m : agent.history()) {
        if (m.role == MessageRole::TOOL) told += m.content;
    }
    EXPECT_TRUE(contains(told, "Stopped waiting for MCP 'tools/call'")) << told;
    EXPECT_TRUE(contains(told, "time_limit_reached")) << told;
    EXPECT_TRUE(contains(told, "the user did not stop it")) << told;
}

TEST(MCPAgentLivenessTest, APausedServerStopsKeepsItsToolsAndStartsAgainOnTheNextCall) {
    ServerLog log("agent-paused");
    AgentConfig cfg;
    cfg.silentMode = true;
    McpTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("h", hostileConfig(log)));
    ASSERT_EQ(log.pids().size(), 1u);
    const long first = log.pids().front();

    EXPECT_EQ(agent.pauseMcpServers(), std::vector<std::string>{"h"});
    ASSERT_TRUE(testsupport::waitUntil([&] { return processExited(first); }, "the paused server to exit"));
    EXPECT_TRUE(agent.pauseMcpServers().empty()) << "already paused";
    EXPECT_TRUE(agent.tools().hasTool("mcp_h_get_script"));
    EXPECT_EQ(log.pids().size(), 1u) << "nothing called it yet";

    const json r = agent.toolRegistry().executeTool("mcp_h_get_script", {{"x", 7}});
    EXPECT_TRUE(contains(r.dump(), "echo")) << r.dump();
    ASSERT_EQ(log.pids().size(), 2u);
    EXPECT_TRUE(processAlive(log.pids().back()));
    EXPECT_EQ(agent.pauseMcpServers().size(), 1u) << "it can be paused again";
}

TEST(MCPAgentLivenessTest, AnIdleChatStopsALateServerEvenBeforeItsNextTurn) {
    ServerLog log("agent-paused-starting");
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    cfg.streaming = false;
    McpTestAgent agent(cfg);
    agent.initForTest();
    const auto hold = log.path() + ".hold";
    std::ofstream(hold) << "wait";
    auto config = hostileConfig(log);
    config["args"].push_back(hold);
    ASSERT_TRUE(agent.startMcpServers({{"h", config}}, std::chrono::milliseconds(0)).empty());
    ASSERT_TRUE(testsupport::waitUntil([&] { return !log.pids().empty(); }, "the local connector to start"));
    ASSERT_EQ(agent.pendingMcpServers(), std::vector<std::string>{"h"});
    fs::remove(hold);
    ASSERT_TRUE(testsupport::waitUntil([&] { return !agent.pauseMcpServers().empty(); },
                                        "the idle agent to stop the late server"));
    ASSERT_EQ(log.pids().size(), 1u);
    ASSERT_TRUE(testsupport::waitUntil([&] { return processExited(log.pids().front()); }, "late server to exit"));
    EXPECT_FALSE(agent.tools().hasTool("mcp_h_get_script"));
    agent.processQuery("hello");
    ASSERT_TRUE(agent.tools().hasTool("mcp_h_get_script"));
    EXPECT_EQ(log.pids().size(), 1u);
    const auto r = agent.toolRegistry().executeTool("mcp_h_get_script", {{"x", 7}});
    EXPECT_TRUE(contains(r.dump(), "echo")) << r.dump();
    EXPECT_EQ(log.pids().size(), 2u);
}

TEST(MCPAgentLivenessTest, StopEndsTheWaitForAPausedServerToStart) {
    ServerLog log("agent-paused-stop");
    const std::string hang = log.path() + ".hang";
    AgentConfig cfg;
    cfg.silentMode = true;
    McpTestAgent agent(cfg);
    agent.initForTest();
    json config = hostileConfig(log);
    config["args"].push_back(hang);
    ASSERT_TRUE(agent.connectMcpServer("h", config));
    agent.pauseMcpServers();

    std::ofstream(hang) << "x";
    agent.setCancelCheck(cancelAfterMs(500));
    const auto start = Clock::now();
    const json r = agent.toolRegistry().executeTool("mcp_h_get_script", json::object());
    EXPECT_LT(secondsSince(start), 15.0);
    EXPECT_TRUE(contains(r.dump(), "cancelled while starting")) << r.dump();

    fs::remove(hang);
    agent.setCancelCheck([] { return false; });
    const json back = agent.toolRegistry().executeTool("mcp_h_get_script", {{"x", 7}});
    EXPECT_TRUE(contains(back.dump(), "echo")) << back.dump();
}

TEST(MCPAgentLivenessTest, AServerThatFailsToComeBackIsTriedAgainOnTheNextCall) {
    ServerLog log("agent-retry");
    const fs::path exe = fs::path(log.path()).parent_path() / fs::path(MCP_HOSTILE_SERVER_BIN).filename();
    fs::copy_file(MCP_HOSTILE_SERVER_BIN, exe);
    AgentConfig cfg;
    cfg.silentMode = true;
    McpTestAgent agent(cfg);
    agent.initForTest();
    json config = hostileConfig(log);
    config["command"] = StdioTransport::quoteArgument(exe.string(), kWindows);
    ASSERT_TRUE(agent.connectMcpServer("h", config));
    const long first = log.pids().front();
    agent.pauseMcpServers();
    ASSERT_TRUE(testsupport::waitUntil([&] { return processExited(first); }, "the paused server to exit"));

    const fs::path away = exe.string() + ".away";
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::error_code ec;
            fs::rename(exe, away, ec);
            return !ec;
        },
        "the server's file to be free"));
    const json failed = agent.toolRegistry().executeTool("mcp_h_get_script", json::object());
    EXPECT_TRUE(contains(failed.dump(), "reconnect failed")) << failed.dump();
    fs::rename(away, exe);
    const json back = agent.toolRegistry().executeTool("mcp_h_get_script", {{"x", 7}});
    EXPECT_TRUE(contains(back.dump(), "echo")) << back.dump();
    agent.disconnectAllMcp();
}

TEST(MCPAgentLivenessTest, AStoppedTurnDoesNotStartTheServerAgainJustToStopIt) {
    ServerLog log("agent-no-reconnect");
    bench::MockLlmServer mock;
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    McpTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("h", hostileConfig(log, {{"command", hostileCommandWithoutShell()}})));
    agent.toolRegistry().executeTool("mcp_h_get_script", {{"script", {{{"reply", json::object()}}, {{"exit", 0}}}}});
    ASSERT_EQ(log.pids().size(), 1u);
    const long first = log.pids().front();
    ASSERT_TRUE(testsupport::waitUntil([&] { return processExited(first); }, "the server to exit"));

    agent.setCancelCheck([] { return true; });
    const json r = agent.toolRegistry().executeTool("mcp_h_get_script", {{"script", kHang}});
    EXPECT_TRUE(contains(r.dump(), "cancelled before reconnecting")) << r.dump();
    EXPECT_EQ(log.pids().size(), 1u) << "a second server was started for a turn that had already stopped";
}

TEST(MCPAgentLivenessTest, AStopRightAfterAReconnectSaysWhyLikeAnyOther) {
    ServerLog log("agent-reconnect-budget");
    bench::MockLlmServer mock;
    mock.pushResponse(json{{"choices",
                            json::array({{{"message",
                                           {{"role", "assistant"},
                                            {"content", nullptr},
                                            {"tool_calls",
                                             json::array({{{"id", "c1"},
                                                           {"type", "function"},
                                                           {"function",
                                                            {{"name", "mcp_h_get_script"},
                                                             {"arguments", json{{"script", kHang}}.dump()}}}}})}}}}})}}
                          .dump());
    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = "Gemma-4-E4B-it-GGUF";
    cfg.silentMode = true;
    cfg.streaming = false;
    cfg.llmRetries = 0;
    cfg.maxTurnSeconds = 1.5;  // the model call and the reconnect both fit; the hung call does not
    McpTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("h", hostileConfig(log, {{"command", hostileCommandWithoutShell()}})));

    // The server exits after this reply, so the turn's call finds it gone and reconnects first.
    agent.toolRegistry().executeTool("mcp_h_get_script", {{"script", {{{"reply", json::object()}}, {{"exit", 0}}}}});
    ASSERT_EQ(log.pids().size(), 1u);
    const long first = log.pids().front();
    ASSERT_TRUE(testsupport::waitUntil([&] { return processExited(first); }, "the server to exit"));

    const json r = agent.processQuery("run it");
    EXPECT_EQ(r.value("stop_reason", ""), "time_limit_reached") << r.dump();
    std::string told;
    for (const auto& m : agent.history()) {
        if (m.role == MessageRole::TOOL) told += m.content;
    }
    EXPECT_EQ(log.pids().size(), 2u) << "the call did not reconnect first";
    EXPECT_TRUE(contains(told, "Stopped waiting for MCP 'tools/call'")) << told;
    EXPECT_TRUE(contains(told, "time_limit_reached")) << told;
    EXPECT_TRUE(contains(told, "the user did not stop it")) << told;
    EXPECT_FALSE(contains(told, "failed after reconnect")) << told;
}

TEST(MCPAgentLivenessTest, AWithheldMcpToolIsNamedAndNotCounted) {
    ServerLog log("agent-withheld");
    ProgressConsole* console = nullptr;
    auto agent = makeAgent(&console);
    agent->toolRegistry().withholdTools({"mcp_h_get_*"}, false);
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log)));
    EXPECT_FALSE(agent->toolRegistry().hasTool("mcp_h_get_script"));
    std::string infos;
    for (const auto& line : console->infos()) infos += line + "\n";
    EXPECT_TRUE(contains(infos, "withheld mcp_h_get_script")) << infos;
    EXPECT_TRUE(contains(infos, "Connected to MCP server 'h' with 0 tools")) << infos;

    ServerLog log2("agent-counted");
    ProgressConsole* console2 = nullptr;
    auto agent2 = makeAgent(&console2);
    ASSERT_TRUE(agent2->connectMcpServer("h", hostileConfig(log2)));
    std::string infos2;
    for (const auto& line : console2->infos()) infos2 += line + "\n";
    EXPECT_TRUE(contains(infos2, "Connected to MCP server 'h' with 1 tools")) << infos2;
    EXPECT_FALSE(contains(infos2, "withheld")) << infos2;
}

TEST(MCPAgentLivenessTest, AReconnectKeepsTheServersOwnTimeout) {
    ServerLog log("agent-timeout");
    auto agent = makeAgent();
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log, {{"timeout", 1}})));
    for (int i = 0; i < 2; ++i) {
        const auto start = Clock::now();
        const json result = agent->toolRegistry().executeTool("mcp_h_get_script", {{"script", kHang}});
        EXPECT_TRUE(contains(result.dump(), "within 1s")) << "call " << i;
        EXPECT_LT(secondsSince(start), 8.0) << "call " << i << " ran on the 30 s default";
    }
}

TEST(MCPAgentLivenessTest, ProgressReachesTheConsoleClippedAndWithoutControlCharacters) {
    ServerLog log("agent-progress");
    ProgressConsole* console = nullptr;
    auto agent = makeAgent(&console);
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log)));
    const json gap = {{"sleep_ms", 300}};
    const json script = json::array(
        {{{"progress", {{"own_token", true}, {"params", {{"progress", 2}, {"total", 5}, {"message", "Indexing"}}}}}},
         gap,
         {{"progress", {{"own_token", true},
                        {"params", {{"progress", "x"}, {"message", "\x1b[2Jboom\nnext " + std::string(500, 'a')}}}}}},
         gap,
         {{"progress", {{"own_token", true}, {"params", {{"progress", 7}}}}}},
         gap,
         {{"progress", {{"own_token", true}, {"params", json::object()}}}},
         {{"reply", json::object()}}});
    agent->toolRegistry().executeTool("mcp_h_get_script", {{"script", script}});
    const std::vector<std::string> lines = console->progress();
    ASSERT_EQ(lines.size(), 4u);
    EXPECT_EQ(lines[0], "mcp|h: Indexing (2/5)");
    EXPECT_EQ(lines[1].find('\x1b'), std::string::npos);
    EXPECT_EQ(lines[1].find('\n'), std::string::npos);
    EXPECT_LT(lines[1].size(), 260u);
    EXPECT_EQ(lines[2], "mcp|h: 7");
    EXPECT_EQ(lines[3], "mcp|h: working");
}

// ---- HTTP: timeout, cancel, progress ----

namespace {
/// An MCP endpoint whose tools/call answers slowly over SSE, as scripted per test.
class SlowMcpHttpServer {
public:
    std::atomic<int> progressEvents{0};  // sent every progressGapMs before the reply
    std::atomic<int> progressGapMs{400};
    std::atomic<int> holdMs{0};          // silence before anything is sent

    SlowMcpHttpServer() : server_(std::make_unique<httplib::Server>()) {
        server_->Post("/mcp", [this](const httplib::Request& req, httplib::Response& res) { handle(req, res); });
        port_ = server_->bind_to_any_port("127.0.0.1");
        if (port_ <= 0) throw std::runtime_error("SlowMcpHttpServer: bind failed");
        thread_ = std::thread([this] { server_->listen_after_bind(); });
        EXPECT_TRUE(testsupport::waitListening(*server_));
    }
    ~SlowMcpHttpServer() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            stopping_ = true;
        }
        cv_.notify_all();
        server_->stop();
        if (thread_.joinable()) thread_.join();
    }
    std::string url() const { return "http://127.0.0.1:" + std::to_string(port_) + "/mcp"; }
    std::vector<json> seen() {
        std::lock_guard<std::mutex> lock(mu_);
        return seen_;
    }
    /// The requestIds of every notifications/cancelled received, waiting up to 3 s for the first.
    std::vector<json> cancelledIds() {
        std::unique_lock<std::mutex> lock(mu_);
        cv_.wait_for(lock, std::chrono::seconds(3), [this] { return !cancelled_.empty(); });
        return cancelled_;
    }

private:
    void handle(const httplib::Request& req, httplib::Response& res) {
        const json body = json::parse(req.body, nullptr, false);
        {
            std::lock_guard<std::mutex> lock(mu_);
            seen_.push_back(body);
            if (body.value("method", "") == "notifications/cancelled") cancelled_.push_back(body["params"]["requestId"]);
        }
        cv_.notify_all();
        if (!body.contains("id")) {
            res.status = 202;
            return;
        }
        const std::string method = body.value("method", "");
        if (method != "tools/call") {
            res.set_content(json{{"jsonrpc", "2.0"}, {"id", body["id"]},
                                 {"result", {{"protocolVersion", "2025-06-18"}, {"capabilities", json::object()}}}}
                                .dump(),
                            "application/json");
            return;
        }
        const json token = body["params"].value("_meta", json::object()).value("progressToken", json());
        const json id = body["id"];
        res.set_chunked_content_provider("text/event-stream", [this, id, token](size_t, httplib::DataSink& sink) {
            if (waitOrStop(holdMs)) return false;
            for (int i = 1; i <= progressEvents; ++i) {
                json params = {{"progress", i}};
                if (!token.is_null()) params["progressToken"] = token;
                const std::string event =
                    "data: " + json{{"jsonrpc", "2.0"}, {"method", "notifications/progress"}, {"params", params}}.dump() +
                    "\n\n";
                if (!sink.write(event.data(), event.size())) return false;
                if (waitOrStop(progressGapMs)) return false;
            }
            const std::string reply =
                "data: " + json{{"jsonrpc", "2.0"}, {"id", id}, {"result", {{"done", true}}}}.dump() + "\n\n";
            sink.write(reply.data(), reply.size());
            sink.done();
            return true;
        });
    }
    /// True when the server is shutting down.
    bool waitOrStop(int ms) {
        std::unique_lock<std::mutex> lock(mu_);
        return cv_.wait_for(lock, std::chrono::milliseconds(ms), [this] { return stopping_; });
    }

    std::unique_ptr<httplib::Server> server_;
    std::thread thread_;
    int port_ = 0;
    std::mutex mu_;
    std::condition_variable cv_;
    bool stopping_ = false;
    std::vector<json> seen_;
    std::vector<json> cancelled_;
};

json toolCall() { return {{"name", "work"}, {"arguments", json::object()}}; }
}  // namespace

// The read timeout is per socket read, so it bounds silence, not the whole call: a server
// that keeps an SSE stream moving outlives it. (Answers the open question in gap 1.)
TEST(MCPHttpLivenessTest, TheHttpTimeoutIsResetByEverySseEvent) {
    SlowMcpHttpServer server;
    server.progressEvents = 6;
    server.progressGapMs = 400;
    HttpTransport transport(server.url(), {}, 1, false);
    ASSERT_TRUE(transport.connect());
    const json reply = transport.sendRequest("tools/call", toolCall());
    EXPECT_EQ(reply["result"]["done"], true) << "2.4 s of events outlived the 1 s timeout";
}

TEST(MCPHttpLivenessTest, HttpProgressIsSurfacedForItsOwnTokenOnly) {
    SlowMcpHttpServer server;
    server.progressEvents = 3;
    server.progressGapMs = 10;
    HttpTransport transport(server.url(), {}, 5, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("tools/call", toolCall());
    EXPECT_FALSE(server.seen().back()["params"].contains("_meta"));

    std::vector<json> seen;
    transport.setProgressCallback([&](const json& p) { seen.push_back(p); });
    transport.sendRequest("tools/call", toolCall());
    EXPECT_EQ(server.seen().back()["params"]["_meta"]["progressToken"], "gaia-1");
    ASSERT_EQ(seen.size(), 3u);
    EXPECT_EQ(seen[2]["progress"], 3);
}

TEST(MCPHttpLivenessTest, ATimedOutHttpCallNamesItsIdAndTheServerIsToldToCancel) {
    SlowMcpHttpServer server;
    server.holdMs = 4000;
    HttpTransport transport(server.url(), {}, 1, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("initialize", json::object());
    try {
        transport.sendRequest("tools/call", toolCall());
        FAIL() << "a silent server must time out";
    } catch (const MCPCancelledError&) {
        FAIL() << "a timeout is not a cancel";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "request id 1"));
        EXPECT_TRUE(contains(e.what(), "may still have run"));
        EXPECT_TRUE(contains(e.what(), "notifications/cancelled"));
    }
    const auto ids = server.cancelledIds();
    ASSERT_EQ(ids.size(), 1u);
    EXPECT_EQ(ids[0], 1);
    EXPECT_TRUE(transport.isConnected());
}

TEST(MCPHttpLivenessTest, HttpCancelReturnsPromptlyAndTellsTheServer) {
    SlowMcpHttpServer server;
    server.holdMs = 10000;
    HttpTransport transport(server.url(), {}, 60, false);
    ASSERT_TRUE(transport.connect());
    transport.setCancelCheck(cancelAfterMs(300));
    const auto start = Clock::now();
    try {
        transport.sendRequest("tools/call", toolCall());
        FAIL() << "the call must end on cancel";
    } catch (const MCPCancelledError& e) {
        EXPECT_TRUE(contains(e.what(), "request id 0"));
    }
    EXPECT_LT(secondsSince(start), 2.5) << "cancel must not wait for the blocked read on Windows";
    const auto ids = server.cancelledIds();
    ASSERT_EQ(ids.size(), 1u);
    EXPECT_EQ(ids[0], 0);
}

TEST(MCPHttpLivenessTest, StressHttpCancelThenTheTransportStillWorks) {
    SlowMcpHttpServer server;
    server.holdMs = 5000;
    HttpTransport transport(server.url(), {}, 60, false);
    ASSERT_TRUE(transport.connect());
    constexpr int kRounds = 15;
    for (int i = 0; i < kRounds; ++i) {
        transport.setCancelCheck(cancelAfterMs(i % 3 * 50));
        const auto start = Clock::now();
        EXPECT_THROW(transport.sendRequest("tools/call", toolCall()), MCPCancelledError) << i;
        EXPECT_LT(secondsSince(start), 2.5) << i;
    }
    EXPECT_EQ(server.cancelledIds().size(), static_cast<size_t>(kRounds));
    transport.setCancelCheck(nullptr);
    server.holdMs = 0;
    EXPECT_EQ(transport.sendRequest("tools/call", toolCall())["result"]["done"], true);
}

// ---- Review fixes ----

TEST(MCPProgressTest, ProgressCannotKeepAStdioCallAliveForever) {
    ServerLog log("total-stdio");
    StdioTransport transport(hostileCommand(), {log.path()}, 1, false);
    transport.setProgressCallback([](const json&) {});
    transport.setTotalCallLimitForTest(std::chrono::milliseconds(700));  // in place of 10x the 1 s timeout
    ASSERT_TRUE(transport.connect());
    json forever = json::array();
    for (int i = 0; i < 100; ++i) {
        forever.push_back({{"sleep_ms", 100}});
        forever.push_back({{"progress", {{"own_token", true}, {"params", {{"progress", i}}}}}});
    }
    forever.push_back({{"reply", json::object()}});
    const auto start = Clock::now();
    try {
        transport.sendRequest("tools/call", call(forever));
        FAIL() << "a call that only ever reports progress must still end";
    } catch (const detail::StdioTimeout& e) {
        EXPECT_EQ(e.limit, std::chrono::milliseconds(700));
        EXPECT_TRUE(contains(e.what(), "0.7s limit on one call")) << e.what();
    }
    EXPECT_LT(secondsSince(start), 5.0) << "the 100 reports would take 10 s";
    EXPECT_FALSE(transport.isConnected());
}

TEST(MCPHttpLivenessTest, AStreamCannotKeepAnHttpCallAliveForever) {
    SlowMcpHttpServer server;
    server.progressEvents = 100;
    server.progressGapMs = 100;
    HttpTransport transport(server.url(), {}, 1, false);
    transport.setTotalCallLimitForTest(std::chrono::milliseconds(700));  // in place of 10x the 1 s timeout
    ASSERT_TRUE(transport.connect());
    const auto start = Clock::now();
    try {
        transport.sendRequest("tools/call", toolCall());
        FAIL() << "a stream that never answers must still end";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "0.7s limit on one call")) << e.what();
        EXPECT_TRUE(contains(e.what(), "request id 0"));
    }
    EXPECT_LT(secondsSince(start), 5.0) << "the 100 events would take 10 s";
    const auto ids = server.cancelledIds();
    ASSERT_EQ(ids.size(), 1u);
    EXPECT_EQ(ids[0], 0);
}

TEST(MCPHostileServerTest, AnEndlessLineStopsTheServerAt64MB) {
    ServerLog log("endless");
    StdioTransport transport(hostileCommand(), {log.path()}, 30, false);
    ASSERT_TRUE(transport.connect());
    try {
        transport.sendRequest("tools/call", call(json::array({{{"garbage_bytes", 70 << 20}}})));
        FAIL() << "a line past 64 MB must not be buffered";
    } catch (const std::runtime_error& e) {
        EXPECT_TRUE(contains(e.what(), "over 64 MB without a newline"));
    }
    EXPECT_FALSE(transport.isConnected());
}

TEST(MCPCancelTest, AStdioCancelSendsTheServerNothing) {
    // The server is killed at once; a write first could block on a server that stopped reading.
    ServerLog log("no-notice");
    StdioTransport transport(hostileCommand(), {log.path()}, 30, false);
    ASSERT_TRUE(transport.connect());
    transport.setCancelCheck(cancelAfterMs(200));
    EXPECT_THROW(transport.sendRequest("tools/call", call(kHang)), MCPCancelledError);
    for (const auto& line : log.lines()) EXPECT_EQ(line.find("notifications/cancelled"), std::string::npos) << line;
}

TEST(MCPAgentLivenessTest, AStopLeftFromTheLastTurnDoesNotFailTheNextConnect) {
    ServerLog log("stale-stop");
    auto agent = makeAgent();
    agent->setCancelCheck([] { return true; });
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log)));
    EXPECT_TRUE(agent->toolRegistry().hasTool("mcp_h_get_script"));
}

TEST(MCPAgentLivenessTest, AProgressFloodBecomesAFewConsoleLines) {
    ServerLog log("agent-flood");
    ProgressConsole* console = nullptr;
    auto agent = makeAgent(&console);
    ASSERT_TRUE(agent->connectMcpServer("h", hostileConfig(log)));
    const json script = json::array(
        {{{"repeat", 5000}, {"progress", {{"own_token", true}, {"params", {{"progress", 1}}}}}},
         {{"reply", json::object()}}});
    const auto start = Clock::now();
    agent->toolRegistry().executeTool("mcp_h_get_script", {{"script", script}});
    const size_t allowed = static_cast<size_t>(secondsSince(start) / 0.25) + 2;
    EXPECT_GE(console->progress().size(), 1u);
    EXPECT_LE(console->progress().size(), allowed);
}

// ---- One server entry, read in one place: progress lines and alwaysAllow ----

namespace {
/// A transport that is never connected; a test fires the progress callback the client gave it.
class ProgressOnlyTransport : public MCPTransport {
public:
    bool connect() override { return false; }
    void disconnect() override {}
    json sendRequest(const std::string&, const json&) override { return json::object(); }
    bool isConnected() const override { return false; }
    void report(const json& params) { onProgress_(params); }
};

/// The line MCPClient makes of one progress report from a server named `server`.
std::string progressLine(const json& params, const std::string& server = "srv") {
    auto transport = std::make_unique<ProgressOnlyTransport>();
    ProgressOnlyTransport* wire = transport.get();
    MCPClient client(server, std::move(transport));
    std::string line = "(none)";
    client.setProgressLineCallback([&line](const std::string& text) { line = text; });
    wire->report(params);
    return line;
}
}  // namespace

TEST(MCPProgressLineTest, NamesTheServerTheMessageAndTheCount) {
    EXPECT_EQ(progressLine({{"progress", 2}, {"total", 5}, {"message", "Indexing"}}), "srv: Indexing (2/5)");
    EXPECT_EQ(progressLine({{"progress", 7}}), "srv: 7");
    EXPECT_EQ(progressLine({{"progress", 0.5}, {"message", "Half"}}), "srv: Half (0.5)");
    EXPECT_EQ(progressLine(json::object()), "srv: working");
    EXPECT_EQ(progressLine({{"progress", "x"}, {"total", nullptr}, {"message", 7}}), "srv: working");
}

TEST(MCPProgressLineTest, HiddenAndControlCharactersAreWrittenAsCodes) {
    // A right-to-left override, a zero-width space, an escape and a line break, as approval cards code them.
    const std::string line =
        progressLine({{"message", "safe\xE2\x80\xAE" "evil\xE2\x80\x8B\x1b[2J\nnext"}});
    EXPECT_EQ(line, "srv: safe[U+202E]evil[U+200B][U+001B][2J[U+000A]next");
}

TEST(MCPProgressLineTest, ALongMessageIsClippedOnACharacterBoundary) {
    std::string message;
    for (int i = 0; i < 400; ++i) message += "\xC3\xA9";  // 800 bytes of two-byte characters
    const std::string line = progressLine({{"message", message}});
    EXPECT_LE(line.size(), 5u + 200u);
    EXPECT_EQ(line.size() % 2, 1u) << "\"srv: \" plus whole two-byte characters";
    // A megabyte of escapes costs a clip, not a megabyte of coding.
    EXPECT_LE(progressLine({{"message", std::string(1 << 20, '\x1b')}}).size(), 5u + 200u);
}

TEST(MCPProgressLineTest, AFloodOfReportsIsOneLineEvery250Ms) {
    auto transport = std::make_unique<ProgressOnlyTransport>();
    ProgressOnlyTransport* wire = transport.get();
    MCPClient client("srv", std::move(transport));
    std::atomic<int> lines{0};
    client.setProgressLineCallback([&lines](const std::string&) { ++lines; });
    const auto start = Clock::now();
    std::vector<std::thread> threads;
    for (int t = 0; t < 4; ++t) {
        threads.emplace_back([wire] {
            for (int i = 0; i < 5000; ++i) wire->report({{"progress", i}});
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_GE(lines.load(), 1);
    EXPECT_LE(lines.load(), static_cast<int>(secondsSince(start) / 0.25) + 2);
}

TEST(MCPProgressLineFuzz, AnyParamsMakeOneShortPrintableLine) {
    std::mt19937 rng(20261203);
    const auto randomText = [&rng] {
        std::string s(rng() % 600, '\0');
        for (char& ch : s) ch = static_cast<char>(rng() % 256);
        return s;
    };
    const auto randomValue = [&]() -> json {
        switch (rng() % 8) {
        case 0: return nullptr;
        case 1: return static_cast<long long>(rng()) - (1LL << 30);
        case 2: return std::ldexp(static_cast<double>(rng()), static_cast<int>(rng() % 200) - 100);
        case 3: return rng() % 2 == 0;
        case 4: return json::array({1, "x"});
        case 5: return json{{"nested", randomText()}};
        default: return randomText();
        }
    };
    for (int i = 0; i < 3000; ++i) {
        json params = json::object();
        if (rng() % 4) params["message"] = randomValue();
        if (rng() % 4) params["progress"] = randomValue();
        if (rng() % 4) params["total"] = randomValue();
        if (rng() % 8 == 0) params["progressToken"] = randomValue();
        const std::string line = progressLine(params);
        ASSERT_EQ(line.rfind("srv:", 0), 0u) << i;
        ASSERT_LE(line.size(), 300u) << i;
        for (unsigned char ch : line) ASSERT_TRUE(ch >= 0x20 && ch != 0x7f) << i << ": " << static_cast<int>(ch);
    }
}

TEST(MCPAlwaysAllowConfigTest, ReadsTheGlobsAndRefusesAnythingElse) {
    EXPECT_TRUE(mcpAlwaysAllow("s", json::object()).empty());
    EXPECT_TRUE(mcpAlwaysAllow("s", "not an object").empty());
    EXPECT_EQ(mcpAlwaysAllow("s", {{"alwaysAllow", {"get_*", "list"}}}), (std::vector<std::string>{"get_*", "list"}));
    EXPECT_TRUE(mcpAlwaysAllow("s", {{"alwaysAllow", json::array()}}).empty());

    const auto refused = [](const json& value, const std::string& says) {
        try {
            mcpAlwaysAllow("files", {{"alwaysAllow", value}});
            ADD_FAILURE() << value.dump() << " was accepted";
        } catch (const std::invalid_argument& e) {
            EXPECT_TRUE(contains(e.what(), "MCP server 'files'")) << e.what();
            EXPECT_TRUE(contains(e.what(), says)) << e.what();
            EXPECT_TRUE(contains(e.what(), "Fix the entry in your MCP config.")) << e.what();
        }
    };
    refused("get_*", "must be an array");
    refused(true, "must be an array");
    refused({{"get", true}}, "must be an array");
    refused(json::array({"ok", 7}), "\"alwaysAllow\"[1] must be a tool name or glob, got number");
    refused(json::array({nullptr}), "[0] must be a tool name or glob, got null");
    refused(json::array({""}), "[0] is empty");
    refused(json::array({std::string(257, 'a')}), "[0] is 257 characters long");
    EXPECT_NO_THROW(mcpAlwaysAllow("s", {{"alwaysAllow", {std::string(256, 'a')}}}));
}

#ifdef _WIN32
TEST(MCPCancelTest, StoppingAStdioServerEndsWhatItStarted) {
    ServerLog log("grandchild");
    const std::string pidFile = (fs::path(log.path()).parent_path() / "sleeper.pid").string();
    StdioTransport transport(hostileCommand(), {log.path()}, 10, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("tools/call", call(json::array({{{"spawn_sleeper", pidFile}}, {{"reply", json::object()}}})));
    long sleeper = 0;
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(pidFile);
            in >> sleeper;
            return sleeper != 0;
        },
        "the server to start its grandchild"));
    ASSERT_TRUE(processAlive(sleeper));
    transport.setCancelCheck([] { return true; });
    EXPECT_THROW(transport.sendRequest("tools/call", call(kHang)), MCPCancelledError);
    EXPECT_TRUE(testsupport::waitUntil([&] { return !processAlive(sleeper); }, "the server's grandchild to exit"))
        << "the server's child " << sleeper << " outlived it";
}
#endif

#ifndef _WIN32
// A server started through a wrapper (npx -> node) is the wrapper's child, not ours:
// stopping only the direct child would leave it running.
TEST(MCPCancelTest, StoppingAStdioServerStartedByAWrapperEndsTheWholeGroup) {
    ServerLog log("wrapper");
    const fs::path dir = fs::path(log.path()).parent_path();
    const std::string pidFile = (dir / "grandchild.pid").string();
    const fs::path wrapper = dir / "wrapper.sh";
    {
        std::ofstream out(wrapper);
        out << "#!/bin/sh\n"
               "sleep 300 </dev/null >/dev/null 2>&1 &\n"
               "echo $! > \"$1\"\n"
               "\"$2\" \"$3\"\n";
    }
    StdioTransport transport("/bin/sh", {wrapper.string(), pidFile, MCP_HOSTILE_SERVER_BIN, log.path()}, 10, false);
    ASSERT_TRUE(transport.connect());
    transport.sendRequest("tools/call", call(json::array({{{"reply", json::object()}}})));
    long grandchild = 0;
    ASSERT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(pidFile);
            in >> grandchild;
            return grandchild != 0;
        },
        "the wrapper to start its grandchild"));
    ASSERT_TRUE(processAlive(grandchild));
    transport.setCancelCheck([] { return true; });
    EXPECT_THROW(transport.sendRequest("tools/call", call(kHang)), MCPCancelledError);
    // Orphans are reaped by init, so give that a moment.
    std::vector<long> watched = log.pids();
    watched.push_back(grandchild);
    std::vector<long> alive;
    EXPECT_TRUE(testsupport::waitUntil(
        [&] {
            alive.clear();
            for (long pid : watched) {
                if (processAlive(pid)) alive.push_back(pid);
            }
            return alive.empty();
        },
        "the server and everything it started to exit"));
    for (long pid : alive) ADD_FAILURE() << "process " << pid << " outlived the server (grandchild " << grandchild << ")";
}

namespace {

// Starts the hostile server behind a wrapper whose background `body` is the "real" server,
// stops it mid-call, and returns how long the stop took. `grandchild` gets the body's pid.
std::chrono::milliseconds stopWrappedServer(ServerLog& log, const std::string& tag, const std::string& body,
                                            long& grandchild) {
    const fs::path dir = fs::path(log.path()).parent_path();
    const std::string pidFile = (dir / (tag + ".pid")).string();
    const fs::path wrapper = dir / (tag + ".sh");
    {
        std::ofstream out(wrapper);
        out << "#!/bin/sh\nFLAG=\"$4\"\n( " << body << " ) </dev/null >/dev/null 2>&1 &\n"
            << "echo $! > \"$1\"\nexec \"$2\" \"$3\"\n";
    }
    StdioTransport transport(
        "/bin/sh", {wrapper.string(), pidFile, MCP_HOSTILE_SERVER_BIN, log.path(), (dir / (tag + ".flag")).string()}, 10,
        false);
    EXPECT_TRUE(transport.connect());
    transport.sendRequest("tools/call", call(json::array({{{"reply", json::object()}}})));
    grandchild = 0;
    EXPECT_TRUE(testsupport::waitUntil(
        [&] {
            std::ifstream in(pidFile);
            in >> grandchild;
            return grandchild != 0;
        },
        "the wrapper to start its grandchild"));
    transport.setCancelCheck([] { return true; });
    const auto start = std::chrono::steady_clock::now();
    EXPECT_THROW(transport.sendRequest("tools/call", call(kHang)), MCPCancelledError);
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start);
}

::testing::AssertionResult goneSoon(long pid) {
    return testsupport::waitUntil([pid] { return !processAlive(pid); }, "process " + std::to_string(pid) + " to exit");
}

} // namespace

// The wrapper exits at once on SIGTERM; the real server behind it must still get time to finish.
TEST(MCPCancelTest, AWrappedServerGetsItsGraceAfterTheWrapperExits) {
    long grandchild = 0;
    ServerLog log("graceful");
    const auto took = stopWrappedServer(
        log, "graceful", "trap 'sleep 0.6; echo flushed > \"$FLAG\"; exit 0' TERM; while :; do sleep 0.05; done",
        grandchild);
    EXPECT_TRUE(fs::exists(fs::path(log.path()).parent_path() / "graceful.flag"))
        << "the real server was killed before it could finish";
    EXPECT_TRUE(goneSoon(grandchild));
    EXPECT_LT(took.count(), 4000) << "a server that finished kept the stop waiting";
}

// A server that ignores SIGTERM is killed when the grace runs out.
TEST(MCPCancelTest, AWrappedServerThatIgnoresTheStopIsKilledAfterTheGrace) {
    long grandchild = 0;
    ServerLog log("stubborn");
    const auto took = stopWrappedServer(log, "stubborn", "trap '' TERM; while :; do sleep 1; done", grandchild);
    EXPECT_TRUE(goneSoon(grandchild)) << "process " << grandchild << " survived the stop";
    EXPECT_GE(took.count(), 4000) << "it was not given its grace";
    EXPECT_LT(took.count(), 9000);
}
#endif
