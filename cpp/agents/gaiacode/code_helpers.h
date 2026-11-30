// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// gaiacode as a helper: the coding agent another harness hands a coding job to.

#pragma once

#include <functional>
#include <memory>

#include <gaia/process.h>
#include <gaia/subagents.h>
#include <gaia/tool_registry.h>

namespace gaia::code {

/// The "code" helper kind: a CodeAgent in the parent's folders and shell, with no GitHub
/// tools, no skills and no helpers of its own. It writes files and runs commands, so it
/// works alone, and every call that needs approval goes to the parent's user.
/// `preCheck` is asked for the parent's own tool check each time a helper is built; that
/// check runs before the coding agent's on every call, so the parent's switches (internet
/// off) and folders still hold.
HelperType coderHelper(std::shared_ptr<ShellSession> shell, std::function<ToolPreCheck()> preCheck);

}  // namespace gaia::code
