// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
#pragma once

#include <gaia/tool_registry.h>

namespace gaia {

// A null JSON value means the OS guard is available.
json workspaceCommandsAsk();

// nullopt means ask normally, and is only possible BEFORE starting the command.
std::optional<json> runWorkspaceCommand(const json& args, const std::string& cwd,
                                        const std::vector<std::string>& roots,
                                        const std::set<std::string>& withheld = {});

}  // namespace gaia
