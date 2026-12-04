// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// sleep: lets the agent wait, e.g. until a rate limit resets. Name, arguments,
// limits and result fields follow the Python agent's tool of the same name.

#pragma once

#include <functional>

#include "gaia/tool_registry.h"

namespace gaia {

/// sleep {"seconds": >0..300, "reason"?} -> {"status", "slept_seconds", "reason", "finished_at"}.
/// `stopped` is asked twice a second; a stop ends the wait with status "cancelled".
ToolInfo sleepTool(std::function<bool()> stopped);

} // namespace gaia
