// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// A skill's `shell:execute:<program>` permission: the user chose to load a
// skill that declares one program, so a plain run of that program needs no
// approval card each time. Only pytest is understood here, with the flags the
// Python agent's policy allows (BINARY_POLICIES["pytest"] in
// src/gaia/skills/binaries.py). Any other program, and any pytest line this
// doesn't recognise, is asked about as before.

#pragma once

#include <set>
#include <string>
#include <vector>

namespace gaia {

/// The programs a skill's permissions grant: "shell:execute:pytest" -> "pytest".
std::set<std::string> grantedPrograms(const std::vector<std::string>& permissions);

/// Whether `command` is one pytest run and nothing else: `pytest ...`, or
/// `python -m pytest ...` / `python3 -m pytest ...`, with only allowed flags
/// and test paths that stay under the folder it runs in. False for anything
/// it can't read with certainty, so the caller asks.
bool pytestRunIsCovered(const std::string& command);

} // namespace gaia
