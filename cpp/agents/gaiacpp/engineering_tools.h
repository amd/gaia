// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/tool_registry.h>

namespace gaia {

bool developerModel(std::string model);
bool repairFileRequest(const std::string& tool, const json& args);
void makeRepairPathsRelative(json& result, const std::string& root);
bool updateEngineeringTools(ToolRegistry& registry, bool enabled);
using EngineeringRequest = std::function<json(const std::string&, const json&)>;
std::function<void()> registerEngineeringTools(ToolRegistry& registry, std::function<std::string()> currentModel,
                              EngineeringRequest request = {});
}  // namespace gaia
