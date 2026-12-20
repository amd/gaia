// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <gaia/tool_registry.h>
#include <gaia/workspace.h>

namespace gaia {
void registerDataTool(ToolRegistry& registry, std::shared_ptr<const Workspace> workspace);
}  // namespace gaia
