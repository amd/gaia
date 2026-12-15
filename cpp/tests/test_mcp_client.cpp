// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "support/unique_temp.h"
#include <gtest/gtest.h>
#include <gaia/agent.h>
#include <gaia/mcp_client.h>
#include <gaia/process.h>
#include <gaia/security.h>
#include <gaia/tool_registry.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <vector>

#include "support/mock_llm_server.h"
#include "support/mock_mcp_tools_server.h"
#include "support/recording_console.h"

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
    // An MCP call can do something different every time, so a stored grant for its name still asks.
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
    bool connect() override { return true; }
    void disconnect() override {}
    bool isConnected() const override { return true; }
    void sendNotification(const std::string&, const json& = json::object()) override {}
    json sendRequest(const std::string& method, const json& params = json::object()) override {
        calls.emplace_back(method, params);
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
            EXPECT_EQ(p.type, ToolParamType::STRING);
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

// ---- MCP Server Instructions & Tool Allowlist Tests ----

namespace {

class McpPromptTestAgent : public Agent {
public:
    explicit McpPromptTestAgent(const AgentConfig& config) : Agent(config) {}
    void initForTest() { init(); }
    using Agent::toolRegistry;

protected:
    std::string getSystemPrompt() const override { return "You are a test agent."; }
    void registerTools() override {
        ToolInfo ping;
        ping.name = "local_ping";
        ping.description = "Local ping tool";
        ping.parameters = {
            {"target", ToolParamType::STRING, true, "Target host"},
            {"verbose", ToolParamType::BOOLEAN, false, "Verbose output"},
        };
        ping.callback = [](const json&) -> json { return {{"ok", true}}; };
        toolRegistry().registerTool(std::move(ping));
    }
};

std::string firstSystemMessage(const json& requestBody) {
    for (const auto& msg : requestBody.value("messages", json::array())) {
        if (msg.value("role", "") == "system" && msg.contains("content") && msg["content"].is_string()) {
            return msg["content"].get<std::string>();
        }
    }
    return "";
}

}  // namespace

TEST(MCPClientInstructionsTest, CapturesInitializeInstructionsAndClearsOnDisconnect) {
    bench::MockMcpToolsServer withInstr({"get_issue"}, "Use get_issue before editing.");
    MCPClient client = MCPClient::fromConfig("gh", withInstr.config());
    EXPECT_TRUE(client.instructions().empty());
    ASSERT_TRUE(client.connect());
    EXPECT_EQ(client.instructions(), "Use get_issue before editing.");
    client.disconnect();
    EXPECT_TRUE(client.instructions().empty());

    bench::MockMcpToolsServer withoutInstr({"get_issue"});
    MCPClient plain = MCPClient::fromConfig("plain", withoutInstr.config());
    ASSERT_TRUE(plain.connect());
    EXPECT_TRUE(plain.instructions().empty());
    plain.disconnect();
}

TEST(AgentMcpPromptTest, NativeToolsSkipMcpProseAndForwardInstructions) {
    bench::MockMcpToolsServer server({"get_issue", "delete_repo"}, "Always cite issue numbers.");
    bench::MockLlmServer llm;
    const std::string answer = json{{"choices", json::array({{{"message", {{"role", "assistant"}, {"content", "done"}}},
                                                               {"finish_reason", "stop"}}})}}
                                   .dump();
    llm.pushResponse(answer);

    AgentConfig cfg;
    cfg.baseUrl = llm.baseUrl();
    cfg.modelId = "Qwen3-Coder-30B-A3B-Instruct-GGUF";
    cfg.featureTier = "full";
    cfg.nativeToolCalls = NativeToolCalls::Always;
    cfg.silentMode = true;

    McpPromptTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("gh", server.config()));

    agent.processQuery("hello", 1);
    ASSERT_FALSE(llm.receivedBodies().empty());
    const json body = json::parse(llm.receivedBodies().back());
    const std::string prompt = firstSystemMessage(body);

    EXPECT_NE(prompt.find("==== AVAILABLE TOOLS ===="), std::string::npos);
    EXPECT_NE(prompt.find("- local_ping(target: string, verbose?: boolean): Local ping tool"), std::string::npos);
    EXPECT_EQ(prompt.find("mcp_gh_get_issue"), std::string::npos);
    EXPECT_EQ(prompt.find("mcp_gh_delete_repo"), std::string::npos);
    EXPECT_NE(prompt.find("==== MCP SERVER INSTRUCTIONS ====\n[gh]\nAlways cite issue numbers."), std::string::npos);

    // Native tools JSON array still includes the MCP tools.
    ASSERT_TRUE(body.contains("tools"));
    bool sawGetIssue = false;
    bool sawDeleteRepo = false;
    for (const auto& t : body["tools"]) {
        const std::string fn = t["function"].value("name", "");
        if (fn == "mcp_gh_get_issue") sawGetIssue = true;
        if (fn == "mcp_gh_delete_repo") sawDeleteRepo = true;
    }
    EXPECT_TRUE(sawGetIssue);
    EXPECT_TRUE(sawDeleteRepo);

    // On the prompt-JSON path (no native tools), MCP tool prose stays in AVAILABLE TOOLS.
    llm.pushResponse(answer);
    cfg.nativeToolCalls = NativeToolCalls::Never;
    McpPromptTestAgent promptJsonAgent(cfg);
    promptJsonAgent.initForTest();
    ASSERT_TRUE(promptJsonAgent.connectMcpServer("gh", server.config()));
    promptJsonAgent.processQuery("hello", 1);
    const std::string legacyPrompt = firstSystemMessage(json::parse(llm.receivedBodies().back()));
    EXPECT_NE(legacyPrompt.find("mcp_gh_get_issue"), std::string::npos);
    EXPECT_NE(legacyPrompt.find("==== MCP SERVER INSTRUCTIONS ====\n[gh]\nAlways cite issue numbers."),
              std::string::npos);

    // Disconnecting removes the server's instructions from the system prompt.
    agent.disconnectMcpServer("gh");
    EXPECT_EQ(agent.systemPrompt().find("==== MCP SERVER INSTRUCTIONS ===="), std::string::npos);
}

TEST(AgentMcpPromptTest, LongServerInstructionsAreCappedAt4000Bytes) {
    // 3999 ASCII bytes + a 3-byte UTF-8 character ("€") + trailing ASCII so naive substr(0, 4000) would split UTF-8.
    const std::string longInstr = std::string(3999, 'a') + "\xE2\x82\xAC" + std::string(500, 'b');
    bench::MockMcpToolsServer server({"ping"}, longInstr);

    AgentConfig cfg;
    cfg.silentMode = true;
    McpPromptTestAgent agent(cfg);
    agent.initForTest();
    ASSERT_TRUE(agent.connectMcpServer("docs", server.config()));

    const std::string prompt = agent.systemPrompt();
    const std::string marker = "==== MCP SERVER INSTRUCTIONS ====\n[docs]\n";
    const size_t pos = prompt.find(marker);
    ASSERT_NE(pos, std::string::npos);
    const size_t bodyStart = pos + marker.size();
    const size_t bodyEnd = prompt.find("\n\n", bodyStart);
    ASSERT_NE(bodyEnd, std::string::npos);
    const std::string forwarded = prompt.substr(bodyStart, bodyEnd - bodyStart);
    EXPECT_EQ(forwarded.size(), 3999u);
    EXPECT_EQ(forwarded, std::string(3999, 'a'));
}

TEST(AgentMcpToolsAllowlistTest, FiltersToolsByGlobAndRegistersAllWhenOmitted) {
    bench::MockMcpToolsServer filtered({"get_issue", "get_repo", "create_comment", "delete_repo"});
    bench::MockMcpToolsServer unfiltered({"alpha", "beta"});

    AgentConfig cfg;
    cfg.silentMode = true;
    McpPromptTestAgent agent(cfg);
    agent.initForTest();

    ASSERT_TRUE(agent.connectMcpServer(
        "gh", filtered.config({{"tools", json::array({"get_*", "create_comment"})}})));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_gh_get_issue"));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_gh_get_repo"));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_gh_create_comment"));
    EXPECT_FALSE(agent.toolRegistry().hasTool("mcp_gh_delete_repo"));

    ASSERT_TRUE(agent.connectMcpServer("all", unfiltered.config()));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_all_alpha"));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_all_beta"));
}

TEST(AgentMcpToolsAllowlistTest, RejectsNonArrayEmptyArrayAndBadEntriesBeforeConnect) {
    AgentConfig cfg;
    cfg.silentMode = true;
    McpPromptTestAgent agent(cfg);
    agent.initForTest();

    const std::vector<std::pair<json, std::string>> bad = {
        {"foo", "must be an array"},
        {json::object(), "must be an array"},
        {json::array(), "must name at least one tool"},
        {json::array({123}), "tools\"[0] must be a tool name"},
        {json::array({"get_*", 123}), "tools\"[1] must be a tool name"},
        {json::array({""}), "tools\"[0] is empty"},
        {json::array({std::string(300, 'x')}), "characters long"},
    };
    for (const auto& [value, want] : bad) {
        // Port 9 is unreachable: had validation waited for connect(), this would return false.
        const json serverCfg = {{"type", "http"}, {"url", "http://127.0.0.1:9/mcp"}, {"tools", value}};
        try {
            agent.connectMcpServer("my-server", serverCfg);
            ADD_FAILURE() << "accepted " << value.dump().substr(0, 80);
        } catch (const std::invalid_argument& e) {
            const std::string msg = e.what();
            EXPECT_NE(msg.find("MCP server 'my-server'"), std::string::npos) << msg;
            EXPECT_NE(msg.find("\"tools\""), std::string::npos) << msg;
            EXPECT_NE(msg.find(want), std::string::npos) << msg;
        }
    }
}

TEST(AgentMcpToolsAllowlistTest, WarnsWhenAllowlistPatternMatchesNoTool) {
    bench::MockMcpToolsServer server({"get_issue", "delete_repo"});

    AgentConfig cfg;
    cfg.silentMode = true;
    McpPromptTestAgent agent(cfg);
    agent.initForTest();
    bench::RecordingConsole* console = bench::RecordingConsole::attach(agent);

    ASSERT_TRUE(agent.connectMcpServer(
        "gh", server.config({{"tools", json::array({"get_*", "nonexistent_*"})}})));
    EXPECT_TRUE(agent.toolRegistry().hasTool("mcp_gh_get_issue"));
    EXPECT_FALSE(agent.toolRegistry().hasTool("mcp_gh_delete_repo"));
    ASSERT_EQ(console->warnings().size(), 1u);
    EXPECT_NE(console->warnings()[0].find("\"tools\""), std::string::npos) << console->warnings()[0];
    EXPECT_NE(console->warnings()[0].find("nonexistent_*"), std::string::npos) << console->warnings()[0];
}
