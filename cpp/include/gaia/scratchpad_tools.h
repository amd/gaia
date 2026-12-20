// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Temporary SQLite tables for structured analysis in a single agent conversation.

#pragma once

#include "gaia/tool_registry.h"

namespace gaia {

/// Register chat-private, in-memory SQL tables. Call the returned function when clearing the chat.
GAIA_API std::function<void()> registerScratchpadTools(ToolRegistry& registry);

}  // namespace gaia
