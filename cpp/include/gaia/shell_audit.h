// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The record of shell commands run with nobody asked first (Full access), kept in the
// file and line format the Python agent uses (audit_shell_command in src/gaia/security.py).

#pragma once

#include <functional>
#include <string>

#include "gaia/export.h"
#include "gaia/tool_registry.h"

namespace gaia {

/// <gaiaHome()>/cache/file_audit.log, the file the Python agent writes too.
/// @throws std::runtime_error when no home folder can be found.
GAIA_API std::string shellAuditLogPath();

/// Append "<time> | INFO | SHELL | <mode> | cwd=<cwd> | <command> | segments=[]" to the
/// audit log, with credentials in the command masked. `segments` is always empty here:
/// the line is not split into its programs.
/// @throws std::runtime_error naming the file when the line can't be written.
GAIA_API void auditShellCommand(const std::string& command, const std::string& cwd,
                                const std::string& mode = "bypass");

/// A ToolRunObserver that records each shell tool call made while `fullAccess()` is true,
/// with `cwd()` as the folder it runs in. A call that can't be recorded doesn't run.
GAIA_API ToolRunObserver shellAuditObserver(std::function<bool()> fullAccess, std::function<std::string()> cwd);

}  // namespace gaia
