// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Starting GAIA's terminal UI from a native harness, so a bare `gaiacode` in a
// terminal opens the UI on that harness rather than printing a usage error.

#pragma once

#include <string>
#include <vector>

namespace gaia {

/// This program's own file, in UTF-8; "" when the OS won't say.
std::string ownProgramPath();

/// True when both stdin and stdout are a terminal: somebody is there to use a UI.
bool terminalAttached();

/// The names the terminal UI is installed under, newest first, with the platform's suffix.
std::vector<std::string> terminalUiNames();

/// The installed terminal UI, by full path: beside `besideDir`, then in `gaiaBinDir`, then the
/// first match in `pathVar` (a PATH value). "" when it is in none of them. Empty arguments are skipped.
std::string findTerminalUi(const std::string& besideDir, const std::string& gaiaBinDir, const std::string& pathVar);

/// The folders findTerminalUi() is given on this PC: this program's folder, GAIA's bin folder, PATH.
struct TerminalUiPlaces {
    std::string besideDir;
    std::string gaiaBinDir;
    std::string pathVar;
};
TerminalUiPlaces terminalUiPlaces();

/// Run `tui` on the agent program `agentProgram` (a full path) in the current folder, with `model`
/// as the chat's model when given, and return its exit code once it ends. Throws std::runtime_error
/// when it can't be started.
int runTerminalUi(const std::string& tui, const std::string& agentProgram, const std::string& model);

}  // namespace gaia
