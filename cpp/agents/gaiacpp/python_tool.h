// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// run_python: run a Python snippet or a saved script in a fresh interpreter.
// The same tool, arguments and result fields as the Python agent's, so a skill
// written for either agent can call it.

#pragma once

#include <functional>
#include <string>

#include "gaia/tool_registry.h"

namespace gaia {

/// What run_python needs from the agent that owns it.
struct PythonToolHooks {
    /// Run a shell command line: the shell tool's own callback ({"command",
    /// "timeout_ms"} in; stdout, stderr, exit_code, timed_out out).
    std::function<json(const json& shellArgs)> runShell;
    /// Why `command` may not run right now (the internet or the web is off and
    /// the script goes online), or "".
    std::function<std::string(const std::string& command)> refusal;
    /// Why the saved script at `path` is out of bounds, or "". Unset: any path.
    std::function<std::string(const std::string& path)> checkPath;
    /// The folder the shell is in; a relative `path` is resolved against it.
    std::function<std::string()> cwd;
    /// A folder only this user can write, for a snippet's file while it runs; "" when there is none.
    std::function<std::string()> snippetDir;
};

/// The run_python tool. Policy CONFIRM: the user sees the code before it runs.
ToolInfo runPythonTool(PythonToolHooks hooks);

/// Seconds a run may take for the `timeout` argument `requested` (absent =
/// the 120 s default). Throws std::invalid_argument, worded for the model,
/// when it isn't a whole number from 1 to 1800: refused, never clamped.
int resolvePythonTimeout(const json& requested);

} // namespace gaia
