// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Workspace: the folders an agent may touch. Mirrors the Python agent's path
// confinement (PathValidator / search scope): file tools refuse paths outside
// the roots, and shell commands that name a location outside them (other than
// system directories programs live in) are refused before running.
//
// judgeCommand() reads the command's text for absolute paths, ~ paths and
// links; judgeShellCommand() in shell_guard.h expands and resolves every word
// the way the shell will. Both run before the command does: neither is a
// sandbox, and a command they can't read is reported as such, not passed.

#pragma once

#include <chrono>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

/// Where a write to `path` (UTF-8, relative to the working directory) lands: every link
/// and junction on the way is followed, including one whose target doesn't exist yet.
/// "" when that can't be worked out (an unreadable link, a loop); treat "" as outside.
GAIA_API std::string resolveWriteTarget(const std::string& path);

/// Whether a folder of this name is where a Python virtual environment keeps its
/// interpreter: `bin`, or on Windows `Scripts` (any case).
GAIA_API bool isVenvScriptsFolder(const std::string& name);

/// Why `command`, run in `cwd` ("" = the current folder), would take in a credential file
/// many files at a time; "" when it wouldn't. Refuses a wildcard that matches a credential
/// file and a search down a folder that holds one (grep -r, rg, find -exec), as well as one
/// too large to check or aimed at a folder written as a shell expansion ($HOME, ${X},
/// $(pwd), %USERPROFILE%). No approval lifts this refusal.
/// A word `outsideShare` is true for is judged by its spelling and never opened or listed.
GAIA_API std::string shellFolderWideCredentialRefusal(
    const std::string& command, const std::string& cwd,
    const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// Private, user-owned scratch directory (`gaia-scratch-<12-hex>`) inside the
/// OS temp directory, stable for `(current user, anchor)`. Created with 0700
/// permissions on POSIX and verified not to be a symlink and to be owned by
/// the current user; if the deterministic path is untrusted or unusable, falls
/// back to a fresh unique private directory in temp. Returns "" only if no
/// private directory can be created at all.
GAIA_API std::string stableScratchDir(const std::string& anchor);

/// stableScratchDir() for @p anchor, counted as held by one more agent in this
/// process: chats sharing a project share the folder, so it is removed only
/// when the last native process lets go (releaseScratchDir). The first call in a
/// process also starts a thread that removes this user's scratch folders
/// untouched for a day, then keeps the ones held here marked as in use. The
/// caller never waits for it.
GAIA_API std::string acquireScratchDir(const std::string& anchor);

/// Gives back one hold on @p dir; when no native process holds it any
/// more, deletes it and returns true. Never deletes a folder not named
/// `gaia-scratch-*`.
GAIA_API bool releaseScratchDir(const std::string& dir);

/// Gives back every hold in this process and deletes unheld folders: for a
/// process about to end without destroying its agents (std::_Exit).
GAIA_API void releaseAllScratchDirs();

/// Re-creates @p dir as a private folder if something deleted it (another
/// GAIA process on the same project, a temp cleaner); true when it had to.
/// Throws std::runtime_error when it can't be re-created.
GAIA_API bool ensureScratchDir(const std::string& dir);

/// What one clean-up of stale scratch folders did.
struct ScratchSweep {
    int opened = 0;          ///< folders whose contents were read
    int removed = 0;         ///< folders deleted
    std::thread::id thread;  ///< the thread that did it
};

/// Removes this user's `gaia-scratch-*` folders in temp that nothing changed
/// for @p staleAfter and no native process holds. A folder whose own time is
/// recent is never opened. Links are neither followed nor removed.
GAIA_API ScratchSweep sweepStaleScratchDirs(std::chrono::seconds staleAfter);

/// Marks every scratch folder this process holds as in use, so another
/// process's clean-up keeps it. Done hourly once acquireScratchDir() was called.
GAIA_API void touchHeldScratchDirs();

/// Waits for the clean-up acquireScratchDir() started and says what it did; the
/// next acquireScratchDir() starts another. For tests.
GAIA_API ScratchSweep waitForScratchSweep();

class GAIA_API Workspace {
public:
    /// Roots and every path checked against them are UTF-8
    /// (fs::path::u8string()), on Windows too; a string in the ANSI code page
    /// is not accepted. A relative path resolves against the process's working
    /// directory, which is where the tools open it. Under GAIA_ALLOWED_PATHS only
    /// the part of each root inside it is kept (see envAllowedPaths(), which this
    /// throws from when the setting is malformed).
    explicit Workspace(std::vector<std::string> roots);

    /// What a check found. `refusal` is "" when the call may run. `askPath` is the
    /// outside location that adding as a root would let through; "" when none
    /// would (a network share, a link, a path that can't be resolved).
    struct Outside {
        std::string refusal;
        std::string askPath;
        /// For a new file in the shared temp folder: its path in the scratch folder, to use instead.
        std::string instead;
    };

    std::vector<std::string> roots() const;

    /// Let the tools use one more folder or file from now on. Safe while tools run.
    /// Under GAIA_ALLOWED_PATHS only the part of it inside the setting is added.
    void addRoot(const std::string& path);

    /// Replace the refusal's closing advice, for a host with no --allow-dir.
    void setRemedy(std::string remedy);

    /// The private folder that stands in for the shared temp folder: a refusal of /tmp/x names <dir>/x.
    void setScratch(std::string dir);

    /// Where `path`, spelled under /tmp, /var/tmp or $TMPDIR, belongs in the scratch folder. "" when it
    /// is not such a path or there is no scratch folder.
    std::string scratchPathFor(const std::string& path) const;

    /// scratchPathFor(), "" when the file, or the folder in temp that holds it, is there already: the
    /// user may mean that one.
    std::string scratchPathForNew(const std::string& path) const;

    /// Folders the tools may read but never write, asked for at each check (a loaded skill's own
    /// folder). Under GAIA_ALLOWED_PATHS only the part of each inside the setting counts.
    void setReadOnlyRoots(std::function<std::vector<std::string>()> provider);

    /// This workspace with the read-only roots added as roots, for judging a read and never a write.
    std::shared_ptr<const Workspace> forReading() const;

    /// These folders and `extra`, for one command the person is asked about. Still held to
    /// GAIA_ALLOWED_PATHS.
    std::shared_ptr<const Workspace> including(const std::vector<std::string>& extra) const;

    /// True when `real` (as locate() resolves it) lies only in a read-only root of a forReading()
    /// view: it may be read there, never made or changed.
    bool readOnlyAt(const std::string& real) const;

    /// checkPath(), with the location to ask the user about.
    Outside judgePath(const std::string& path) const;

    /// checkCommand(), with the location to ask the user about.
    /// `cwd` is where the shell stands, for a relative `cd`; empty means the process's folder.
    Outside judgeCommand(const std::string& command, bool posixShell = true, const std::string& cwd = "") const;

    /// True when `path` (relative to the working directory) lies inside a root.
    bool contains(const std::string& path) const;

    /// True when `path` names a network share that lies under no root. Decided by the
    /// spelling alone, without looking the path up.
    bool outsideShare(const std::string& path) const;

    /// Where a path leads, and whether a shell command may use it.
    struct Place {
        bool allowed = false;  // inside a root, or in a system folder
        bool system = false;   // allowed only as a system folder (/usr, /etc, /tmp)
        std::string real;      // every link followed; "" when that can't be worked out
    };

    enum class PathUse { File, PossibleMention };

    /// Where `path` leads for a shell standing in `cwd` ("" = the working directory).
    Place locate(const std::string& path, const std::string& cwd, PathUse use = PathUse::File) const;

    /// False when the tree under `dir` holds a link that leads outside the roots,
    /// or is too large to tell: a command that follows links would leave through it.
    bool linksStayInside(const std::string& dir) const;

    /// True when `path` is a link, or a folder with a link somewhere in it (or too large to tell).
    static bool holdsLinks(const std::string& path);

    /// Why a file tool must not write to `path`: the file has a second name (a hard
    /// link) that may lie outside the roots. "" when it has one name or isn't there yet.
    std::string sharedFileRefusal(const std::string& path) const;

    /// The refusal for a place a shell command names, with `why` added. Public for the shell guard.
    std::string outsideRefusal(const std::string& word, const std::string& why = "",
                               bool suggestScratch = true) const;

    /// Why nothing can run here, when GAIA_ALLOWED_PATHS left this workspace no folder; "" when it has one.
    std::string noFolderRefusal() const;

    /// "" when the path is allowed, else the refusal the model should read.
    std::string checkPath(const std::string& path) const;

    /// "" when the command names no outside location, else the refusal.
    /// `posixShell` false means cmd.exe runs it, where `/s` is a switch, not a path.
    std::string checkCommand(const std::string& command, bool posixShell = true) const;

    /// True for a path Git Bash on Windows serves from outside the file system:
    /// the clipboard, the registry, raw disks and memory.
    static bool isGitBashDevicePath(const std::string& path);

    /// True when `program` given `args` prints only sizes: any df, or a du that
    /// summarizes (-s) with no option that reads a file or lists each entry.
    static bool reportsOnlySizes(const std::string& program, const std::vector<std::string>& args);

    /// True when a read-only command, split by splitShellCommand(), reads
    /// nothing outside the roots and the system folders: every argument is
    /// resolved against `cwd` (the shell's folder; "" = the primary root),
    /// following `..`, `~` and links. From a folder outside the roots only
    /// granted files may be read; nothing there is listed or matched. Also
    /// false when a program that prints file contents would reach a credential
    /// file (isCredentialFileName()) through a wildcard, a recursive search or
    /// another spelling of its name, or when that can't be told within a
    /// bounded walk. On Windows with `posixShell` (Git Bash), also false for a
    /// path Git Bash serves itself: isGitBashDevicePath(), and /etc, /tmp and
    /// the like.
    bool readsStayInside(const std::vector<std::vector<std::string>>& segments,
                         const std::string& cwd, bool posixShell = true) const;

    /// `folder` (spelled as the shell reports it) resolved, when it lies outside
    /// the roots but holds a file root: where an attached file sits. Else "".
    std::string attachedFileFolder(const std::string& folder) const;

    /// Wrap a tool so each named string argument must pass checkPath().
    static ToolInfo confine(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                            std::vector<std::string> pathArgs);

    /// confine() for a tool that only reads: the read-only roots count too (forReading()).
    static ToolInfo confineRead(ToolInfo tool, std::shared_ptr<const Workspace> ws,
                                std::vector<std::string> pathArgs);

    /// Wrap a shell tool so its command argument must pass checkCommand(), unless
    /// `provenInside` says the call only reads what the roots hold. `shellCwd` names where
    /// the shell stands, for a relative `cd`; unset means the process's folder. `scopeFor`, when
    /// set, names the workspace a command is checked against (a read view); unset means `ws`.
    static ToolInfo confineShell(
        ToolInfo tool, std::shared_ptr<const Workspace> ws, std::string commandArg = "command",
        bool posixShell = true, std::function<bool(const json&)> provenInside = nullptr,
        std::function<std::string()> shellCwd = nullptr,
        std::function<std::shared_ptr<const Workspace>(const std::string& command)> scopeFor = nullptr);

private:
    std::string refusal(const std::string& path, bool suggestScratch = true) const;
    /// The part of `root` (spelled) inside GAIA_ALLOWED_PATHS: itself, the entries it holds, or nothing.
    std::vector<std::string> withinCeiling(const std::string& root) const;

    std::optional<std::vector<std::string>> ceiling_;  // GAIA_ALLOWED_PATHS, spelled; set once

    mutable std::mutex mu_;  // guards roots_, remedy_, scratch_, readOnly_ and readOnlyRoots_
    std::vector<std::string> roots_;
    std::string remedy_;
    std::string scratch_;
    std::function<std::vector<std::string>()> readOnly_;
    std::vector<std::string> readOnlyRoots_;  // the roots of a forReading() view that are read-only
};

} // namespace gaia
