// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// What a loaded skill's `shell:execute:gh` grant lets a shell command do: the
// gh entry of BINARY_POLICIES in src/gaia/skills/binaries.py, for gaiacpp.

#pragma once

#include <string>

#include "gaia/export.h"

namespace gaia {

enum class GhAccess {
    Other,    ///< Not a listed gh call: the shell's usual rules apply.
    Read,     ///< A listed read: runs without asking while the grant is held.
    Write,    ///< A listed write: the user approves each one.
    Refused,  ///< Ends, lands or deletes someone else's work, or a gh api write: never run.
};

struct GhVerdict {
    GhAccess access = GhAccess::Other;
    std::string reason;  ///< Why, for Refused.
};

/// Where `command` falls under the gh grant. Read and Write need the whole line
/// to be one plain gh command whose flags are all known; a line with any part
/// that is a refused gh call is Refused. Anything uncertain is Other, and so is every
/// unrefused call under cmd.exe (`posixShell` false), which may run a gh.bat from the current folder.
GAIA_API GhVerdict classifyGhCommand(const std::string& command, bool posixShell = true);

}  // namespace gaia
