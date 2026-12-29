// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Stands in for the `gaia` program in tests of gaiacpp's computer use: run as
// `fake_gaia_cli mcp computer`, it is a small MCP stdio server with a few of the real
// server's tools. FAKE_GAIA_COMPUTER=off answers the first request with the real server's
// "computer use is off" error and exits, as `gaia mcp computer` does. FAKE_GAIA_LOG names a
// file that gets each start's arguments and GAIA_COMPUTER_MCP and GAIA_AGENT_SHELL values.
// --desktop-app-worker uses the direct worker protocol. FAKE_GAIA_DESKTOP_REPLY
// supplies the observation so tests never send input to the host.

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>

#include <nlohmann/json.hpp>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

using json = nlohmann::json;

namespace {

std::string env(const char* name) {
    const char* value = std::getenv(name);  // NOLINT(concurrency-mt-unsafe)
    return value ? value : "";
}

void emit(const json& message) { std::cout << message.dump() << "\n" << std::flush; }

json tool(const char* name, const char* description, bool readOnly) {
    return {{"name", name},
            {"description", description},
            {"inputSchema", {{"type", "object"}, {"properties", {{"address", {{"type", "string"}}}}}}},
            {"annotations", {{"readOnlyHint", readOnly}}}};
}

}  // namespace

int main(int argc, char** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    std::string args;
    for (int i = 1; i < argc; ++i) args += (i > 1 ? " " : "") + std::string(argv[i]);
    if (const std::string log = env("FAKE_GAIA_LOG"); !log.empty()) {
        std::ofstream(log, std::ios::app) << args << " | GAIA_COMPUTER_MCP=" << env("GAIA_COMPUTER_MCP")
                                           << " | GAIA_AGENT_SHELL=" << env("GAIA_AGENT_SHELL") << "\n";
    }
    const bool desktop = args == "--desktop-app-worker";
    if (desktop && !env("GAIA_AGENT_SHELL").empty()) {
        std::cerr << "The agent shell cannot run the private desktop worker.\n";
        return 2;
    }
    if (!desktop && args != "mcp computer") {
        std::cerr << "fake gaia: unexpected arguments: " << args << "\n";
        return 2;
    }
    const bool off = env("FAKE_GAIA_COMPUTER") == "off";
    for (std::string line; std::getline(std::cin, line);) {
        const json message = json::parse(line, nullptr, false);
        if (!message.is_object() || !message.contains("id")) continue;
        const json id = message["id"];
        const std::string method = message.value("method", "");
        if (desktop) {
            const auto page = json::parse(env("FAKE_GAIA_DESKTOP_REPLY"), nullptr, false);
            if (method != "app.dispatch" || !page.is_object()) {
                emit({{"jsonrpc", "2.0"}, {"id", id}, {"error", {{"code", -32601}, {"message", "unexpected desktop call"}}}});
                return 1;
            }
            if (const auto log = env("FAKE_GAIA_LOG"); !log.empty())
                std::ofstream(log, std::ios::app) << method << " " << message.at("params").dump() << "\n";
            // The worker received the action but died before sending its receipt.
            if (env("FAKE_GAIA_COMPUTER") == "disconnect-after-click" &&
                message.at("params").value("operation", "") == "click") return 1;
            const auto op = message.at("params").value("operation", "");
            const auto& args = message.at("params");
            if ((env("FAKE_GAIA_COMPUTER") == "disconnect-after-launch" && op == "open") ||
                (env("FAKE_GAIA_COMPUTER") == "disconnect-on-title" && op == "controls" &&
                 args.value("query", "") == "slide title")) return 1;
            const auto key = op == "controls" ? args.value("query", "") : args.value("control", "");
            const auto reply = page.contains("by_target") ? page.at("by_target").at(key) :
                               page.contains("by_operation") ? page.at("by_operation").at(op) : page;
            emit({{"jsonrpc", "2.0"}, {"id", id}, {"result", reply}});
            continue;
        }
        if (off) {
            emit({{"jsonrpc", "2.0"},
                  {"id", id},
                  {"error",
                   {{"code", -32000},
                    {"message", "GAIA's computer-use MCP server did not start: computer use is off; a person turns "
                                "it on in GAIA's Settings under Computer use. Both must be on."}}}});
            return 1;
        }
        if (method == "initialize") {
            emit({{"jsonrpc", "2.0"},
                  {"id", id},
                  {"result",
                   {{"protocolVersion", "2025-11-25"},
                    {"capabilities", {{"tools", json::object()}}},
                    {"serverInfo", {{"name", "gaia-computer"}}}}}});
        } else if (method == "tools/list") {
            emit({{"jsonrpc", "2.0"},
                  {"id", id},
                  {"result",
                   {{"tools", json::array({tool("pc_find", "Find things on this PC", true),
                                           tool("pc_save", "Remember how the desktop is now", true),
                                           tool("pc_get", "Read a property", true),
                                           tool("pc_wait", "Wait for a property", true),
                                           tool("pc_batch", "Run desktop steps", false),
                                           tool("pc_set", "Change a property", false),
                                           tool("request_app_access", "Ask the user for an app", false)})}}}});
        } else if (method == "tools/call") {
            const json params = message.value("params", json::object());
            emit({{"jsonrpc", "2.0"},
                  {"id", id},
                  {"result",
                   {{"content", json::array({{{"type", "text"}, {"text", json{{"called", params}}.dump()}}})}}}});
        } else {
            emit({{"jsonrpc", "2.0"}, {"id", id}, {"error", {{"code", -32601}, {"message", "no " + method}}}});
        }
    }
    return 0;
}
