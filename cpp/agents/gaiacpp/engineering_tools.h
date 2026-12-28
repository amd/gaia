// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/tool_registry.h>
#include <map>
#include <memory>

namespace gaia {

bool developerModel(std::string model);
bool requestsGaiaRepair(const std::string& text);
std::string engineeringModelId(const std::string& model, const std::string& baseUrl);
bool repairFileRequest(const std::string& tool, const json& args);
ToolInfo repairFileSearch();
void makeRepairPathsRelative(json& result, const std::string& root);
void compactRepairResult(const std::string& tool, const json& args, json& result);
bool updateEngineeringTools(ToolRegistry& registry, bool enabled);
bool engineeringTool(const std::string& name);
// A chat can rebuild its agent when folders or MCP settings change. Keep
// the helper, scoped job IDs and last category with that chat until cleared.
struct EngineeringSession {
    std::shared_ptr<class PythonService> host;
    std::string latest;
    void clear();
    ~EngineeringSession();
};
// Reduces a turn to fixed categories in process. No tool inputs or outputs cross this boundary.
struct EngineeringTurn {
    void record(const std::string& tool, bool ok, double elapsed, bool timeout, bool missingFile = false);
    void finish(const std::string& stopReason);
    std::map<std::string, std::string> failures;
    std::string latest;
};
using EngineeringObserver = std::function<void(const EngineeringTurn&)>;
using EngineeringRequest = std::function<json(const std::string&, const json&)>;
std::function<void()> registerEngineeringTools(ToolRegistry& registry, std::function<std::string()> currentModel,
                              EngineeringRequest request = {}, EngineeringObserver* observe = nullptr,
                              std::shared_ptr<EngineeringSession> session = {},
                              std::function<const std::string&()> currentRequest = {});
}  // namespace gaia
