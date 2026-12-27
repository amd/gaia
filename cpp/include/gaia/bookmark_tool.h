// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Saved file and folder bookmarks shared with the Python file index.

#pragma once

#include "gaia/tool_registry.h"

namespace gaia {

/// The host rechecks session privacy and workspace access on each call.
GAIA_API void registerBookmarkTool(ToolRegistry& registry, std::function<std::string()> database,
                                   std::function<bool(const std::string&)> permitted);

}  // namespace gaia
