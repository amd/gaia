// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The repo's own MCP stdio server as a standalone program, for the client
// round-trip test. Every line it reads is appended to $MCP_ROUNDTRIP_LOG (when
// set) before it is handled, so a test can assert what the client sent and in
// what order: the initialize handshake, notifications/initialized, then calls.

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>

#include <nlohmann/json.hpp>

#include <gaia/agent.h>
#include <gaia/mcp_stdio_server.h>

using namespace gaia;
using json = nlohmann::json;

namespace {

class EchoAgent : public Agent {
public:
    EchoAgent() : Agent(makeConfig()) {
        toolRegistry().registerTool(
            "echo", "Echo the text back",
            [](const json& args) { return json{{"echo", args.value("text", "")}}; },
            {{"text", ToolParamType::STRING, true, "Text to echo"}});
    }

private:
    static AgentConfig makeConfig() {
        AgentConfig c;
        c.silentMode = true;
        return c;
    }
};

}  // namespace

int main() {
    EchoAgent agent;
    McpStdioServer server(agent, "roundtrip-server", "9.9.9", std::cin, std::cout);
    std::ofstream log;
    if (const char* path = std::getenv("MCP_ROUNDTRIP_LOG")) log.open(path, std::ios::app);
    for (std::string line; std::getline(std::cin, line);) {
        if (line.empty()) continue;
        if (log.is_open()) {
            log << line << '\n';
            log.flush();
        }
        json reply = server.handleMessage(json::parse(line));
        if (!reply.is_null()) {
            std::cout << reply.dump() << '\n';
            std::cout.flush();
        }
    }
    return 0;
}
