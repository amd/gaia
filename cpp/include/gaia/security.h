// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Security utilities for the GAIA C++ agent framework.
// Provides path validation, shell argument safety checks, and a persistent
// "always allow" store for tool confirmation.

#pragma once

#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <vector>

#include "gaia/export.h"
#include "gaia/types.h"

namespace gaia {

// ---------------------------------------------------------------------------
// Path and shell argument utilities
// ---------------------------------------------------------------------------

/// Validate that requestedPath is inside basePath (prevents path traversal).
/// Uses platform realpath/GetFullPathName to canonicalize both paths before
/// comparing. Returns false on resolution failure or if requestedPath escapes.
GAIA_API bool validatePath(const std::string& basePath, const std::string& requestedPath);

/// Check whether arg is safe to pass to a shell command without quoting.
/// Returns false for empty strings and strings containing shell metacharacters.
/// Generalizes the ad-hoc checks in wifi_agent.cpp / test_tool_integration.cpp.
GAIA_API bool isSafeShellArg(const std::string& arg);

/// What an "always allow" for a shell command covers: the program for a short
/// list of single-purpose programs ("pytest", "mkdir") unless a flag makes it
/// run another program or write a file (rg --pre, sort -o), program + subcommand
/// for tools whose subcommands differ in risk ("git status", "npm test"), and
/// the exact command for everything else: interpreters, wrappers, unknown
/// programs, and anything that chains, pipes, quotes, substitutes or redirects.
GAIA_API std::string shellCommandScope(const std::string& command);

/// Split a command line into segments at ; | && || and each segment into words
/// with quotes removed, the way `posixShell` (bash) or cmd.exe would. False
/// when the line holds anything that could run or write something else: & or
/// a redirection, an expansion, a backslash bash would consume, an unbalanced
/// quote, or a quoted program name.
GAIA_API bool splitShellCommand(const std::string& line, bool posixShell,
                                std::vector<std::vector<std::string>>& segments);

/// True for a command that only reads: programs from a short list that have
/// no flag that writes or runs code (ls, cat, grep, find without
/// -exec/-delete...), piped or chained, no expansion, no network share, and no
/// redirection except discarding output to that shell's own null device.
/// Under cmd.exe (`posixShell` false) only the built-ins dir, type, cd and
/// echo. It says nothing about where the command reads; see
/// Workspace::readsStayInside(). Anything uncertain is false.
GAIA_API bool isReadOnlyShellCommand(const std::string& command, bool posixShell = true);

/// `command` without the redirections that only throw output away or join the two streams
/// (` 2>/dev/null `, ` >/dev/null `, ` 2>&1 `, and cmd.exe's ` 2>nul `, ` >nul `), each as a word of
/// its own outside quotes. Inside quotes the same text is part of a name and stays.
/// `anyNullDevice` drops both shells' null devices, for a caller that has not picked a shell.
GAIA_API std::string dropQuietRedirections(const std::string& command, bool posixShell, bool anyNullDevice = false);

/// Whether the shell could expand the wildcard word `pattern` to the file name `name`. Errs
/// toward yes: a bracket expression, whatever is in it, is taken to match any one character.
GAIA_API bool shellWildcardMayMatch(const std::string& pattern, const std::string& name);

struct ToolInfo;

/// Why `tool` must not run while the internet is off for a chat, or "" when
/// the call stays on this PC: web_fetch to another host, any MCP tool, a shell
/// command that goes online, or a fetch of a remote URL.
/// `shellEnv` and `shellCwd` are what the shell session holds (exported variables, its folder),
/// so a program named by `$TOOL` or a script named by a relative path is found.
GAIA_API std::string internetRefusal(const ToolInfo& tool, const json& args,
                                     const std::map<std::string, std::string>& shellEnv = {},
                                     const std::string& shellCwd = "");

/// Why a shell command must not run while web access is off for a run, or ""
/// when it does not fetch from the web: curl, wget or a PowerShell web request
/// to another host, a download tool, or interpreter code (inline, in a
/// heredoc or here-string, or piped in) that makes a network call. Wrappers
/// such as sudo, timeout and uv run are seen through, and the command string
/// of sh -c, cmd /c and text piped into a shell are read as command lines.
/// Also refused: a program that reaches another computer by any protocol (nc,
/// ssh, scp, dig, git on a saved remote), found through find -exec, xargs, env,
/// eval, sh -c and osascript's do shell script; a script file whose text
/// connects, decodes and runs text, or starts such a program; and a command
/// whose program is decided while it runs (a name built from variables, text
/// piped into a shell), since nothing can be said about it.
/// Package installs and connectors are not judged here, and neither is a
/// build or test tool or a compiled program. The check reads the command; it
/// is not a network sandbox. OS-level isolation is tracked in #4609.
GAIA_API std::string webFetchRefusal(const ToolInfo& tool, const json& args,
                                     const std::map<std::string, std::string>& shellEnv = {},
                                     const std::string& shellCwd = "");

/// The folder GAIA keeps this user's files in: $GAIA_HOME when set, else
/// .gaia under the home folder (USERPROFILE on Windows, HOME elsewhere).
/// Empty when neither is set. Every per-user default path starts here.
GAIA_API std::string gaiaHome();

/// Create a terminal-based confirm callback. Prompts on stderr, reads stdin.
/// Auto-installed by Agent for interactive (non-silent) agents.
GAIA_API ToolConfirmCallback makeStdinConfirmCallback();

// ---------------------------------------------------------------------------
// AllowedToolsStore — persistent "always allow" permissions
// ---------------------------------------------------------------------------

/// Persists the set of tool names that a user has permanently approved.
///
/// Storage: ~/.gaia/security/allowed_tools.json (POSIX)
///          %USERPROFILE%\.gaia\security\allowed_tools.json (Windows)
///
/// The store is global to all GAIA instances on the machine. An Agent creates
/// one instance and passes it to ToolRegistry via setAllowedToolsStore().
class GAIA_API AllowedToolsStore {
public:
    /// Construct with the default config directory (~/.gaia/security/).
    AllowedToolsStore();

    /// Construct with an explicit directory path. An empty path keeps the
    /// answers in memory only (one chat's "always").
    explicit AllowedToolsStore(const std::string& dir);

    /// Check whether toolName has been permanently allowed.
    bool isAlwaysAllowed(const std::string& toolName) const;

    /// Add toolName to the always-allowed set and persist to disk.
    void addAlwaysAllowed(const std::string& toolName);

    /// Remove toolName from the always-allowed set and persist to disk.
    void removeAlwaysAllowed(const std::string& toolName);

    /// Remove all permanently-allowed tools and persist to disk.
    void clearAll();

    /// Return all permanently-allowed tool names.
    std::vector<std::string> allAllowed() const;

private:
    std::string filePath_;
    std::set<std::string> allowed_;
    mutable std::mutex mu_;

    void load();
    void save() const;
    static std::string defaultConfigDir();
};

} // namespace gaia
