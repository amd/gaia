// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The tools the `guides` and `calculators` starter skills ship, built in.
// Those skills bring their tools as Python, which this agent cannot run, so
// the same tools live here under the same registered names,
// with an underscore for the slash (`guides_show_recipe`,
// `calculators_show_tip_calculator`, ...), and with the Python tools' arguments, limits and result fields. Each one only checks what
// the model sent and packages it as a card the Agent UI and the terminal UI
// draw; the calculator card does its own arithmetic.

#pragma once

#include <string>
#include <vector>

#include "gaia/tool_registry.h"

namespace gaia {

/// The seven card tools. A host offers each one only while its skill is loaded.
std::vector<ToolInfo> skillCardTools();

/// The registered name of the tool a skill ships as `tool` ("guides", "show_recipe" ->
/// "guides_show_recipe"), or "" when it is not built in. The Python agent registers it as
/// "guides/show_recipe"; a slash is not allowed in a function name every provider accepts.
std::string cardToolName(const std::string& skill, const std::string& tool);

/// The skill a card tool belongs to ("guides"), or "" for any other tool.
std::string cardToolSkill(const std::string& tool);

/// The card a successful result of `tool` draws ("guide", "calculator") and its payload,
/// or an empty string and null: another tool, a refused call, or a payload of another kind.
std::string cardFor(const std::string& tool, const json& result, json& payload);

} // namespace gaia
