// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The final change in a clean copy: what a grader that starts from the repository sees.
//
// In DeepSWE eicrud the new error codes passed every test in the agent's folder, because it had
// rebuilt a git-ignored compiled file the tests load; the grader had the old one, and 9 tests failed.

#pragma once

#include <filesystem>
#include <string>
#include <vector>

namespace gaia::fresh {

/// The top of the git work tree holding `folder`; "" when it is in none, or git is missing.
std::string gitRoot(const std::string& folder);

/// The commit HEAD names in `root`; "" when there is none.
std::string headCommit(const std::string& root);

/// Whether a path (relative, '/'-separated) is a dependency, cache or tool folder's, or a file
/// tools rewrite on every run (bytecode, logs, build info): never a sign of a change that matters.
bool isScratchPath(const std::string& relative);

/// Files under `root` that git ignores and that were written after `since`, relative and sorted,
/// scratch paths left out. At most `maxSeen` files are looked at.
std::vector<std::string> changedIgnoredFiles(const std::string& root, std::filesystem::file_time_type since,
                                             size_t maxSeen = 50000);

struct CleanCopy {
    std::string dir;    // the copy, "" when none was made
    std::string error;  // why not
    std::vector<std::string> untracked;  // files copied in that git doesn't track yet (relative)
};

/// A copy of `root` as git would hand it on: HEAD, then the changes not committed yet, then the
/// untracked files git doesn't ignore. Each ignored file or folder is linked from `root`, except
/// those in `leaveOut` (relative paths), which the copy doesn't have.
CleanCopy makeCleanCopy(const std::string& root, const std::string& dest, const std::vector<std::string>& leaveOut);

/// `command` with each mention of `root` (as a whole path or its start) pointed at `copy`.
std::string movedCommand(const std::string& command, const std::string& root, const std::string& copy);

/// The copy's change against `base` (HEAD when empty): tracked edits and the untracked files
/// copied in, as a diff, at most `maxChars`.
std::string changeDiff(const CleanCopy& copy, const std::string& base, size_t maxChars);

/// Lines of `git status --porcelain -uall` in `dir`, for telling what a later step added.
std::vector<std::string> statusLines(const std::string& dir);

/// A path quoted for the shell commands run here.
std::string shellQuoted(const std::string& path);

}  // namespace gaia::fresh
