// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// set_reasoning_effort: lets the agent pick how hard a model that grades its
// reasoning (gpt-oss) reasons. Name, arguments and result fields follow the
// Python agent's tool of the same name.

#pragma once

#include <functional>
#include <optional>
#include <string>

#include "gaia/tool_registry.h"

namespace gaia {

/// set_reasoning_effort {"level": "low"|"medium"|"high", "reason"?} -> {"status", "previous", "level"}.
/// `current` returns the level in force, or nothing when the chat's model has no such setting;
/// `set` applies a level for the rest of the turn; `model` names the chat's model for a refusal.
ToolInfo reasoningEffortTool(std::function<std::optional<std::string>()> current,
                             std::function<void(const std::string&)> set, std::function<std::string()> model);

} // namespace gaia
