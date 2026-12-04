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

#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace gaia {

/// The programs a skill's permissions grant: "shell:execute:pytest" -> "pytest".
std::set<std::string> grantedPrograms(const std::vector<std::string>& permissions);

/// Whether `command` is one pytest run and nothing else: `pytest ...`, or
/// `python -m pytest ...` / `python3 -m pytest ...`, with only allowed flags
/// and test paths that stay under the folder it runs in. False for anything
/// it can't read with certainty, so the caller asks.
bool pytestRunIsCovered(const std::string& command);

/// `command` without an ending that only shortens what it prints: ` 2>&1`, then at most one
/// `| tail -N` or `| head -N` (also `-n N`), in that order and in exactly that form. A line with
/// no such ending comes back unchanged. Only a granted pytest run is judged this way: the
/// ending names no path and runs nothing the line didn't already run.
std::string withoutOutputTrim(const std::string& command);

/// The words of `command` when it is one plain command that a grant other than pytest's may
/// be asked about: nothing a shell would act on (a second command, a pipe, a redirect, a
/// substitution, a variable, a glob), plain ASCII, and no word that names a path outside the
/// folder it runs in (absolute, `..`, a drive letter), bare or as a flag's value. nullopt
/// otherwise, so the caller asks.
std::optional<std::vector<std::string>> grantableWords(const std::string& command);

/// `cd <folder> && <command>` split into the folder and the command, when the line has exactly
/// that shape with a plainly written folder (no quotes, spaces or anything a shell expands).
/// nullopt for any other line. The caller decides whether the folder may be used.
std::optional<std::pair<std::string, std::string>> leadingCd(const std::string& command);

/// What `gaia skill grant-check` printed means the command runs without asking.
bool grantCheckAllows(const std::string& output);

} // namespace gaia
