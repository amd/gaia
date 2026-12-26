// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/agent.h"
#include "gaia/mcp_client.h"
#include "gaia/types.h"

#include <exception>
#include <string>
#include <utility>

namespace gaia {

// Resources and prompts are read through generic tools that name the server, so
// a server with hundreds of resources adds two tools, not hundreds.
void Agent::registerMcpResourceTools() {
    if (tools_.hasTool("list_mcp_resources")) return;
    auto serverArg = [this](const json& a) { return mcpClient(a.value("server", "")); };
    auto servers = [this] {
        std::string s;
        for (const auto& [n, c] : mcpClients_) {
            if (c->capabilities().contains("resources")) s += (s.empty() ? "" : ", ") + n;
        }
        return s;
    };

    ToolInfo list;
    list.name = "list_mcp_resources";
    list.description = "List the documents and data (resources) a connected MCP server offers.";
    list.parameters = {{"server", ToolParamType::STRING, true, "MCP server name."}};
    list.policy = ToolPolicy::ALLOW;
    list.callback = [serverArg, servers](const json& a) -> json {
        MCPClient* c = serverArg(a);
        if (!c) return {{"status", "error"}, {"error", "No such MCP server. Servers with resources: " + servers()}};
        try {
            return {{"status", "success"}, {"resources", c->listResources()}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    tools_.registerTool(std::move(list));

    ToolInfo read;
    read.name = "read_mcp_resource";
    read.description = "Read one resource (by its uri from list_mcp_resources) from an MCP server.";
    read.parameters = {{"server", ToolParamType::STRING, true, "MCP server name."},
                       {"uri", ToolParamType::STRING, true, "Resource uri."}};
    read.policy = ToolPolicy::ALLOW;
    read.callback = [serverArg, servers](const json& a) -> json {
        MCPClient* c = serverArg(a);
        if (!c) return {{"status", "error"}, {"error", "No such MCP server. Servers with resources: " + servers()}};
        try {
            return {{"status", "success"}, {"contents", c->readResource(a.value("uri", ""))}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    tools_.registerTool(std::move(read));
}

void Agent::registerMcpPromptTools() {
    if (tools_.hasTool("list_mcp_prompts")) return;
    auto serverArg = [this](const json& a) { return mcpClient(a.value("server", "")); };

    ToolInfo list;
    list.name = "list_mcp_prompts";
    list.description = "List the prompt templates a connected MCP server offers.";
    list.parameters = {{"server", ToolParamType::STRING, true, "MCP server name."}};
    list.policy = ToolPolicy::ALLOW;
    list.callback = [serverArg](const json& a) -> json {
        MCPClient* c = serverArg(a);
        if (!c) return {{"status", "error"}, {"error", "No such MCP server: " + a.value("server", "")}};
        try {
            return {{"status", "success"}, {"prompts", c->listPrompts()}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    tools_.registerTool(std::move(list));

    ToolInfo get;
    get.name = "get_mcp_prompt";
    get.description = "Fill in an MCP server's prompt template and return its messages.";
    get.parameters = {{"server", ToolParamType::STRING, true, "MCP server name."},
                      {"name", ToolParamType::STRING, true, "Prompt name."},
                      {"arguments", ToolParamType::OBJECT, false, "Values for the prompt's arguments."}};
    get.policy = ToolPolicy::ALLOW;
    get.callback = [serverArg](const json& a) -> json {
        MCPClient* c = serverArg(a);
        if (!c) return {{"status", "error"}, {"error", "No such MCP server: " + a.value("server", "")}};
        try {
            return {{"status", "success"},
                    {"prompt", c->getPrompt(a.value("name", ""), a.value("arguments", json::object()))}};
        } catch (const std::exception& e) {
            return {{"status", "error"}, {"error", e.what()}};
        }
    };
    tools_.registerTool(std::move(get));
}

} // namespace gaia
