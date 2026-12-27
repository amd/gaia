// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Temporary chat tables and explicitly approved saved SQLite tables.

#pragma once

#include "gaia/tool_registry.h"

namespace gaia {

inline bool isScratchpadTool(const std::string& name) {
    return name == "create_table" || name == "insert_data" || name == "query_data" ||
           name == "list_tables" || name == "drop_table";
}

/// Chat tables are cleared by the returned function. An interactive host can
/// supply the path of its per-user scratchpad after each saved-scope approval.
GAIA_API std::function<void()> registerScratchpadTools(
    ToolRegistry& registry, std::function<std::string()> savedPath = {});

}  // namespace gaia
