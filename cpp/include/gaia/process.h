// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Cross-platform process execution utility for the GAIA C++ agent framework.
// Replaces the ad-hoc runShell() pattern in example agents with a proper
// library function that handles timeouts, output capping, working directory,
// and environment variables.

#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "gaia/export.h"

namespace gaia {

/// A lock shared by every process on this machine that names it, held until
/// destroyed. Released by the OS if the holder dies, so a crash never wedges it.
/// On POSIX it is `<temp>/gaia-<name>.lock`; a link, folder or file with a
/// second name there is refused, and an existing file's mode is left alone.
class GAIA_API MachineLock {
public:
    /// name: letters, digits, '-' and '_' only.
    explicit MachineLock(const std::string& name);
    ~MachineLock();

    MachineLock(const MachineLock&) = delete;
    MachineLock& operator=(const MachineLock&) = delete;

    /// Wait up to timeoutMs (0 = just try). True once held.
    bool acquire(int timeoutMs);
    bool held() const { return held_; }

private:
    void* handle_ = nullptr;  // the mutex (Windows) or lock file descriptor (POSIX)
    bool held_ = false;
};

/// Result of a process execution.
struct GAIA_API ProcessResult {
    std::string stdout_output;  ///< Captured stdout: its first maxOutputBytes
    std::string stderr_output;  ///< Captured stderr: its first maxOutputBytes
    std::string stdoutTail;     ///< The end of the stdout past maxOutputBytes, at most maxTailBytes of it
    std::string stderrTail;     ///< The end of the stderr past maxOutputBytes, at most maxTailBytes of it
    std::uint64_t stdoutDropped = 0;  ///< Bytes of stdout past maxOutputBytes, stdoutTail included
    std::uint64_t stderrDropped = 0;  ///< Bytes of stderr past maxOutputBytes, stderrTail included
    int exitCode = -1;          ///< Process exit code (-1 if not started)
    bool timedOut = false;      ///< True if process was killed due to timeout
    bool cancelled = false;     ///< True if a CommandCancelScope ended it early

    /// True when bytes of either stream were not kept: more came after the cap than the tail holds.
    bool outputCut() const { return stdoutDropped > stdoutTail.size() || stderrDropped > stderrTail.size(); }

    /// stdout as one text: all of it when it fit the cap, else its start, a line saying how many
    /// bytes were left out, and its end. Cut between characters when the output is UTF-8.
    std::string stdoutText() const;
    /// The same for stderr.
    std::string stderrText() const;
};

/// While one is alive, a command this thread runs through ProcessRunner or a
/// ShellSession is ended, with everything it started, as soon as `cancelled`
/// returns true. The check is polled a few dozen times a second from the
/// thread that runs the command, and scopes nest.
class GAIA_API CommandCancelScope {
public:
    explicit CommandCancelScope(std::function<bool()> cancelled);
    ~CommandCancelScope();

    /// True when a scope alive on this thread says to stop.
    static bool requested();

    CommandCancelScope(const CommandCancelScope&) = delete;
    CommandCancelScope& operator=(const CommandCancelScope&) = delete;

private:
    std::function<bool()> check_;
    const std::function<bool()>* previous_;
};

/// While one is alive, every process this thread starts through ProcessRunner or a
/// ShellSession gets `vars` on top of its environment, whatever the call or an earlier
/// command set for those names. A ShellSession never keeps them: a command can't export one
/// away for the next, and a session used later without the scope runs without them. Scopes
/// nest, the inner one winning a name both set. An empty `vars` changes nothing.
class GAIA_API ChildEnvScope {
public:
    explicit ChildEnvScope(std::map<std::string, std::string> vars);
    ~ChildEnvScope();

    /// The variables of the scopes alive on this thread; empty with none.
    static const std::map<std::string, std::string>& current();

    ChildEnvScope(const ChildEnvScope&) = delete;
    ChildEnvScope& operator=(const ChildEnvScope&) = delete;

private:
    std::map<std::string, std::string> vars_;
    const std::map<std::string, std::string>* previous_;
};

/// While one is alive, a command this thread runs through ProcessRunner or a
/// ShellSession hands `onOutput` each piece of stdout or stderr as it is read,
/// and an empty piece about ten times a second while it waits, so a caller can
/// send on what it holds. On Windows pieces come from reader threads, so
/// `onOutput` must be safe to call from two threads at once. Scopes nest.
class GAIA_API CommandOutputScope {
public:
    explicit CommandOutputScope(std::function<void(const std::string&)> onOutput);
    ~CommandOutputScope();

    CommandOutputScope(const CommandOutputScope&) = delete;
    CommandOutputScope& operator=(const CommandOutputScope&) = delete;

private:
    std::function<void(const std::string&)> onOutput_;
    const std::function<void(const std::string&)>* previous_;
};

/// The last `maxLines` lines of `text` that hold something, as a terminal shows
/// them: a carriage return starts its line over, and escape sequences and other
/// control characters are dropped. A last line still being written counts.
GAIA_API std::vector<std::string> lastOutputLines(const std::string& text, size_t maxLines);

/// Cross-platform process execution utility.
///
/// Provides static methods to run shell commands and capture their output,
/// with support for timeouts, output capping, working directory override,
/// and environment variable injection.
///
/// @note NOT fully thread-safe when the `cwd` parameter is used: the working
/// directory is changed with a process-wide chdir, so concurrent calls with
/// different folders interfere. `env` is safe: the variables are given to the
/// child alone and this process's environment is never changed. Use
/// ShellSession below for a working folder: it applies it inside the child
/// shell and so never mutates the calling process.
///
/// Example:
/// @code
///   auto result = gaia::ProcessRunner::run("echo hello", 5000);
///   if (result.exitCode == 0) {
///       std::cout << result.stdout_output;
///   }
/// @endcode
class GAIA_API ProcessRunner {
public:
    /// Run a command and capture output.
    ///
    /// @param command         Shell command string to execute
    /// @param timeoutMs       Timeout in milliseconds (0 = no timeout, default 30000)
    /// @param cwd             Working directory (empty = inherit current)
    /// @param env             Additional environment variables (merged with current). A name that is empty or holds
    ///                        '=', or a NUL byte in a name or value, throws std::invalid_argument.
    /// @param maxOutputBytes  Maximum bytes to capture from the start of each stream (default 64 KB)
    /// @param maxTailBytes    Bytes to also keep from the end of a stream longer than that (default none).
    ///                        The rest is read and dropped; ProcessResult counts it.
    /// @return ProcessResult with captured output and exit code
    static ProcessResult run(
        const std::string& command,
        int timeoutMs = 30000,
        const std::string& cwd = "",
        const std::map<std::string, std::string>& env = {},
        size_t maxOutputBytes = 65536,
        size_t maxTailBytes = 0
    );

    /// Convenience: run and return stdout only, throw on non-zero exit.
    ///
    /// @param command    Shell command string to execute
    /// @param timeoutMs  Timeout in milliseconds (0 = no timeout, default 30000)
    /// @param cwd        Working directory (empty = inherit current)
    /// @return Captured stdout on success
    /// @throws std::runtime_error on non-zero exit, timeout, or execution failure
    static std::string runOrThrow(
        const std::string& command,
        int timeoutMs = 30000,
        const std::string& cwd = ""
    );
};

/// A shell whose working directory and environment survive between commands.
///
/// `ProcessRunner::run()` is one-shot: `cd build` in one call is invisible to
/// the next, and so is `export CC=clang`. That is materially worse than a
/// human terminal for the build/test loop an agent spends most of its time in,
/// and no system prompt can fix it — the state simply is not there to observe.
/// A ShellSession keeps it.
///
/// The security model is unchanged. This class only preserves state; it does
/// not decide what may run. The `bash_execute` tool that uses it keeps its
/// `ToolPolicy::CONFIRM` policy and its output cap, both of which apply per
/// command exactly as before.
///
/// Thread-safety, and why this is better than ProcessRunner::run(cwd, env):
/// `run()` implements cwd with a process-wide `chdir`, so two concurrent
/// calls with different folders corrupt each other. A ShellSession
/// never mutates the parent process — the working directory and the variables
/// are applied inside the child shell — so distinct sessions are safe to use
/// concurrently. Calls on the *same* session are serialized by an internal
/// mutex, because they share one logical shell state.
///
/// How the state round-trips: for a POSIX shell (including Git Bash or MSYS
/// on Windows), the session keeps one shell process alive and sends it a
/// small wrapper script per command that sources the command from its own file,
/// resets shell options (`IFS`, `-e`, `-u`, `-f`, etc.), writes the resulting
/// `pwd` and environment to a side file, and signals completion with unique
/// stdout/stderr sentinels (stripped before returning output) plus a side exit
/// code file so permanent fd redirections (`exec 2>/dev/null`) still finish and
/// recycle the shell. The side file — rather than the command's own output — is
/// what keeps the output cap honest and the captured stdout free of bookkeeping
/// noise. A command that calls `exit`, times out, or is cancelled ends the shell
/// before that bookkeeping runs; the session keeps its previous state and spawns
/// a fresh shell on the next call. `reset()` also closes the live shell so
/// functions, aliases and unexported variables are discarded. Windows without a
/// POSIX shell still runs each command as a one-shot cmd.exe batch script.
/// If the parent process updates its environment (for example after installing
/// a CLI tool and refreshing `PATH`), the next `run()` respawns the shell so
/// it inherits the change while keeping unaffected session overrides and `cwd`.
/// Background jobs started with `&` share the live shell's process group
/// (POSIX) or job (Windows), so a timeout or cancel on a later command ends
/// them too. While idle, nobody reads the shell's output pipes, so a chatty
/// background job should redirect its stdout/stderr to a file or `/dev/null`
/// (otherwise it stalls once the pipe buffer fills, and up to 256 KB written
/// while idle is discarded before the next command).
///
/// Windows without a POSIX shell: commands run as a cmd.exe batch script,
/// because keeping `cd` and `set` requires running in the same interpreter and
/// cmd only offers that to a script. `%VAR%` expansion is identical to a
/// prompt, but a `for` loop variable is written `%%i` rather than `%i`, and
/// `%1`-`%9` are the (empty) script arguments rather than literal text. When a
/// bash is present — Git Bash, MSYS, WSL, which `BashTools::detectShell()`
/// prefers — none of this applies and commands run as ordinary shell script.
///
/// Two further properties of the generated script are worth knowing:
///   - stdin is `/dev/null`. An interactive command (`git commit` opening an
///     editor, `sudo`, `npm login`) returns immediately instead of sitting
///     until the timeout, because a tool call has no way to answer it.
///   - A timeout or a cancel (see CommandCancelScope) ends the command's whole
///     tree, not just the shell: every descendant on Linux, even one in a
///     session of its own; its process group on macOS; its job on
///     Windows. A build or test command spawns children, and leaving them
///     running is what makes a timed-out build loop worse than useless.
///
/// Folders, commands and variables are UTF-8 strings on every platform.
///
/// Example:
/// @code
///   gaia::ShellSession shell;
///   shell.run("cd /tmp && export BUILD=release");
///   auto result = shell.run("pwd && echo $BUILD");  // /tmp, release
/// @endcode
class GAIA_API ShellSession {
public:
    /// @param startCwd  Initial working directory (empty = process cwd)
    /// @param shell     Shell to run commands with. Empty means `/bin/sh` on
    ///                  POSIX and cmd.exe on Windows. Naming a POSIX shell on
    ///                  Windows (Git Bash, MSYS, WSL) makes the session
    ///                  generate a shell script for it instead of a batch file.
    explicit ShellSession(const std::string& startCwd = "",
                          const std::string& shell = "");
    ~ShellSession();

    ShellSession(const ShellSession&) = delete;
    ShellSession& operator=(const ShellSession&) = delete;
    ShellSession(ShellSession&&) noexcept;
    ShellSession& operator=(ShellSession&&) noexcept;

    /// Run a command in the session, then absorb any cwd/environment change
    /// it made. Output capping and timeout semantics match ProcessRunner::run.
    ///
    /// @param command         Shell command to execute
    /// @param timeoutMs       Timeout in milliseconds (0 = no timeout)
    /// @param maxOutputBytes  Maximum bytes captured from the start of each stream
    /// @param maxTailBytes    Bytes also kept from the end of a longer stream
    ProcessResult run(const std::string& command,
                      int timeoutMs = 30000,
                      size_t maxOutputBytes = 65536,
                      size_t maxTailBytes = 0);

    /// Current working directory of the session.
    std::string cwd() const;

    /// The directory the session started in, which reset() returns to.
    std::string startCwd() const;

    /// Set the working directory. Returns false when the path is not an
    /// existing directory (and leaves the session unchanged).
    bool setCwd(const std::string& dir);

    /// Variables the session has diverged from the parent process
    /// environment — what a command exported, minus what was inherited.
    std::map<std::string, std::string> environment() const;

    /// Set a variable for subsequent commands in this session.
    void setEnv(const std::string& name, const std::string& value);

    /// Forget every environment change and return to the starting directory.
    void reset();

    /// Process-wide default session, so a stateless tool callback can still
    /// participate in one continuous shell.
    static ShellSession& shared();

    /// Delete the temp files (gaia_shell_<pid>_*) of sessions whose process is
    /// gone, left behind when it was killed mid-command. Returns how many.
    /// Runs once, when the first session is created.
    static size_t removeStaleTempFiles();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

/// `command` with each unquoted redirection to cmd.exe's null device (`2>nul`, `>NUL:`, `<\\.\NUL`)
/// pointed at /dev/null instead. A ShellSession on Windows applies it before a POSIX shell runs a
/// command, since to bash `nul` is a file name. Quoted text and heredoc bodies are left alone.
GAIA_API std::string rewriteCmdNullRedirects(const std::string& command);

/// Windows: the home folder a ShellSession gives a POSIX shell when HOME is not set, chosen as
/// Git Bash chooses it: HOMEDRIVE and HOMEPATH when that folder exists, else USERPROFILE. Forward
/// slashes. "" when HOME is set or neither folder exists, and always "" off Windows.
GAIA_API std::string shellHomeFallback();

/// Windows: the full path of a bare program name found in an absolute PATH folder, trying
/// .com, .exe, .bat and .cmd in each folder unless the name has an extension. Never the working
/// folder, which may hold a planted copy. "" when absent, and always "" off Windows.
GAIA_API std::string findProgramOnPath(const std::string& program);

/// Every match findProgramOnPath would consider, in PATH order (one per folder). Empty off Windows.
GAIA_API std::vector<std::string> findProgramsOnPath(const std::string& program);

/// Whether `path` is one of macOS's /usr/bin placeholders (git, python3, clang…) on a Mac
/// without the developer tools, where running it opens Apple's "install the tools" dialog
/// instead. Pure, so every platform tests it; appleToolStub() asks the running Mac.
GAIA_API bool isAppleToolStub(const std::string& path, bool developerToolsPresent);

/// isAppleToolStub for this Mac, asking `xcode-select -p` once. Always false off macOS.
GAIA_API bool appleToolStub(const std::string& path);

/// Windows: `relative` under the system folder (System32), as UTF-8, e.g. "tar.exe". Throws when
/// Windows won't report that folder. Always "" off Windows.
GAIA_API std::string systemProgramPath(const std::string& relative);

} // namespace gaia
