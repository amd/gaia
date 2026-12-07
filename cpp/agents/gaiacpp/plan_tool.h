// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// update_plan: the stages of a multi-step task, shown to the user as a checklist and ticked
// off as the work goes. The native counterpart of the Python flagship's tool of the same name.

#pragma once

#include <gaia/types.h>

namespace gaia {

/// Limits on one plan: a checklist a person can read at a glance.
inline constexpr size_t kPlanMaxItems = 8;
inline constexpr size_t kPlanMaxItemChars = 120;

/// The update_plan tool. It only checks the list: the host shows it from the tool_call event.
ToolInfo updatePlanTool();

}  // namespace gaia
