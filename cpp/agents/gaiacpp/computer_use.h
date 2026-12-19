// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Computer use in gaiacpp: the tools come from GAIA's own MCP server (`gaia mcp computer`,
// src/gaia/mcp/servers/computer_mcp.py), which gaiacpp starts itself when run with
// --computer-use. gaiacpp never reads the saved level: the server refuses to start while
// computer use is off, and says so.

#pragma once

#include <functional>
#include <string>

#include <nlohmann/json.hpp>

namespace gaia {

using json = nlohmann::json;

/// The server's name: its tools are `mcp_gaia-computer_<tool>`.
inline constexpr char kComputerUseServer[] = "gaia-computer";

/// Names the `gaia` program to start in place of the one found beside gaiacpp or on PATH.
inline constexpr char kComputerUseCliEnv[] = "GAIA_COMPUTER_USE_CLI";

/// Where gaiacpp looks for the `gaia` program. Tests replace these.
struct ComputerUseHost {
    std::function<std::string(const char* name)> env;
    std::function<std::string()> ownFolder;                            // where this program is
    std::function<bool(const std::string& path)> isFile;
    std::function<std::string(const std::string& program)> onPath;    // "" when PATH has none
    bool windows = false;
};
ComputerUseHost realComputerUseHost();

/// The `gaia` program that serves computer use: the one kComputerUseCliEnv names, else the one
/// beside this program, else the one on PATH. "" when there is none.
std::string computerUseCli(const ComputerUseHost& host = realComputerUseHost());

/// The built-in server entry, as mcp_servers.json would hold it, for the program at `cli`.
/// pc_save and request_app_access carry no card of gaiacpp's own: the first only records, and
/// the second does nothing but put the server's own question to the user.
json computerUseServerConfig(const std::string& cli, bool windows);

/// True for a tool list entry that names one of the built-in server's tools (or all of them with
/// `mcp_gaia-computer_*`), whether or not the server is connected.
bool isComputerUseToolName(const std::string& pattern);

/// The one tool offered while `--computer-use` was asked for and its tools are missing.
inline constexpr char kComputerUseStatusTool[] = "computer_use_status";
const char* computerUseStatusDescription();

/// True for the built-in server's tools that only look (`mcp_gaia-computer_pc_find` ...).
bool isComputerUseReadTool(const std::string& name);

/// Why the server gave for not starting means computer use is switched off, not broken.
bool computerUseIsOff(const std::string& why);

/// One line for the user and the model when --computer-use was asked for and there are no tools.
std::string computerUseNotice(const std::string& why);

/// The line for the user and the model while the chat's model is too small for computer use.
const char* computerUseNeedsLargerModel();

/// The system prompt's section while the tools are connected.
const char* computerUsePrompt();

}  // namespace gaia
