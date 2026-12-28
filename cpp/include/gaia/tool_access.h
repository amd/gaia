// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The one place that says whether a native tool's call reads or changes something.

#pragma once

#include <optional>
#include <string>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// Read leaves the person's files, accounts, settings and saved GAIA data as they were (an index
/// GAIA can rebuild is not saved data). Everything else is a Change.
enum class ToolAccess { Read, Change };

/// What this call does, or nullopt for a tool GAIA doesn't define (an MCP server's, a skill's).
/// Arguments decide for a tool that does both; with none given it counts as a Change.
GAIA_API std::optional<ToolAccess> toolAccess(const std::string& tool, const json& args = nullptr);

/// True only for a native call known to read.
inline bool readsOnly(const std::string& tool, const json& args = nullptr) {
    return toolAccess(tool, args) == ToolAccess::Read;
}

}  // namespace gaia
