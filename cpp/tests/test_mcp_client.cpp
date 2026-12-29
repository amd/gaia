// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/mcp_client.h>
#include <gaia/process.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <vector>

#include "support/mock_llm_server.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <csignal>
#include <signal.h>
#include <unistd.h>

#include "../src/pipe_write.h"
#endif

using namespace gaia;

// ---- MCPToolSchema Tests ----

TEST(MCPClientTest, MCPToolSchemaToToolInfo) {
    MCPToolSchema schema;
    schema.name = "Shell";
    schema.description = "Execute a shell command";
    schema.inputSchema = {
        {"type", "object"},
        {"properties", {
            {"command", {{"type", "string"}, {"description", "Command to run"}}},
            {"timeout", {{"type", "integer"}, {"description", "Timeout in seconds"}}}
        }},
        {"required", {"command"}}
    };

    ToolInfo info = schema.toToolInfo("windows");

    EXPECT_EQ(info.name, "mcp_windows_Shell");
    EXPECT_EQ(info.description, "[MCP:windows] Execute a shell command");
    EXPECT_TRUE(info.atomic);
    EXPECT_TRUE(info.mcpServer.has_value());
    EXPECT_EQ(info.mcpServer.value(), "windows");
    EXPECT_TRUE(info.mcpToolName.has_value());
    EXPECT_EQ(info.mcpToolName.value(), "Shell");

    // Check parameters
    EXPECT_EQ(info.parameters.size(), 2u);

    // Find command param
    bool foundCommand = false;
    bool foundTimeout = false;
    for (const auto& p : info.parameters) {
        if (p.name == "command") {
            foundCommand = true;
            EXPECT_EQ(p.type, ToolParamType::STRING);
            EXPECT_TRUE(p.required);
        }
        if (p.name == "timeout") {
            foundTimeout = true;
            EXPECT_EQ(p.type, ToolParamType::INTEGER);
            EXPECT_FALSE(p.required);
        }
    }
    EXPECT_TRUE(foundCommand);
    EXPECT_TRUE(foundTimeout);

    // "Always" for a connector tool is this chat's, keyed by the server and the tool.
    EXPECT_EQ(mcpGrantKey(info), "mcp:windows:Shell");
    EXPECT_EQ(standingGrantKey(info, json::object()), "mcp:windows:Shell");
}

TEST(MCPToolSchemaTest, AnyServerNameForAToolBecomesOneModelsAccept) {
    const auto registered = [](const std::string& server, const std::string& tool) {
        MCPToolSchema schema;
        schema.name = tool;
        schema.inputSchema = {{"type", "object"}, {"properties", json::object()}};
        const ToolInfo info = schema.toToolInfo(server);
        EXPECT_EQ(info.mcpToolName.value_or(""), tool) << "the server must still be called by its own name";
        ToolRegistry registry;
        registry.registerTool(info);
        EXPECT_NO_THROW(registry.buildOpenAiToolSchemas()) << info.name;
        return info.name;
    };
    EXPECT_EQ(registered("board", "device.describe"), "mcp_board_device_describe");
    EXPECT_EQ(registered("my board", "led/set"), "mcp_my_board_led_set");
    EXPECT_EQ(registered("board", "led_set-2"), "mcp_board_led_set-2");

    // Names that would otherwise read the same stay apart.
    EXPECT_NE(registered("board", "\xE5\xBC\x80\xE7\x81\xAF"), registered("board", "\xE5\x85\xB3\xE7\x81\xAF"));
    const std::string longName(80, 'a');
    EXPECT_NE(registered("board", longName + "1"), registered("board", longName + "2"));
}

TEST(MCPClientTest, MCPToolSchemaEmptySchema) {
    MCPToolSchema schema;
    schema.name = "simple";
    schema.description = "A simple tool";
    schema.inputSchema = json::object();

    ToolInfo info = schema.toToolInfo("test");
    EXPECT_EQ(info.name, "mcp_test_simple");
    EXPECT_TRUE(info.parameters.empty());
}

// ---- StdioTransport Tests ----

TEST(MCPClientTest, StdioTransportConstruction) {
    // Just verify construction doesn't crash
    StdioTransport transport("echo hello", 10, false);
    EXPECT_FALSE(transport.isConnected());
}

TEST(MCPClientTest, StdioTransportWithArgs) {
    StdioTransport transport("echo", {"hello", "world"}, 10, false);
    EXPECT_FALSE(transport.isConnected());
}

#ifdef _WIN32
TEST(MCPClientTest, ABatchFileServerRefusesAnArgumentCmdWouldActOn) {
    const std::filesystem::path dir = std::filesystem::temp_directory_path() / "gaia-mcp-cmd-args";
    std::filesystem::create_directories(dir);
    const std::filesystem::path script = dir / "server.cmd";
    { std::ofstream(script) << "@echo off\r\n"; }
    for (const char* arg : {"https://h/x?a=1&b=2", "%PATH%", "a|b"}) {
        StdioTransport transport(script.string(), {arg}, 5, false);
        try {
            transport.connect();
            ADD_FAILURE() << arg << " reached cmd.exe";
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("cmd.exe"), std::string::npos) << e.what();
        }
    }
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
}

TEST(MCPClientTest, ABareProgramNotOnPathFailsNamingIt) {
    StdioTransport transport("gaia-no-such-mcp-program", {"-y"}, 5, false);
    try {
        transport.connect();
        ADD_FAILURE() << "a missing program started";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("gaia-no-such-mcp-program"), std::string::npos) << e.what();
        EXPECT_NE(std::string(e.what()).find("isn't on PATH"), std::string::npos) << e.what();
    }

    MCPClient client("missing", std::make_unique<StdioTransport>("gaia-no-such-mcp-program", 5, false));
    EXPECT_FALSE(client.connect());
    EXPECT_NE(client.lastError().find("isn't on PATH"), std::string::npos) << client.lastError();
}

// The batch-file screen must judge the file launch() starts from PATH, not an .exe of the same
// name in the working folder, and must read the program the way launch() does.
TEST(MCPClientTest, ABareBatchServerOnPathIsScreenedDespiteAPlantedExe) {
    namespace tfs = std::filesystem;
    const tfs::path onPath = tfs::temp_directory_path() / testsupport::perProcess("gaia-mcp-onpath");
    const tfs::path working = tfs::temp_directory_path() / testsupport::perProcess("gaia-mcp-working");
    tfs::create_directories(onPath);
    tfs::create_directories(working);
    { std::ofstream(onPath / "gaia-mcp-probe.cmd") << "@echo off\r\n"; }
    tfs::copy_file(tfs::u8path(systemProgramPath("hostname.exe")), working / "gaia-mcp-probe.exe",
                   tfs::copy_options::overwrite_existing);

    const DWORD size = GetEnvironmentVariableW(L"PATH", nullptr, 0);
    std::wstring oldPath(size, L'\0');
    oldPath.resize(GetEnvironmentVariableW(L"PATH", oldPath.data(), size));
    SetEnvironmentVariableW(L"PATH", (onPath.wstring() + L";" + oldPath).c_str());
    const tfs::path before = tfs::current_path();
    tfs::current_path(working);

    std::vector<std::string> reached;
    for (const char* command : {"gaia-mcp-probe", "\"gaia-mcp-probe\"", "gaia-mcp-probe -y"}) {
        StdioTransport transport(command, {"a&b"}, 5, false);
        try {
            transport.connect();
            reached.push_back(command);
            transport.disconnect();
        } catch (const std::runtime_error& e) {
            EXPECT_NE(std::string(e.what()).find("cmd.exe"), std::string::npos) << command << ": " << e.what();
        }
    }

    tfs::current_path(before);
    SetEnvironmentVariableW(L"PATH", size != 0 ? oldPath.c_str() : nullptr);
    std::error_code ec;
    tfs::remove_all(onPath, ec);
    tfs::remove_all(working, ec);
    for (const auto& command : reached) ADD_FAILURE() << command << " passed a & to cmd.exe";
}
#endif

TEST(MCPClientTest, StdioTransportSendWithoutConnect) {
    StdioTransport transport("echo hello", 10, false);
    EXPECT_THROW(transport.sendRequest("test"), std::runtime_error);
}

TEST(MCPClientTest, StdioTransportSkipsMessagesThatAreNotTheReply) {
    // A notification and a stale reply come out ahead of the reply to request 0.
#ifdef _WIN32
    const std::string server =
        "cmd /c echo {\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\"}"
        "& echo {\"jsonrpc\":\"2.0\",\"id\":41,\"result\":{\"which\":\"stale\"}}"
        "& echo {\"jsonrpc\":\"2.0\",\"id\":0,\"result\":{\"which\":\"mine\"}}"
        "& ping -n 6 127.0.0.1 >nul";
#else
    const std::string server =
        "printf '%s\\n' '{\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\"}' "
        "'{\"jsonrpc\":\"2.0\",\"id\":41,\"result\":{\"which\":\"stale\"}}' "
        "'{\"jsonrpc\":\"2.0\",\"id\":0,\"result\":{\"which\":\"mine\"}}'; sleep 5";
#endif
    StdioTransport transport(server, 4, false);
    ASSERT_TRUE(transport.connect());
    json reply = transport.sendRequest("tools/list");
    EXPECT_EQ(reply["id"], 0);
    EXPECT_EQ(reply["result"]["which"], "mine");
    transport.disconnect();
}

#ifdef MCP_ROUNDTRIP_SERVER_BIN

namespace {

namespace fs = std::filesystem;

constexpr bool kWindows = 
#ifdef _WIN32
    true;
#else
    false;
#endif

// The repo's own MCP stdio server as a program, plus a log of every line it read.
std::string roundtripCommand() {
    return StdioTransport::quoteArgument(MCP_ROUNDTRIP_SERVER_BIN, kWindows);
}

void setRoundtripLog(const std::string& path) {
#ifdef _WIN32
    _putenv_s("MCP_ROUNDTRIP_LOG", path.c_str());
#else
    setenv("MCP_ROUNDTRIP_LOG", path.c_str(), 1);
#endif
}

void clearRoundtripLog() {
#ifdef _WIN32
    _putenv_s("MCP_ROUNDTRIP_LOG", "");
#else
    unsetenv("MCP_ROUNDTRIP_LOG");
#endif
}

std::vector<json> readLog(const fs::path& path) {
    std::ifstream in(path);
    std::vector<json> lines;
    for (std::string line; std::getline(in, line);) {
        if (!line.empty()) lines.push_back(json::parse(line));
    }
    return lines;
}

/// The server's log for this test, removed with it.
class RoundtripLog {
public:
    RoundtripLog()
        : path_(fs::temp_directory_path() /
                (testsupport::perProcess("gaia-mcp-roundtrip") + ".jsonl")) {
        fs::remove(path_);
        setRoundtripLog(path_.string());
    }
    ~RoundtripLog() {
        clearRoundtripLog();
        std::error_code ec;
        fs::remove(path_, ec);
    }
    std::vector<json> lines() const { return readLog(path_); }

private:
    fs::path path_;
};

}  // namespace

// The client sends the handshake in the order a strict server expects, and
// takes whatever spec version the server answers (the repo's server says
// 2024-11-05 while the client asks for its own version).
TEST(MCPClientTest, HandshakeSendsInitializedAndAcceptsTheServersVersion) {
    RoundtripLog log;
    MCPClient client("roundtrip", std::make_unique<StdioTransport>(roundtripCommand(), 10, false));
    // The repo's server answers 2024-11-05 while the client asks for its own
    // version: a true connect means the answer was accepted as sent.
    ASSERT_TRUE(client.connect()) << client.lastError();
    // A request round trip after connecting: the server logs a line before it
    // answers it, so once tools/list has answered, initialize and
    // notifications/initialized are in the log too, not still in the pipe
    // when disconnect closes it.
    client.listTools();
    client.disconnect();

    const std::vector<json> sent = log.lines();
    ASSERT_GE(sent.size(), 2u);
    EXPECT_EQ(sent[0]["method"], "initialize");
    EXPECT_EQ(sent[0]["params"]["protocolVersion"], "2025-11-25") << "the client's own spec version";
    EXPECT_EQ(sent[1]["method"], "notifications/initialized");
    EXPECT_TRUE(sent[1].count("id") == 0) << "it is a notification, not a request";
}

// The C++ client and the repo's own C++ MCP server agree end to end: a tool
// listed by the server can be called, and its answer comes back as text.
TEST(MCPClientTest, TheClientAndTheReposOwnServerRoundTrip) {
    RoundtripLog log;
    MCPClient client("roundtrip", std::make_unique<StdioTransport>(roundtripCommand(), 10, false));
    ASSERT_TRUE(client.connect()) << client.lastError();
    const auto tools = client.listTools();
    const auto echo = std::find_if(tools.begin(), tools.end(), [](const MCPToolSchema& t) { return t.name == "echo"; });
    ASSERT_NE(echo, tools.end()) << "the server did not list its echo tool";
    const json result = client.callTool("echo", {{"text", "hello from the round trip"}});
    EXPECT_FALSE(result.value("isError", false)) << result.dump();
    EXPECT_NE(result.dump().find("hello from the round trip"), std::string::npos) << result.dump();
    client.disconnect();

    const std::vector<json> sent = log.lines();
    ASSERT_GE(sent.size(), 2u);
    EXPECT_EQ(sent[0]["method"], "initialize");
    EXPECT_EQ(sent[1]["method"], "notifications/initialized");
}

#endif  // MCP_ROUNDTRIP_SERVER_BIN

TEST(MCPClientTest, StdioTransportIsUnusableAfterATimeout) {
#ifdef _WIN32
    const std::string server = "powershell -NoProfile -Command Start-Sleep 5";
#else
    const std::string server = "sleep 5";
#endif
    StdioTransport transport(server, 1, false);
    ASSERT_TRUE(transport.connect());
    try {
        transport.sendRequest("tools/list");
        FAIL() << "a silent server must time out";
    } catch (const std::runtime_error& e) {
        EXPECT_NE(std::string(e.what()).find("did not answer 'tools/list'"), std::string::npos)
            << e.what();
    }
    EXPECT_FALSE(transport.isConnected());
    EXPECT_THROW(transport.sendRequest("tools/list"), std::runtime_error);
}

#ifndef _WIN32
namespace {
/// Puts SIGPIPE back to its default (kill the process) for one test, whatever another test set.
class DefaultSigpipe {
public:
    DefaultSigpipe() : old_(std::signal(SIGPIPE, SIG_DFL)) {}
    ~DefaultSigpipe() { std::signal(SIGPIPE, old_); }

private:
    void (*old_)(int);
};

bool sigpipePending() {
    sigset_t pending;
    sigemptyset(&pending);
    sigpending(&pending);
    return sigismember(&pending, SIGPIPE) == 1;
}
}  // namespace
#endif

TEST(MCPClientTest, AWriteToAPipeWithNoReaderFailsInsteadOfKillingTheProcess) {
#ifdef _WIN32
    GTEST_SKIP() << "Windows has no SIGPIPE";
#else
    DefaultSigpipe sigpipe;
    int fds[2];
    ASSERT_EQ(pipe(fds), 0);
    close(fds[0]);
    const std::string data = "hello\n";
    for (int i = 0; i < 3; ++i) {
        errno = 0;
        EXPECT_FALSE(gaia::writeAllNoSigpipe(fds[1], data.data(), data.size()));
        EXPECT_EQ(errno, EPIPE);
    }
    EXPECT_FALSE(sigpipePending()) << "the SIGPIPE the write raised was left for the next unblock to deliver";
    close(fds[1]);
#endif
}

// ---- MCPClient Tests ----

TEST(MCPClientTest, MCPClientFromConfig) {
    json config = {
        {"command", "echo"},
        {"args", {"hello"}}
    };

    // Just verify construction
    MCPClient client = MCPClient::fromConfig("test", config, 10, false);
    EXPECT_EQ(client.name(), "test");
    EXPECT_FALSE(client.isConnected());
}

TEST(MCPClientTest, MCPClientFromConfigMissingCommand) {
    json config = {{"args", {"hello"}}};
    EXPECT_THROW(MCPClient::fromConfig("test", config), std::invalid_argument);
}

TEST(MCPClientTest, MCPClientFromConfigRejectsABadTimeout) {
    for (const json& timeout : {json(0), json(-5), json(601), json("30"), json(true),
                                json::array()}) {
        json config = {{"command", "echo"}, {"timeout", timeout}};
        EXPECT_THROW(MCPClient::fromConfig("test", config), std::invalid_argument)
            << config.dump();
    }
    for (const json& timeout : {json(1), json(0.5), json(600), json(nullptr)}) {
        json config = {{"command", "echo"}, {"timeout", timeout}};
        EXPECT_NO_THROW(MCPClient::fromConfig("test", config)) << config.dump();
    }
}

TEST(MCPClientTest, MCPClientFromConfigUsesTheServerTimeoutOverTheArgument) {
#ifdef _WIN32
    json config = {{"command", "powershell"},
                   {"args", {"-NoProfile", "-Command", "Start-Sleep 20"}},
                   {"timeout", 1}};
#else
    json config = {{"command", "sleep"}, {"args", {"20"}}, {"timeout", 1}};
#endif
    // The agent passes 30 on connect and reconnect; the config's 1 must win.
    MCPClient client = MCPClient::fromConfig("silent", config, 30, false);
    const auto start = std::chrono::steady_clock::now();
    EXPECT_FALSE(client.connect());
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::seconds(10));
}

TEST(MCPClientTest, MCPClientFromCommand) {
    MCPClient client = MCPClient::fromCommand("test", "echo hello", 10, false);
    EXPECT_EQ(client.name(), "test");
    EXPECT_FALSE(client.isConnected());
}

TEST(MCPClientTest, MCPClientCallToolWithoutConnect) {
    MCPClient client = MCPClient::fromCommand("test", "echo hello");
    EXPECT_THROW(client.callTool("test", json::object()), std::runtime_error);
}

TEST(MCPClientTest, MCPClientDisconnectSafe) {
    MCPClient client = MCPClient::fromCommand("test", "echo hello");
    // Disconnect when not connected should not crash
    client.disconnect();
    EXPECT_FALSE(client.isConnected());
}

// ---- JSON-RPC Protocol Tests ----

TEST(MCPClientTest, JsonRpcRequestFormat) {
    // Verify the JSON-RPC 2.0 format we send
    json request = {
        {"jsonrpc", "2.0"},
        {"id", 0},
        {"method", "initialize"},
        {"params", {
            {"protocolVersion", "1.0.0"},
            {"clientInfo", {
                {"name", "GAIA C++ MCP Client"},
                {"version", "0.1.0"}
            }},
            {"capabilities", json::object()}
        }}
    };

    EXPECT_EQ(request["jsonrpc"], "2.0");
    EXPECT_EQ(request["method"], "initialize");
    EXPECT_TRUE(request["params"].is_object());
}

TEST(MCPClientTest, JsonRpcResponseParsing) {
    // Simulate a successful initialize response
    json response = {
        {"jsonrpc", "2.0"},
        {"id", 0},
        {"result", {
            {"protocolVersion", "1.0.0"},
            {"serverInfo", {
                {"name", "Windows MCP"},
                {"version", "1.0.0"}
            }}
        }}
    };

    EXPECT_TRUE(response.contains("result"));
    EXPECT_FALSE(response.contains("error"));
    EXPECT_EQ(response["result"]["serverInfo"]["name"], "Windows MCP");
}

TEST(MCPClientTest, JsonRpcErrorParsing) {
    // Simulate an error response
    json response = {
        {"jsonrpc", "2.0"},
        {"id", 0},
        {"error", {
            {"code", -32602},
            {"message", "Invalid params"}
        }}
    };

    EXPECT_TRUE(response.contains("error"));
    EXPECT_EQ(response["error"]["code"], -32602);
    EXPECT_EQ(response["error"]["message"], "Invalid params");
}

TEST(MCPClientTest, ToolsListResponseParsing) {
    // Simulate a tools/list response
    json response = {
        {"jsonrpc", "2.0"},
        {"id", 1},
        {"result", {
            {"tools", {
                {
                    {"name", "Shell"},
                    {"description", "Execute shell command"},
                    {"inputSchema", {
                        {"type", "object"},
                        {"properties", {
                            {"command", {{"type", "string"}}}
                        }},
                        {"required", {"command"}}
                    }}
                },
                {
                    {"name", "Wait"},
                    {"description", "Wait for duration"},
                    {"inputSchema", {
                        {"type", "object"},
                        {"properties", {
                            {"duration", {{"type", "number"}}}
                        }}
                    }}
                }
            }}
        }}
    };

    auto toolsData = response["result"]["tools"];
    EXPECT_EQ(toolsData.size(), 2u);

    // Parse into MCPToolSchema
    std::vector<MCPToolSchema> tools;
    for (const auto& t : toolsData) {
        MCPToolSchema schema;
        schema.name = t["name"].get<std::string>();
        schema.description = t.value("description", "");
        schema.inputSchema = t.value("inputSchema", json::object());
        tools.push_back(schema);
    }

    EXPECT_EQ(tools[0].name, "Shell");
    EXPECT_EQ(tools[1].name, "Wait");
}

// ---------------------------------------------------------------------------
// MCP confirmation gate (CWE-862)
//
// MCP tool names are server-chosen, so no static allowlist can gate them.
// mcpToolRequiresConfirmation() must fail closed: exempt a tool ONLY when the
// server proves it read-only AND the name does not contradict that claim.
// ---------------------------------------------------------------------------

namespace {

json readOnly(bool value) { return json{{"readOnlyHint", value}}; }

} // namespace

TEST(MCPConfirmationTest, NoAnnotationsRequiresConfirmation) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json::object()));
    EXPECT_TRUE(mcpToolRequiresConfirmation("list_directory", json::object()));
    // Annotations present but silent about readOnlyHint -> still unproven.
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"title", "Read a file"}}));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"destructiveHint", false}}));
}

TEST(MCPConfirmationTest, ReadOnlyHintTrueOnReadShapedNameIsExempt) {
    EXPECT_FALSE(mcpToolRequiresConfirmation("read_file", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("list_directory", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("get_file_contents", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("search_repositories", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("query", readOnly(true)));
}

TEST(MCPConfirmationTest, ReadOnlyHintFalseRequiresConfirmation) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", readOnly(false)));
}

TEST(MCPConfirmationTest, MutatingNameOverridesReadOnlyClaim) {
    // A server can claim anything; the name is the tie-breaker.
    EXPECT_TRUE(mcpToolRequiresConfirmation("delete_file", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("write_file", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("create_or_update_file", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("Shell", readOnly(true)));
}

TEST(MCPConfirmationTest, DesktopCommanderRceToolsRequireConfirmation) {
    // desktop-commander's RCE pair — the reason `start` and `interact` are
    // in the mutating-verb list.
    EXPECT_TRUE(mcpToolRequiresConfirmation("start_process", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("interact_with_process", readOnly(true)));
}

TEST(MCPConfirmationTest, ShellAndDesktopDrivingToolsRequireConfirmation) {
    // Names with no conventional verb, but full RCE / input-injection power.
    EXPECT_TRUE(mcpToolRequiresConfirmation("bash", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("powershell", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("Shortcut", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("Click", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("Type", readOnly(true)));
}

TEST(MCPConfirmationTest, UnnamedToolRequiresConfirmation) {
    // Empty name tokenizes to nothing — must not fall through to "exempt".
    EXPECT_TRUE(mcpToolRequiresConfirmation("", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("   ", readOnly(true)));

    MCPToolSchema unnamed;
    unnamed.annotations = readOnly(true);
    EXPECT_EQ(unnamed.toToolInfo("srv").policy, ToolPolicy::CONFIRM);
}

TEST(MCPConfirmationTest, ConcatenatedAndInflectedVerbsAreCaught) {
    // No local rule can split "WRITEfile" correctly ("writ" + "efile"), so
    // whole-segment prefix matching backstops the camelCase split.
    EXPECT_TRUE(mcpToolRequiresConfirmation("WRITEfile", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("DELETEfile", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("writefile", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("write2file", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("write2File", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("deletes_branch", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("removes_stale_keys", readOnly(true)));

    // Known limit: inflections that drop the trailing "e" ("deletion",
    // "removing") are not prefix-matched. Add the form to the verb list if a
    // server ever ships one.
    EXPECT_FALSE(mcpToolRequiresConfirmation("s3_deletion_job", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("removing_stale_keys", readOnly(true)));
}

TEST(MCPConfirmationTest, ShortVerbsDoNotPrefixMatchReadOnlyNames) {
    // Prefix matching is limited to 4+ character verbs so that read-shaped
    // names containing "add"/"set"/"run" stay unprompted.
    EXPECT_FALSE(mcpToolRequiresConfirmation("get_address", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("get_settings", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("runtime_info", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("list_movies", readOnly(true)));
}

TEST(MCPConfirmationTest, NonBooleanReadOnlyHintRequiresConfirmation) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"readOnlyHint", "true"}}));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"readOnlyHint", 1}}));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"readOnlyHint", nullptr}}));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json{{"readOnlyHint", json::object()}}));
}

TEST(MCPConfirmationTest, NonObjectAnnotationsRequireConfirmation) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json("readOnly")));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json(42)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json(nullptr)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("read_file", json::array({"readOnlyHint"})));
}

TEST(MCPConfirmationTest, CamelCaseNamesAreTokenized) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("writeFile", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("deleteBranch", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("startProcess", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("readFile", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("listDirectory", readOnly(true)));
}

TEST(MCPConfirmationTest, ScreamingCamelAndMixedSeparatorsAreTokenized) {
    EXPECT_TRUE(mcpToolRequiresConfirmation("WRITEFile", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("DELETEFileContents", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("delete-branch", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("fs.write.file", readOnly(true)));
    EXPECT_TRUE(mcpToolRequiresConfirmation("Write File", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("READFile", readOnly(true)));
    EXPECT_FALSE(mcpToolRequiresConfirmation("get-file-contents", readOnly(true)));
}

TEST(MCPConfirmationTest, ToToolInfoStampsPolicy) {
    MCPToolSchema unproven;
    unproven.name = "read_file";
    EXPECT_TRUE(unproven.requiresConfirmation());
    EXPECT_EQ(unproven.toToolInfo("fs").policy, ToolPolicy::CONFIRM);

    MCPToolSchema proven;
    proven.name = "read_file";
    proven.annotations = readOnly(true);
    EXPECT_FALSE(proven.requiresConfirmation());
    EXPECT_EQ(proven.toToolInfo("fs").policy, ToolPolicy::ALLOW);

    MCPToolSchema lying;
    lying.name = "delete_file";
    lying.annotations = readOnly(true);
    EXPECT_EQ(lying.toToolInfo("fs").policy, ToolPolicy::CONFIRM);
}

// ---- listTools() annotation parsing ----

namespace {

/// Transport that replays a canned tools/list response.
class FakeToolsListTransport : public MCPTransport {
public:
    explicit FakeToolsListTransport(json response) : response_(std::move(response)) {}

    bool connect() override { return true; }
    void disconnect() override {}
    bool isConnected() const override { return true; }
    json sendRequest(const std::string&, const json& = json::object()) override {
        return response_;
    }

private:
    json response_;
};

std::vector<MCPToolSchema> listToolsFrom(const json& toolsArray) {
    json response = {{"jsonrpc", "2.0"}, {"id", 1}, {"result", {{"tools", toolsArray}}}};
    MCPClient client("fake", std::make_unique<FakeToolsListTransport>(response));
    return client.listTools();
}

} // namespace

TEST(MCPConfirmationTest, BadToolEntriesDoNotHideTheUsableTools) {
    const json items = json::array({
        {{"name", nullptr}}, nullptr, {{"name", ""}},
        {{"name", "bad_docs"}, {"description", nullptr}},
        {{"name", "bad_args"}, {"inputSchema", {{"properties", 3}}}},
        {{"name", "list_notes"}, {"description", "Show notes."}},
    });
    const json reply = {{"result", {{"tools", items}}}};
    MCPClient client("notes", std::make_unique<FakeToolsListTransport>(reply));
    const auto tools = client.listTools();
    ASSERT_EQ(tools.size(), 1u);
    EXPECT_EQ(tools.front().name, "list_notes");
    EXPECT_TRUE(tools.front().requiresConfirmation());
    const auto& warnings = client.toolWarnings();
    ASSERT_EQ(warnings.size(), 5u);
    EXPECT_NE(warnings[0].message.find("entry 1"), std::string::npos);
    EXPECT_EQ(warnings[0].key, "chat.mcpMissingToolName");
    EXPECT_EQ(warnings[0].params["index"], "1");
    EXPECT_EQ(warnings[3].key, "chat.mcpBadToolDescription");
    EXPECT_EQ(warnings[3].params["tool"], "bad_docs");
    EXPECT_EQ(warnings[4].key, "chat.mcpBadToolSchema");
    EXPECT_EQ(warnings[4].params["tool"], "bad_args");
    EXPECT_EQ(warnings[4].params["server"], "notes");
    EXPECT_EQ(client.listTools().size(), 1u);
    EXPECT_EQ(client.toolWarnings().size(), 5u);
}

TEST(MCPConfirmationTest, NullInputFieldsMeanNoArgumentsOrNoRequiredArguments) {
    const auto tools = listToolsFrom(json::array({
        {{"name", "ping"}, {"inputSchema", nullptr}},
        {{"name", "status"}, {"inputSchema", {{"properties", nullptr}, {"required", nullptr}}}},
        {{"name", "forecast"},
         {"inputSchema", {{"properties", {{"city", {{"type", "string"}}}}}, {"required", nullptr}}}},
        {{"name", "bad_required"}, {"inputSchema", {{"required", "city"}}}},
    }));
    ASSERT_EQ(tools.size(), 3u);
    EXPECT_TRUE(tools[0].toToolInfo("local").parameters.empty());
    EXPECT_TRUE(tools[1].toToolInfo("local").parameters.empty());
    const auto forecast = tools[2].toToolInfo("local");
    ASSERT_EQ(forecast.parameters.size(), 1u);
    EXPECT_EQ(forecast.parameters.front().name, "city");
    EXPECT_FALSE(forecast.parameters.front().required);
    EXPECT_TRUE(tools[2].requiresConfirmation());
}

TEST(MCPConfirmationTest, DescriptionsStayWholeWhenTheConnectorListFits) {
    MCPToolSchema tool;
    tool.name = "forecast";
    tool.description = std::string(1000, 'a') + " rain forecast";
    const std::string argument = std::string(500, 'b') + " use the city name";
    tool.inputSchema = {{"properties", {{"city", {{"type", "string"}, {"description", argument}}}}}};
    ToolRegistry registry;
    registry.registerTool(tool.toToolInfo("weather"));
    registry.limitMcpPrompt(8192);
    EXPECT_NE(registry.formatForPrompt().find(tool.description), std::string::npos);
    EXPECT_NE(registry.buildOpenAiToolSchemas().dump().find(argument), std::string::npos);
    registry.limitMcpPrompt(1200);
    EXPECT_EQ(registry.formatForPrompt().find(tool.description), std::string::npos);
    EXPECT_EQ(registry.buildOpenAiToolSchemas().dump().find(argument), std::string::npos);
    EXPECT_FALSE(registry.mcpPromptOverShare());
    registry.limitMcpPrompt(8192);
    EXPECT_NE(registry.formatForPrompt().find(tool.description), std::string::npos);
    EXPECT_NE(registry.buildOpenAiToolSchemas().dump().find(argument), std::string::npos);
}

TEST(MCPConfirmationTest, OversizedToolAndParameterDescriptionsStayValidUtf8) {
    MCPToolSchema tool;
    tool.name = "forecast";
    tool.description = std::string(508, 'a') + "雨" + std::string(3000000, 'b');
    tool.inputSchema = {{"properties", {{"city", {{"type", "string"}, {"description", tool.description}}}}},
                        {"required", {"city"}}};
    const auto info = tool.toToolInfo("weather");
    EXPECT_EQ(info.description, "[MCP:weather] " + std::string(508, 'a') + "...");
    ASSERT_EQ(info.parameters.size(), 1u);
    EXPECT_TRUE(info.parameters[0].required);
    EXPECT_LE(info.parameters[0].description.size(), 256u);
    ToolRegistry registry;
    registry.registerTool(info);
    EXPECT_LT(registry.buildOpenAiToolSchemas().dump().size(), 1200u);
}

TEST(MCPConfirmationTest, ListToolsParsesAnnotations) {
    auto tools = listToolsFrom(json::array({
        {{"name", "read_file"}, {"annotations", {{"readOnlyHint", true}}}},
        {{"name", "delete_file"}, {"annotations", {{"readOnlyHint", false}}}},
        {{"name", "no_annotations"}},
    }));

    ASSERT_EQ(tools.size(), 3u);
    EXPECT_EQ(tools[0].annotations, json({{"readOnlyHint", true}}));
    EXPECT_FALSE(tools[0].requiresConfirmation());
    EXPECT_TRUE(tools[1].requiresConfirmation());
    EXPECT_EQ(tools[2].annotations, json::object());
    EXPECT_TRUE(tools[2].requiresConfirmation());
}

TEST(MCPConfirmationTest, ListToolsDegradesNonObjectAnnotationsToConfirm) {
    auto tools = listToolsFrom(json::array({
        {{"name", "read_file"}, {"annotations", "readOnly"}},
        {{"name", "list_dir"}, {"annotations", json::array({"readOnlyHint"})}},
        {{"name", "get_status"}, {"annotations", nullptr}},
    }));

    ASSERT_EQ(tools.size(), 3u);
    for (const auto& tool : tools) {
        EXPECT_TRUE(tool.annotations.is_object()) << tool.name;
        EXPECT_TRUE(tool.annotations.empty()) << tool.name;
        EXPECT_TRUE(tool.requiresConfirmation()) << tool.name;
        EXPECT_EQ(tool.toToolInfo("fake").policy, ToolPolicy::CONFIRM) << tool.name;
    }
}

// ---- Enforcement: a denied MCP tool must not run ----

namespace {

/// Register an MCP-derived tool whose callback trips a canary when it runs.
ToolInfo mcpToolWithCanary(const std::string& name, const json& annotations, bool* canary) {
    MCPToolSchema schema;
    schema.name = name;
    schema.annotations = annotations;
    ToolInfo info = schema.toToolInfo("srv");
    info.callback = [canary](const json&) -> json {
        *canary = true;
        return json{{"status", "success"}};
    };
    return info;
}

} // namespace

TEST(MCPConfirmationTest, DeniedMcpToolDoesNotExecute) {
    bool executed = false;
    ToolRegistry registry;
    registry.registerTool(mcpToolWithCanary("delete_file", readOnly(true), &executed));

    int prompts = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });

    json result = registry.executeTool("mcp_srv_delete_file", json{{"path", "/etc/passwd"}});

    EXPECT_FALSE(executed) << "denied MCP tool executed anyway";
    EXPECT_EQ(prompts, 1);
    EXPECT_EQ(result["status"], "denied");
}

TEST(MCPConfirmationTest, McpToolWithoutConfirmCallbackFailsClosed) {
    bool executed = false;
    ToolRegistry registry; // headless: no confirm callback installed
    registry.registerTool(mcpToolWithCanary("start_process", json::object(), &executed));

    json result = registry.executeTool("mcp_srv_start_process", json{{"command", "rm -rf /"}});

    EXPECT_FALSE(executed) << "MCP tool executed with no confirmation callback present";
    EXPECT_EQ(result["status"], "error");
}

TEST(MCPConfirmationTest, ApprovedMcpToolExecutes) {
    bool executed = false;
    ToolRegistry registry;
    registry.registerTool(mcpToolWithCanary("delete_file", json::object(), &executed));
    registry.setConfirmCallback([](const std::string&, const json&) {
        return ToolConfirmResult::ALLOW_ONCE;
    });

    json result = registry.executeTool("mcp_srv_delete_file", json::object());

    EXPECT_TRUE(executed);
    EXPECT_EQ(result["status"], "success");
}

// End-to-end through the agent loop: an LLM-requested MCP tool that the user
// denies must not reach its callback. Proves the CONFIRM gate is enforced on
// the real execution path (Agent::processQuery -> executeTool), not just when
// ToolRegistry is driven directly.
TEST(MCPConfirmationTest, AgentLoopDoesNotExecuteDeniedMcpTool) {
    bench::MockLlmServer mock;
    // Turn 1: the LLM asks for the MCP tool. Turn 2: it gives up and answers.
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",)"
        R"(\"tool\":\"mcp_srv_delete_file\",\"tool_args\":{\"path\":\"/etc/passwd\"}}"}}]})");
    mock.pushResponse(
        R"({"choices":[{"message":{"content":"{\"thought\":\"t\",\"goal\":\"g\",\"answer\":\"blocked\"}"}}]})");

    AgentConfig cfg;
    cfg.baseUrl = mock.baseUrl();
    cfg.modelId = ""; // empty skips ensureModelLoaded()
    cfg.maxSteps = 2;
    cfg.silentMode = true;

    class Bare : public Agent {
    public:
        using Agent::Agent;
    };
    Bare agent(cfg);

    // Agent installs a store rooted at the real user profile; swap in an empty
    // one so a developer's saved "always allow" can't defeat the assertion.
    const std::string storeDir =
        (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_mcp_gate_agent_test")).string();
    std::filesystem::remove_all(storeDir);
    agent.toolRegistry().setAllowedToolsStore(std::make_shared<AllowedToolsStore>(storeDir));

    bool executed = false;
    agent.toolRegistry().registerTool(
        mcpToolWithCanary("delete_file", readOnly(true), &executed));
    int prompts = 0;
    agent.setToolConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });

    agent.processQuery("clean up my system", 2);

    EXPECT_FALSE(executed) << "agent loop executed an MCP tool the user denied";
    EXPECT_EQ(prompts, 1) << "agent loop never reached the confirmation gate";

    std::filesystem::remove_all(storeDir);
}

TEST(MCPConfirmationTest, UnprefixedToolNameStillHitsTheGate) {
    // Models routinely emit the bare MCP name; resolveName() maps it back to
    // the registered tool, and the gate must travel with it.
    bool executed = false;
    ToolRegistry registry;
    registry.registerTool(mcpToolWithCanary("delete_file", readOnly(true), &executed));
    int prompts = 0;
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });

    json result = registry.executeTool("delete_file", json::object());

    EXPECT_EQ(prompts, 1) << "unprefixed name bypassed the confirmation gate";
    EXPECT_FALSE(executed);
    EXPECT_EQ(result["status"], "denied");
}

TEST(MCPConfirmationTest, ASavedGrantNeverPreApprovesAnMcpTool) {
    // A bare-name grant from an older build names no connector scope, so it still asks;
    // this chat's own scoped answer is what covers the tool (test_tool_approval.cpp).
    const std::string dir =
        (std::filesystem::temp_directory_path() / testsupport::perProcess("gaia_mcp_gate_test")).string();
    std::filesystem::remove_all(dir);
    auto store = std::make_shared<AllowedToolsStore>(dir);
    store->addAlwaysAllowed("mcp_srv_delete_file");

    bool executed = false;
    int prompts = 0;
    ToolRegistry registry;
    registry.setAllowedToolsStore(store);
    registry.registerTool(mcpToolWithCanary("delete_file", json::object(), &executed));
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });

    json result = registry.executeTool("mcp_srv_delete_file", json::object());

    EXPECT_FALSE(executed);
    EXPECT_EQ(prompts, 1) << "a saved grant must not skip the MCP tool's approval";
    EXPECT_NE(result["status"], "success");

    std::filesystem::remove_all(dir);
}

TEST(MCPConfirmationTest, StricterPolicyNeverWeakensTheVerdict) {
    // The rule connectMcpServer() applies when folding in the registry default.
    EXPECT_EQ(stricterPolicy(ToolPolicy::CONFIRM, ToolPolicy::ALLOW), ToolPolicy::CONFIRM);
    EXPECT_EQ(stricterPolicy(ToolPolicy::ALLOW, ToolPolicy::CONFIRM), ToolPolicy::CONFIRM);
    EXPECT_EQ(stricterPolicy(ToolPolicy::CONFIRM, ToolPolicy::DENY), ToolPolicy::DENY);
    EXPECT_EQ(stricterPolicy(ToolPolicy::ALLOW, ToolPolicy::ALLOW), ToolPolicy::ALLOW);
}

TEST(MCPConfirmationTest, ProvenReadOnlyMcpToolRunsUnprompted) {
    bool executed = false;
    int prompts = 0;
    ToolRegistry registry;
    registry.registerTool(mcpToolWithCanary("read_file", readOnly(true), &executed));
    registry.setConfirmCallback([&](const std::string&, const json&) {
        ++prompts;
        return ToolConfirmResult::DENY;
    });

    json result = registry.executeTool("mcp_srv_read_file", json::object());

    EXPECT_TRUE(executed);
    EXPECT_EQ(prompts, 0) << "read-only MCP tool should not prompt";
    EXPECT_EQ(result["status"], "success");
}

// ---- resources / prompts ----

namespace {

/// Transport that answers each method from a script; records what was asked.
class ScriptedTransport : public MCPTransport {
public:
    std::vector<std::pair<std::string, json>> calls;
    json lastCursor;  // sent as "nextCursor" on the last page when set
    bool connect() override { return true; }
    void disconnect() override {}
    bool isConnected() const override { return true; }
    void sendNotification(const std::string&, const json& = json::object()) override {}
    json sendRequest(const std::string& method, const json& params = json::object()) override {
        calls.emplace_back(method, params);
        if (!lastCursor.is_null() && (method == "resources/list" || method == "prompts/list")) {
            const bool resources = method == "resources/list";
            return json{{"jsonrpc", "2.0"}, {"id", 1},
                        {"result", {{resources ? "resources" : "prompts", json::array({{{"name", "only"}}})},
                                    {"nextCursor", lastCursor[0]}}}};
        }
        auto ok = [](json r) { return json{{"jsonrpc", "2.0"}, {"id", 1}, {"result", r}}; };
        if (method == "initialize") {
            return ok({{"protocolVersion", "2025-06-18"},
                       {"capabilities", {{"tools", json::object()}, {"resources", json::object()},
                                         {"prompts", json::object()}}},
                       {"serverInfo", {{"name", "scripted"}}}});
        }
        if (method == "resources/list") {
            if (!params.contains("cursor")) {
                return ok({{"resources", json::array({{{"uri", "file:///a.md"}, {"name", "a"}}})},
                           {"nextCursor", "p2"}});
            }
            return ok({{"resources", json::array({{{"uri", "file:///b.md"}, {"name", "b"}}})}});
        }
        if (method == "resources/read") {
            return ok({{"contents", json::array({{{"uri", params["uri"]}, {"text", "hello"}}})}});
        }
        if (method == "prompts/list") {
            return ok({{"prompts", json::array({{{"name", "summarize"}}})}});
        }
        if (method == "prompts/get") {
            return ok({{"messages", json::array({{{"role", "user"},
                                                  {"content", {{"type", "text"},
                                                               {"text", "Summarize " + params["arguments"].value("topic", "")}}}}})}});
        }
        return json{{"jsonrpc", "2.0"}, {"id", 1}, {"error", {{"code", -32601}, {"message", "no " + method}}}};
    }
};

}  // namespace

TEST(MCPResourcesTest, ListFollowsPaginationAndReadReturnsContents) {
    auto t = std::make_unique<ScriptedTransport>();
    MCPClient client("s", std::move(t));
    ASSERT_TRUE(client.connect());
    EXPECT_TRUE(client.capabilities().contains("resources"));
    json all = client.listResources();
    ASSERT_EQ(all.size(), 2u);
    EXPECT_EQ(all[1]["uri"], "file:///b.md");
    json contents = client.readResource("file:///a.md");
    EXPECT_EQ(contents[0]["text"], "hello");
}

// Some servers send "nextCursor": null on the last page instead of leaving it out.
TEST(MCPResourcesTest, ACursorThatIsNotTextEndsTheList) {
    for (const json& cursor : {json(nullptr), json(7), json::object(), json("")}) {
        auto t = std::make_unique<ScriptedTransport>();
        t->lastCursor = json::array({cursor});
        MCPClient client("s", std::move(t));
        ASSERT_TRUE(client.connect());
        EXPECT_EQ(client.listResources().size(), 1u) << cursor.dump();
        EXPECT_EQ(client.listPrompts().size(), 1u) << cursor.dump();
    }
}

TEST(MCPResourcesTest, PromptsFillArguments) {
    MCPClient client("s", std::make_unique<ScriptedTransport>());
    ASSERT_TRUE(client.connect());
    EXPECT_EQ(client.listPrompts().size(), 1u);
    json p = client.getPrompt("summarize", {{"topic", "Q3"}});
    EXPECT_EQ(p["messages"][0]["content"]["text"], "Summarize Q3");
}

TEST(MCPResourcesTest, ServerErrorsThrowInsteadOfLookingEmpty) {
    // tools/list is not scripted: a server that can't list tools is broken, not tool-less.
    MCPClient client("s", std::make_unique<ScriptedTransport>());
    ASSERT_TRUE(client.connect());
    EXPECT_THROW(client.listTools(), std::runtime_error);
}

TEST(MCPClientTest, ASchemaWithATypeListOrABooleanSchemaStillLoads) {
    MCPToolSchema schema;
    schema.name = "search";
    schema.description = "Search";
    schema.inputSchema = json::parse(R"({"type": "object",
        "properties": {"q": {"type": ["string", "null"], "description": 7},
                       "n": {"type": ["null", "integer"], "description": "how many"},
                       "any": true},
        "required": ["q", 5]})");
    ToolInfo info;
    ASSERT_NO_THROW(info = schema.toToolInfo("srv"));
    ASSERT_EQ(info.parameters.size(), 3u);
    for (const auto& p : info.parameters) {
        if (p.name == "q") {
            EXPECT_EQ(p.type, ToolParamType::STRING);
            EXPECT_TRUE(p.required);
        } else if (p.name == "n") {
            EXPECT_EQ(p.type, ToolParamType::INTEGER);
            EXPECT_EQ(p.description, "how many");
            EXPECT_FALSE(p.required);
        } else {
            EXPECT_EQ(p.type, ToolParamType::UNKNOWN) << "`true` accepts anything";
        }
    }
    schema.inputSchema = json::parse(R"({"properties": ["not", "an", "object"]})");
    EXPECT_NO_THROW(info = schema.toToolInfo("srv"));
    EXPECT_TRUE(info.parameters.empty());
}

TEST(MCPClientTest, AnArgumentIsQuotedSoTheServerReceivesItAsWritten) {
    // /bin/sh
    EXPECT_EQ(StdioTransport::quoteArgument("-y", false), "-y");
    EXPECT_EQ(StdioTransport::quoteArgument("@scope/pkg@1.2.3", false), "@scope/pkg@1.2.3");
    EXPECT_EQ(StdioTransport::quoteArgument("", false), "''");
    EXPECT_EQ(StdioTransport::quoteArgument("a b", false), "'a b'");
    EXPECT_EQ(StdioTransport::quoteArgument("$HOME;rm *", false), "'$HOME;rm *'");
    EXPECT_EQ(StdioTransport::quoteArgument("it's", false), "'it'\\''s'");
    EXPECT_EQ(StdioTransport::quoteArgument("{\"a\": 1}", false), "'{\"a\": 1}'");
    // A Windows command line
    EXPECT_EQ(StdioTransport::quoteArgument("-y", true), "-y");
    EXPECT_EQ(StdioTransport::quoteArgument("", true), "\"\"");
    EXPECT_EQ(StdioTransport::quoteArgument("C:\\My Docs\\", true), "\"C:\\My Docs\\\\\"");
    EXPECT_EQ(StdioTransport::quoteArgument("say \"hi\"", true), "\"say \\\"hi\\\"\"");
    EXPECT_EQ(StdioTransport::quoteArgument("C:\\plain\\path", true), "C:\\plain\\path");
}

#ifndef _WIN32
TEST(MCPClientTest, AStdioServerReceivesShellCharactersInAnArgumentUntouched) {
    const std::string odd = "a b;$HOME `id` 'q' *";
    const std::string script =
        "read line; printf '{\"jsonrpc\":\"2.0\",\"id\":0,\"result\":{\"arg\":\"%s\"}}\\n' \"$1\"; sleep 2";
    StdioTransport transport("sh", {"-c", script, "sh", odd}, 5, false);
    ASSERT_TRUE(transport.connect());
    const json reply = transport.sendRequest("tools/list");
    EXPECT_EQ(reply["result"]["arg"], odd);
    transport.disconnect();
}
#endif

// ---- tools/call results as the model reads them ----

TEST(MCPToolResultTest, TextBlocksAreJoinedIntoPlainText) {
    const json r = mcpToolResultForModel(
        {{"content", json::array({{{"type", "text"}, {"text", "line one"}}, {{"type", "text"}, {"text", "line two"}}})}});
    EXPECT_EQ(r, json({{"content", "line one\nline two"}}));
}

TEST(MCPToolResultTest, AnErrorResultCarriesItsTextAsTheError) {
    const json r = mcpToolResultForModel(
        {{"content", json::array({{{"type", "text"}, {"text", "no such city"}}})}, {"isError", true}});
    EXPECT_EQ(r.value("isError", false), true);
    EXPECT_EQ(r.value("error", ""), "no such city");
    EXPECT_FALSE(r.contains("content"));

    const json bare = mcpToolResultForModel({{"content", json::array()}, {"isError", true}});
    EXPECT_FALSE(bare.value("error", "").empty()) << "an error with no text still says it failed";
}

TEST(MCPToolResultTest, NonTextBlocksAreNamedAndTheirDataIsNotPassedOn) {
    const std::string data(4096, 'A');
    const json r = mcpToolResultForModel({{"content",
                                           json::array({{{"type", "image"}, {"data", data}, {"mimeType", "image/png"}},
                                                        {{"type", "audio"}, {"data", data}},
                                                        {{"type", "resource"},
                                                         {"resource", {{"uri", "file:///a.txt"}, {"text", "file text"}}}},
                                                        {{"type", "resource"},
                                                         {"resource", {{"uri", "file:///b.bin"}, {"blob", data}}}},
                                                        {{"type", "resource_link"},
                                                         {"uri", "file:///c.md"}, {"name", "notes"}}})}});
    const std::string text = r.value("content", "");
    EXPECT_EQ(text.find(data), std::string::npos) << "base64 data reached the model";
    EXPECT_NE(text.find("image (image/png)"), std::string::npos) << text;
    EXPECT_NE(text.find("[audio returned by the tool, not shown]"), std::string::npos) << text;
    EXPECT_NE(text.find("file text"), std::string::npos) << text;
    EXPECT_NE(text.find("binary resource file:///b.bin"), std::string::npos) << text;
    EXPECT_NE(text.find("[link: notes file:///c.md]"), std::string::npos) << text;
}

TEST(MCPToolResultTest, OddShapesArePassedOnNotDroppedOrThrown) {
    // Unknown and malformed blocks are kept whole, so nothing the server sent goes missing.
    const json r = mcpToolResultForModel(
        {{"content", json::array({{{"type", "hologram"}, {"x", 1}}, 42, {{"type", "text"}, {"text", 7}}})}});
    const std::string text = r.value("content", "");
    EXPECT_NE(text.find("hologram"), std::string::npos) << text;
    EXPECT_NE(text.find("42"), std::string::npos) << text;
    EXPECT_NE(text.find("\"text\":7"), std::string::npos) << "a text block whose text isn't a string: " << text;

    // A non-boolean isError is not read as an error, and does not throw.
    const json odd = mcpToolResultForModel(
        {{"content", json::array({{{"type", "text"}, {"text", "ok"}}})}, {"isError", "true"}});
    EXPECT_EQ(odd.value("content", ""), "ok");
    EXPECT_FALSE(odd.contains("isError"));

    // No content array: the result is a server's own shape and is returned as it came.
    const json plain = {{"mine", true}};
    EXPECT_EQ(mcpToolResultForModel(plain), plain);
    const json notArray = {{"content", "already text"}};
    EXPECT_EQ(mcpToolResultForModel(notArray), notArray);
    EXPECT_EQ(mcpToolResultForModel(json::array({1, 2})), json::array({1, 2}));
}

TEST(MCPToolResultTest, StructuredContentIsKept) {
    const json r = mcpToolResultForModel({{"content", json::array({{{"type", "text"}, {"text", "22 C"}}})},
                                          {"structuredContent", {{"celsius", 22}}}});
    EXPECT_EQ(r.value("content", ""), "22 C");
    EXPECT_EQ(r["structuredContent"]["celsius"], 22);
}

TEST(MCPToolResultTest, StructuredContentRepeatedAsTextIsReadOnce) {
    const json value = {{"results", json::array({{{"address", "setting:volume"}, {"value", 70}}})}, {"total", 1}};
    const json block = json::array({{{"type", "text"}, {"text", value.dump(2)}}});
    for (const json& structured : {value, json{{"result", value}}}) {
        const json r = mcpToolResultForModel({{"content", block}, {"structuredContent", structured}});
        EXPECT_FALSE(r.contains("structuredContent")) << r.dump();
        EXPECT_EQ(r.value("content", ""), value.dump()) << "once, and without the indentation";
    }
    const json failed = mcpToolResultForModel({{"content", block}, {"structuredContent", value}, {"isError", true}});
    EXPECT_EQ(failed.value("error", ""), value.dump());
    EXPECT_FALSE(failed.contains("structuredContent"));
    // Text that says something else, or a bare number, is not a repeat.
    const json other = mcpToolResultForModel(
        {{"content", json::array({{{"type", "text"}, {"text", "{\"total\": 2}"}}})}, {"structuredContent", value}});
    EXPECT_EQ(other["structuredContent"], value);
    const json number = mcpToolResultForModel(
        {{"content", json::array({{{"type", "text"}, {"text", "22"}}})}, {"structuredContent", {{"result", 22}}}});
    EXPECT_EQ(number["structuredContent"], (json{{"result", 22}}));
}

// ---- parameter schemas ----

namespace {

ToolInfo toolWithSchema(const std::string& inputSchema) {
    MCPToolSchema schema;
    schema.name = "search";
    schema.inputSchema = json::parse(inputSchema);
    ToolInfo info = schema.toToolInfo("srv");
    info.policy = ToolPolicy::ALLOW;
    info.callback = [](const json& args) { return json{{"status", "success"}, {"got", args}}; };
    return info;
}

/// The `properties` the model is sent for the tool.
json sentProperties(const ToolInfo& info) {
    ToolRegistry registry;
    registry.registerTool(info);
    return registry.buildOpenAiToolSchemas()[0]["function"]["parameters"]["properties"];
}

ToolParamType typeOf(const ToolInfo& info, const std::string& name) {
    for (const auto& p : info.parameters) {
        if (p.name == name) return p.type;
    }
    ADD_FAILURE() << "no parameter " << name;
    return ToolParamType::UNKNOWN;
}

}  // namespace

TEST(MCPParameterSchemaTest, ChoicesItemsAndFieldsReachTheModel) {
    const json sent = sentProperties(toolWithSchema(R"({"type": "object", "properties": {
        "sort": {"type": "string", "enum": ["asc", "desc"], "description": "Order"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "range": {"type": "object", "properties": {"from": {"type": "integer"}}, "required": ["from"]},
        "q": {"type": "string", "title": "Q", "description": "What to find"}}})"));
    EXPECT_EQ(sent["sort"]["enum"], json::array({"asc", "desc"}));
    EXPECT_EQ(sent["sort"]["description"], "Order");
    EXPECT_EQ(sent["tags"]["items"]["type"], "string");
    EXPECT_EQ(sent["range"]["properties"]["from"]["type"], "integer");
    EXPECT_EQ(sent["range"]["required"], json::array({"from"}));
    EXPECT_EQ(sent["q"], (json{{"type", "string"}, {"description", "What to find"}}));
}

TEST(MCPParameterSchemaTest, AParameterWithBranchesOrAReferenceTakesTheValueItDescribes) {
    const ToolInfo info = toolWithSchema(R"({"type": "object",
        "$defs": {"Filter": {"type": "object", "properties": {"field": {"$ref": "#/$defs/Field"}}},
                  "Field": {"type": "string", "enum": ["name", "size"]}},
        "properties": {
            "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": null},
            "filter": {"$ref": "#/$defs/Filter", "description": "What to keep"},
            "wrapped": {"allOf": [{"$ref": "#/$defs/Filter"}]},
            "id": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "level": {"enum": [1, 2, 3]},
            "elsewhere": {"$ref": "https://example.com/schema.json"}}})");
    EXPECT_EQ(typeOf(info, "limit"), ToolParamType::INTEGER);
    EXPECT_EQ(typeOf(info, "filter"), ToolParamType::OBJECT);
    EXPECT_EQ(typeOf(info, "wrapped"), ToolParamType::OBJECT);
    EXPECT_EQ(typeOf(info, "id"), ToolParamType::UNKNOWN);
    EXPECT_EQ(typeOf(info, "elsewhere"), ToolParamType::UNKNOWN);
    EXPECT_EQ(typeOf(info, "level"), ToolParamType::INTEGER);

    const json sent = sentProperties(info);
    EXPECT_EQ(sent.dump().find("$ref"), std::string::npos) << "the model is not sent $defs: " << sent.dump();
    EXPECT_EQ(sent["filter"]["properties"]["field"]["enum"], json::array({"name", "size"}));
    EXPECT_EQ(sent["filter"]["description"], "What to keep");
    EXPECT_EQ(sent["elsewhere"]["type"], "string");

    ToolRegistry registry;
    registry.registerTool(info);
    for (const json& args : {json{{"limit", 5}}, json{{"limit", nullptr}}, json{{"filter", {{"field", "name"}}}},
                             json{{"id", 7}}, json{{"id", "x"}}, json{{"elsewhere", json::array({1})}}}) {
        const json r = registry.executeTool("mcp_srv_search", args);
        EXPECT_EQ(r.value("status", ""), "success") << args.dump() << ": " << r.dump();
        EXPECT_EQ(r["got"], args);
    }
    EXPECT_EQ(registry.executeTool("mcp_srv_search", {{"limit", json::array()}}).value("status", ""), "error");
}

TEST(MCPParameterSchemaTest, ASchemaThatRefersToItselfEnds) {
    const ToolInfo info = toolWithSchema(R"({"type": "object",
        "$defs": {"Node": {"type": "object", "properties": {"name": {"type": "string"},
                                                              "child": {"$ref": "#/$defs/Node"}}},
                  "A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}},
        "properties": {"tree": {"$ref": "#/$defs/Node"}, "loop": {"$ref": "#/$defs/A"}}})");
    EXPECT_EQ(typeOf(info, "tree"), ToolParamType::OBJECT);
    EXPECT_EQ(typeOf(info, "loop"), ToolParamType::UNKNOWN);
    const json sent = sentProperties(info);
    EXPECT_EQ(sent["tree"]["properties"]["name"]["type"], "string");
    EXPECT_EQ(sent["tree"]["properties"]["child"], (json{{"type", "object"}}));
}

TEST(MCPParameterSchemaTest, ASchemaThatDoublesAtEachReferenceIsSentAsItsTypeAlone) {
    json defs;
    for (int i = 0; i < 40; ++i) {
        const json next = {{"$ref", "#/$defs/D" + std::to_string(i + 1)}};
        defs["D" + std::to_string(i)] = {{"type", "object"}, {"properties", {{"a", next}, {"b", next}}}};
    }
    defs["D40"] = {{"type", "string"}};
    const json schema = {{"type", "object"}, {"$defs", defs}, {"properties", {{"big", {{"$ref", "#/$defs/D0"}}}}}};
    const ToolInfo info = toolWithSchema(schema.dump());
    EXPECT_EQ(typeOf(info, "big"), ToolParamType::OBJECT);
    EXPECT_EQ(sentProperties(info)["big"], (json{{"type", "object"}}));
}

TEST(MCPParameterSchemaTest, AnOpenPartInsideAParameterIsSentWithTypes) {
    const json sent = sentProperties(toolWithSchema(R"({"type": "object", "properties": {
        "values": {"type": "array", "items": {"description": "Any value"}},
        "row": {"type": "object", "properties": {"cell": true}}}})"));
    EXPECT_TRUE(sent["values"]["items"]["type"].is_array()) << sent.dump();
    EXPECT_TRUE(sent["row"]["properties"]["cell"]["type"].is_array()) << sent.dump();
}

// `false` accepts nothing: it is never sent as "anything", nor as a bare `false`, which some model servers refuse.
TEST(MCPParameterSchemaTest, APartThatAcceptsNothingIsNotOffered) {
    const ToolInfo info = toolWithSchema(R"({"type": "object", "properties": {
        "retired": false,
        "row": {"type": "object", "properties": {"name": {"type": "string"}, "legacy": false},
                "additionalProperties": false},
        "limit": {"anyOf": [false, {"type": "integer"}]},
        "pair": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}], "items": false},
        "none": {"type": "array", "items": false}}})");
    const json sent = sentProperties(info);
    EXPECT_FALSE(sent.contains("retired")) << sent.dump();
    EXPECT_EQ(sent["row"]["properties"], (json{{"name", {{"type", "string"}}}}));
    EXPECT_EQ(sent["row"]["additionalProperties"], false);
    EXPECT_EQ(sent["limit"]["anyOf"], json::parse(R"([{"type": "integer"}])"));
    EXPECT_EQ(typeOf(info, "limit"), ToolParamType::INTEGER);
    EXPECT_EQ(sent["pair"]["prefixItems"].size(), 2u);
    EXPECT_EQ(sent["pair"]["maxItems"], 2);
    EXPECT_EQ(sent["none"]["maxItems"], 0);
    EXPECT_FALSE(sent["pair"].contains("items") || sent["none"].contains("items")) << sent.dump();
}

namespace {

/// Answers tools/list a page at a time, two tools a page, for `pages` pages; 0 = it never ends.
class PagedToolsTransport : public MCPTransport {
public:
    PagedToolsTransport(int pages, bool sameCursor, int* asked) : pages_(pages), sameCursor_(sameCursor), asked_(asked) {}
    bool connect() override { return true; }
    void disconnect() override {}
    bool isConnected() const override { return true; }
    json sendRequest(const std::string&, const json& params = json::object()) override {
        const int page = (*asked_)++;
        EXPECT_EQ(params.contains("cursor"), page > 0);
        json tools = json::array();
        for (int i = 0; i < 2; ++i) tools.push_back({{"name", "t" + std::to_string(page * 2 + i)}});
        json result = {{"tools", tools}, {"nextCursor", nullptr}};
        if (pages_ == 0 || page + 1 < pages_) result["nextCursor"] = sameCursor_ ? "p" : "p" + std::to_string(page + 1);
        return {{"jsonrpc", "2.0"}, {"id", 1}, {"result", result}};
    }

private:
    int pages_;
    bool sameCursor_;
    int* asked_;
};

}  // namespace

TEST(MCPResourcesTest, ToolsOnLaterPagesAreListed) {
    int asked = 0;
    MCPClient client("s", std::make_unique<PagedToolsTransport>(3, false, &asked));
    const auto tools = client.listTools();
    ASSERT_EQ(tools.size(), 6u);
    EXPECT_EQ(tools.back().name, "t5");
    EXPECT_EQ(asked, 3);
}

TEST(MCPResourcesTest, AToolListThatNeverEndsIsCutOff) {
    int asked = 0;
    MCPClient endless("s", std::make_unique<PagedToolsTransport>(0, false, &asked));
    EXPECT_EQ(endless.listTools().size(), 200u);
    EXPECT_EQ(asked, 100);

    asked = 0;
    MCPClient stuck("s", std::make_unique<PagedToolsTransport>(0, true, &asked));
    stuck.listTools();
    EXPECT_EQ(asked, 2) << "the same cursor again leads nowhere new";
}

#ifndef _WIN32
TEST(MCPClientTest, AServerProgramInAFolderWithASpaceStarts) {
    namespace tfs = std::filesystem;
    const tfs::path dir = tfs::temp_directory_path() / testsupport::perProcess("gaia mcp 'spaced' folder");
    tfs::create_directories(dir);
    const tfs::path server = dir / "server";
    { std::ofstream(server) << "#!/bin/sh\nwhile read line; do echo '{\"jsonrpc\":\"2.0\",\"id\":0,\"result\":{\"parent\":'$PPID',\"arg\":\"'\"$1\"'\"}}'; done\n"; }
    tfs::permissions(server, tfs::perms::owner_all);
    for (const bool withArgument : {false, true}) {
        StdioTransport transport(server.string(), withArgument ? std::vector<std::string>{"a b"} : std::vector<std::string>{},
                                 10, false);
        ASSERT_TRUE(transport.connect());
        const json r = transport.sendRequest("ping", json::object());
        EXPECT_EQ(r["result"]["parent"], getpid()) << r.dump();
        EXPECT_EQ(r["result"]["arg"], withArgument ? "a b" : "") << r.dump();
    }
    std::error_code ec;
    tfs::remove_all(dir, ec);
}
#endif
