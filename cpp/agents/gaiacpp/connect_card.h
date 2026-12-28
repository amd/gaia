// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <string>

#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

/// Puts the registered tool's name in `ran` on a result that offers a Connect button:
/// a call may use another case or a unique ending, which only the registry can match.
inline void nameConnectCardTool(json& event, const ToolRegistry& tools, const std::string& calledAs) {
    const json& data = event.at("data");
    const auto hasCard = [](const json& value) { return value.is_object() && value.contains("connect_card"); };
    // run_skill_tool wraps what the skill's own tool returned.
    if (hasCard(data) || (data.is_object() && data.contains("result") && hasCard(data.at("result"))))
        event["ran"] = tools.resolveName(calledAs);
}

}  // namespace gaia
