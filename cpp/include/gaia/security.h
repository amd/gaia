// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Security utilities for the GAIA C++ agent framework.
// Provides path validation, shell argument safety checks, and a persistent
// "always allow" store for tool confirmation.

#pragma once

#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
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
/// for tools whose subcommands differ in risk ("git status", "npm test") unless
/// a build tool or runner (make, npm, cmake) is given a quoted argument, git is given
/// --output, or a command that may run or save its input is given text there other than
/// plain words (echo y | npm init), and
/// the exact command for everything else: interpreters, wrappers, unknown
/// programs, and anything that quotes, substitutes or redirects. A line joined
/// by && || ; | covers every program in it ("cmd:mkdir, cp"), leaving out a cd
/// or read filter (| head) only where isReadOnlyShellCommand() would run that
/// part unasked under `posixShell`; it is exact when any part is, or when it deletes.
/// A brace list is covered only as written, except for plain file commands inside the folder.
/// Code run by an interpreter is named too, for this chat only: "chat:python", "chat:python -m http.server".
GAIA_API std::string shellCommandScope(const std::string& command, bool posixShell = true);

/// shellCommandScope() for a call that may be granted, or "" for one approved a single time only
/// (approvedOneTimeOnly()) or that GAIA can't read with certainty (ShellJudgement::uncertain).
GAIA_API std::string shellGrantScope(const std::string& command, bool posixShell = true);

/// Whether a yes to `command` covers that one run only (`gh auth token`, `git push`), so no "always".
GAIA_API bool approvedOneTimeOnly(const std::string& command, bool posixShell = true);

/// Whether a scope from shellCommandScope() names a program that deletes or discards work ("rm", "git reset").
GAIA_API bool shellScopeDeletes(const std::string& scope);

/// Split a command line into segments at ; | && || and each segment into words
/// with quotes removed, the way `posixShell` (bash) or cmd.exe would. False
/// when the line holds anything that could run or write something else: & or
/// a redirection, an expansion, a backslash bash would consume (inside "..." it
/// keeps one before most characters, as in "a\|b"), an unbalanced quote, or a quoted program name. Under cmd.exe ; does not split segments:
/// words end at it, at , and =, and at cmd's other blanks; a control or
/// non-ASCII character, or a cd folder holding , ; or =, is false there.
GAIA_API bool splitShellCommand(const std::string& line, bool posixShell,
                                std::vector<std::vector<std::string>>& segments);

/// `command` without the redirections that only discard output or merge stderr
/// into it (2>/dev/null, >/dev/null, 2>&1; nul under cmd.exe and Git Bash), so what is left
/// can go to splitShellCommand(). Any other redirection stays.
GAIA_API std::string dropQuietRedirects(const std::string& command, bool posixShell);

/// `command` with each `$?` in the words of a bash `echo` written as a number, which is all
/// it can expand to, so the line can go to splitShellCommand(). Every other `$` stays.
GAIA_API std::string echoedExitStatusAsNumber(const std::string& command);

/// True for a command that only reads: programs from a short list that have
/// no flag that writes or runs code (ls, cat, grep, find without
/// -exec/-delete...), or used in a form that has none (sort with ordering flags,
/// uniq with flags only, sed -n '1,5p'), piped or chained, no expansion but `$?` in an echo, no network share, and no
/// redirection except discarding output to that shell's own null device.
/// A word that names a dot-file or dot-folder (.env.staging, .config/x) is false:
/// no list of credential names keeps up with them. `.` and `./x` are plain.
/// Under cmd.exe (`posixShell` false) only the built-ins dir, type, cd and
/// echo. It says nothing about where the command reads; see
/// Workspace::readsStayInside(). Anything uncertain is false. `cwd` is where the shell stands
/// (the process's folder when empty): on Windows a dot-folder written with backslashes is
/// looked for there.
GAIA_API bool isReadOnlyShellCommand(const std::string& command, bool posixShell = true,
                                     const std::string& cwd = "");

/// Why `command` may not run because it reads a credential file, or "" when it names none.
/// Counts a file given to a program that prints, searches, copies, encodes or uploads it
/// (cat, grep, sed, cp, base64, openssl, Get-Content, curl -F x=@f...), one read with `<`,
/// and one sourced. Relative words resolve against `cwd` ("" = the current folder); a bare
/// word counts only when that file exists, since grep's pattern is no file. A wildcard or a
/// folder search is left to shellFolderWideCredentialRefusal() in gaia/workspace.h.
/// A file `outsideShare` is true for is judged by its spelling and never opened, and an upload
/// of one is refused. No approval lifts this refusal.
GAIA_API std::string shellCredentialReadRefusal(
    const std::string& command, const std::string& cwd,
    const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// Set to "1" in every process an agent's tool starts, and inherited by what that starts.
/// `gaia skill`, `gaia trust` and `gaia project` refuse to run under it (gaia.skills.human_only).
inline constexpr const char* kAgentChildEnvVar = "GAIA_AGENT_CHILD";

/// The `gaia` command in `command` that only the user may run from their own terminal:
/// "gaia skill", "gaia trust" or "gaia project", however `gaia` is spelled (a path, a shim,
/// python -m gaia) and inside a script handed to an interpreter; kAgentChildEnvVar when the
/// line names that variable; "" otherwise. An early check: the commands refuse an agent too.
GAIA_API std::string humanOnlyShellCommand(const std::string& command);

/// The refusal for `command`, which runs what humanOnlyShellCommand() gave as `spelled`.
GAIA_API std::string humanOnlyRefusal(const std::string& command, const std::string& spelled);

/// The approval note for `command` when a fetcher on it (curl, wget, fetch, or a
/// PowerShell Invoke-WebRequest/Invoke-RestMethod under any spelling) reaches
/// a local or private address, or "" when none does. A host written as an IP
/// literal is judged by the web tools' own address screen
/// (WebTools::blockedLiteralAddress) with no name lookup, so decimal, octal,
/// hex and short loopback forms, RFC1918, link-local and cloud-metadata
/// addresses and private IPv6 forms count; a name counts only when it is
/// localhost or a name that always answers locally. Honors
/// GAIA_WEB_FETCH_ALLOW_PRIVATE and GAIA_WEB_ALLOWED_HOSTS as the web tools
/// do. gaiacpp shows it on an approval card each time, never covered by a
/// standing grant, as gaiapy asks once for the same command, and refuses the
/// command in a run nobody can approve, full access included.
/// Words a fetcher does not connect to (an -o output file, a header, data)
/// are not destinations.
GAIA_API std::string shellPrivateFetchNote(const std::string& command);

/// Why a shell command that fetches from the GAIA daemon's or the desktop app's own port on this
/// PC may not run, "" when it doesn't: a request there acts as the user's app, so no approval
/// allows it. The app's port counts only while the daemon runs this process.
GAIA_API std::string shellGaiaPortRefusal(const std::string& command);

struct ToolInfo;

/// Why `tool` must not run while the internet is off for a chat, or "" when
/// the call stays on this PC: web_fetch to another host, any MCP tool, install_cli, a shell
/// command that goes online, or a fetch of a remote URL.
/// `shellEnv` and `shellCwd` are what the shell session holds (exported variables, its folder),
/// so a program named by `$TOOL` or a script named by a relative path is found.
/// A script on a network share `outsideShare` is true for is refused unread, as in judgeShellCommand().
GAIA_API std::string internetRefusal(const ToolInfo& tool, const json& args,
                                     const std::map<std::string, std::string>& shellEnv = {},
                                     const std::string& shellCwd = "",
                                     const std::function<bool(const std::string&)>& outsideShare = nullptr);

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
                                     const std::string& shellCwd = "",
                                     const std::function<bool(const std::string&)>& outsideShare = nullptr);

/// The folder GAIA keeps this user's files in: $GAIA_HOME when set, else
/// .gaia under the home folder (USERPROFILE on Windows, HOME elsewhere).
/// Empty when neither is set. Every per-user default path starts here.
GAIA_API std::string gaiaHome();

/// Creates *dir* and its parents, then makes *dir* readable by this account
/// only (0700). The mode is left alone on Windows, whose profiles are
/// private. Throws std::runtime_error when it cannot.
GAIA_API void makePrivateDir(const std::string& dir);

/// Creates *path* empty and owner-only (0600) when missing, else clears its
/// group and other bits. A symlink is left alone. No-op on Windows. Throws
/// std::runtime_error when it cannot.
GAIA_API void makePrivateFile(const std::string& path);

/// Makes GAIA's homes and their chat, session, memory and log stores
/// owner-only, so an install from before GAIA did this is fixed at startup.
/// A home another account owns is skipped. Returns the homes it checked;
/// empty on Windows. Throws std::runtime_error when a mode can't be changed.
GAIA_API std::vector<std::string> hardenGaiaHome();

/// The folders GAIA_ALLOWED_PATHS narrows every agent's file scope to, as
/// absolute UTF-8 paths with links followed; nullopt when it is unset. Entries
/// are separated by ';' on Windows and ':' elsewhere. The setting only narrows:
/// a Workspace keeps the part of each root that lies inside one of these.
/// Throws std::invalid_argument when it is set but empty, or an entry is empty,
/// relative or missing.
GAIA_API std::optional<std::vector<std::string>> envAllowedPaths();

/// Prompt on stderr / read stdin to confirm one tool call.
/// When allowAlways is false, the "Always allow" option is omitted and never returned.
GAIA_API ToolConfirmResult promptStdinConfirm(const std::string& toolName, bool allowAlways = true);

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
/// A connector tool's grant (`mcp:<server>:<tool>`) is never written to that
/// file: its tool can do something different on the next call, so it lasts
/// this chat only, even when the store is otherwise persistent.
class GAIA_API AllowedToolsStore {
public:
    /// Construct with the default config directory (~/.gaia/security/).
    AllowedToolsStore();

    /// Construct with an explicit directory path. An empty path keeps the
    /// answers in memory only (one chat's "always").
    explicit AllowedToolsStore(const std::string& dir);

    /// Check whether toolName has been permanently allowed.
    bool isAlwaysAllowed(const std::string& toolName) const;

    /// Check whether toolName is a connector grant made in this chat. Such a
    /// grant is honoured and listed, but never written to file.
    bool isChatGrant(const std::string& toolName) const;
    /// Whether the answers kept cover `key`: the key itself, or every program a shell key names.
    bool covers(const std::string& key) const;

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
    /// Connector grants (`mcp:<server>:<tool>`): this chat's only, never saved or loaded.
    std::set<std::string> chatOnly_;
    mutable std::mutex mu_;

    void load();
    void save() const;
    static std::string defaultConfigDir();
};

} // namespace gaia
