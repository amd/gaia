// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The final change in a clean copy: what anyone who starts from the repository sees. A change can
// pass every test in the agent's folder only because it rebuilt a git-ignored file the tests load,
// which nobody else has.

#pragma once

#include <filesystem>
#include <map>
#include <string>
#include <vector>

namespace gaia::fresh {

/// The top of the git work tree holding `folder`; "" when it is in none, or git is missing.
std::string gitRoot(const std::string& folder);

/// The commit HEAD names in `root`; "" when there is none.
std::string headCommit(const std::string& root);

/// The files of a working tree and a stamp for each (status, size, change time), for telling whether
/// a turn changed anything. In a git work tree (`gitRoot` not ""): what `git status` lists, tracked
/// changes and untracked files, paths relative to the root, and where HEAD, the branches and the stash
/// point (a turn that commits or stashes its change changed something); files git ignores (builds,
/// caches) don't count. Elsewhere: every file under `folder` but scratch paths, at most `maxFiles` and
/// for at most `walkMs`. Not `known` when git took longer than `timeoutMs`, or the walk ran past its
/// bounds.
struct TreeState {
    bool known = false;
    std::map<std::string, std::string> files;  // relative path -> stamp
    std::string refs;                           // in git: HEAD, branches and the stash, as `show-ref` lists them
    bool trackedChanges = false;                // in git: a tracked file differs from HEAD
};
TreeState treeState(const std::string& folder, const std::string& gitRoot, int timeoutMs = 30000,
                    size_t maxFiles = 20000, int walkMs = 2000);

/// Removes `path` and what is under it without following a link: a symbolic link, or on Windows a
/// junction, is removed itself, and what it points to is left as it was.
void removeTree(const std::string& path);

/// Whether a tree changed between two states; true when either is not known.
bool treeChanged(const TreeState& before, const TreeState& after);

/// Untracked files that `after` has with the same stamp as `before`: there before the turn, untouched.
std::vector<std::string> untouchedSince(const TreeState& before, const TreeState& after);

/// What the project held as a turn began, as a commit: HEAD, or, when tracked files had uncommitted
/// changes (`start.trackedChanges`), HEAD with them (`git stash create`, which changes nothing), so
/// a diff against it is the turn's own change, not edits the user had already made. "" with no commit.
std::string turnBase(const std::string& root, const TreeState& start);

/// A new folder only this user can read, under the system temp folder, named `prefix` and a random
/// part; "" when none could be made.
std::string privateTempDir(const std::string& prefix);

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
    std::vector<std::string> linked;     // what the copy links to in the project (ignored files and folders)
};

/// A copy of `root` as git would hand it on: HEAD, then the changes not committed yet, then the
/// untracked files git doesn't ignore. Each ignored file or folder is linked from `root`, except
/// those in `leaveOut` (relative paths), which the copy doesn't have. Where a symbolic link can't be
/// made (Windows without the privilege), a folder is linked as a junction and a file as a hard link
/// or a copy. No copy (an error) for a repository too large to copy in time, one with submodules or
/// LFS files (the copy would lack them), new files too large to copy, or a file that could not be
/// copied or linked.
CleanCopy makeCleanCopy(const std::string& root, const std::string& dest, const std::vector<std::string>& leaveOut);

/// `command` with each mention of `root` (as a whole path or its start) pointed at `copy`.
std::string movedCommand(const std::string& command, const std::string& root, const std::string& copy);

/// The copy's change against `base` (HEAD when empty): tracked edits and the untracked files
/// copied in but those in `notChanged` (there before the turn), as a diff, at most `maxChars`.
std::string changeDiff(const CleanCopy& copy, const std::string& base, size_t maxChars,
                       const std::vector<std::string>& notChanged = {});

/// Lines of `git status --porcelain -uall` in `dir`, for telling what a later step added.
std::vector<std::string> statusLines(const std::string& dir);

/// A path quoted for the shell commands run here.
std::string shellQuoted(const std::string& path);

}  // namespace gaia::fresh
