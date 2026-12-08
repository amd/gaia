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

/// The files of a git work tree and a stamp for each (status, size, change time), for telling whether
/// a turn changed anything: what `git status` lists, tracked changes and untracked files, paths
/// relative to `gitRoot`, and the commit HEAD names and the stash (a turn that commits or stashes its
/// change changed something; other branches moving is not this turn's change). Files git ignores
/// (builds, caches) don't count. Not `known` outside git (`gitRoot` ""), or when git failed or took
/// longer than `timeoutMs`.
struct TreeState {
    bool known = false;
    std::map<std::string, std::string> files;  // relative path -> stamp
    std::string refs;                           // the commit HEAD names and the stash
    bool trackedChanges = false;                // a tracked file differs from HEAD
};
TreeState treeState(const std::string& gitRoot, int timeoutMs = 30000);

/// Outside git: every file under `folder` but scratch paths, and a stamp for each, so whether a turn
/// changed anything is a fact there too. Not `known` past `maxFiles` files or `walkMs` (a large
/// folder), where the agent goes by what the turn's commands could have written.
TreeState folderState(const std::string& folder, size_t maxFiles = 20000, int walkMs = 2000);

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

/// Whether a path (relative, '/'-separated) is a cache a run only rebuilds: bytecode, test, type and
/// coverage caches. The clean copy leaves these out rather than linking each one.
bool isRebuiltCache(const std::string& relative);

/// Files under `root` that git ignores and that were written after `since`, relative and sorted,
/// scratch paths left out. At most `maxSeen` files are looked at.
std::vector<std::string> changedIgnoredFiles(const std::string& root, std::filesystem::file_time_type since,
                                             size_t maxSeen = 50000);

struct CleanCopy {
    std::string dir;    // the copy, "" when none was made
    std::string error;  // why not
    std::vector<std::string> untracked;  // files copied in that git doesn't track yet (relative)
    std::vector<std::string> linked;     // what the copy links to in the project (ignored files and folders)
    std::vector<std::string> notLinked;  // ignored files or folders that could not be linked (relative)
    std::string partial;  // why the copy lacks part of the project (submodules, LFS files); "" when whole
    // The ignored build folders a generator wrote (CMake, Ninja, configure, Meson) in the project ("."
    // for the project itself), nested ones too (out/build/<preset>). Their files name the project's
    // paths and a build rewrites them: the copy leaves them out (see makeCleanCopy).
    std::vector<std::string> generatedBuilds;
    std::vector<std::string> leftOut;  // ignored entries not in the copy: builds, or too large (relative)
    std::vector<std::string> missing;  // those of leftOut a run doesn't rebuild (a large data file, a tool)
    std::vector<std::string> copied;   // ignored files and folders copied (relative)
};

/// Whether an ignored folder (relative, '/'-separated) holds what a run reads and only an install
/// writes: dependencies (node_modules, a virtualenv, vendor). The copy links these.
bool isDependencyPath(const std::string& relative);

/// Whether an ignored folder is one a build or test run makes again when it is missing: target,
/// build, obj, .gradle, .tox. Left out of the copy (too large to copy), it is not `missing`.
bool isBuildOutput(const std::string& relative);

/// A copy of `root` as git would hand it on: HEAD, then the changes not committed yet, then the
/// untracked files git doesn't ignore. What git ignores comes along so that a run in the copy never
/// writes into the project through a link: dependency folders are linked (node_modules as a folder of
/// links, without .vite and .cache), everything else is copied when small (CleanCopy::copied) and left
/// out otherwise (leftOut), as are generated builds and, when the project itself is one (configure or
/// CMake run in it), everything but dependencies; also those in `leaveOut` (relative paths) and rebuilt
/// caches (isRebuiltCache). Where a symbolic link can't be
/// made (Windows without the privilege), a folder is linked as a junction and a file as a hard link
/// or a copy; remove the copy with removeTree, which leaves what a junction points to. The copy has
/// no remote, and the change is applied to its index too (new files the agent staged are tracked). No copy (an error) for a repository
/// with no commit or too large to copy in time, new files too large to copy, or a new file that could
/// not be copied. With submodules or LFS files the copy is made without them and says so in `partial`.
/// An ignored file or folder that could not be linked is left out and listed in `notLinked`.
CleanCopy makeCleanCopy(const std::string& root, const std::string& dest, const std::vector<std::string>& leaveOut);

/// `command` with each mention of `root` (as a whole path or its start) pointed at `copy`.
std::string movedCommand(const std::string& command, const std::string& root, const std::string& copy);

/// The copy's change against `base` (HEAD when empty): tracked edits and the untracked files
/// copied in but those in `notChanged` (there before the turn), as a diff, at most `maxChars`.
std::string changeDiff(const CleanCopy& copy, const std::string& base, size_t maxChars,
                       const std::vector<std::string>& notChanged = {});

/// The paths changeDiff staged in the copy against `base` (HEAD when empty), relative.
std::vector<std::string> changedPaths(const CleanCopy& copy, const std::string& base);

/// Lines of `git status --porcelain -uall` in `dir`, for telling what a later step added.
std::vector<std::string> statusLines(const std::string& dir);

/// A path quoted for the shell commands run here.
std::string shellQuoted(const std::string& path);

}  // namespace gaia::fresh
