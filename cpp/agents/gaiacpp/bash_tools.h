// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Shell tool callbacks for gaiacpp.
// Provides shell execution and environment inspection tools.

#pragma once

#include <memory>
#include <functional>
#include <string>

#include "gaia/export.h"
#include "gaia/process.h"
#include "gaia/tool_registry.h"
#include "gaia/types.h"

namespace gaia {

/// Shell tool callbacks for gaiacpp.
///
/// Provides five tools:
///   - bash_execute: Run a shell command with timeout and output capture
///   - env_inspect: Inspect the shell environment, OS, PATH, and installed tools
///   - get_system_info: OS, CPU model, GPU/NPU names, memory and disk figures
///   - get_shell_state: Read the shell session's current and starting working directory
///   - reset_shell_session: Return the shell session to its starting directory and clear exported variables
///
/// Usage:
///   BashTools::registerAll(agent.toolRegistry());
class BashTools {
public:
    /// Register all bash tools with the given registry.
    static void registerAll(ToolRegistry& registry);

    /// bash_execute: Execute a shell command.
    /// Args: {"command": string, "timeout_ms"?: int (default 120000)}
    /// Policy: CONFIRM (user must approve each command)
    /// Returns: {"stdout": string, "stderr": string, "exit_code": int, "timed_out": bool,
    ///           "cwd": string, "expected_exit"?: string, "note"?: string (a timeout, or a cwd
    ///           that is not the session's start folder)}
    /// On error: {"error": string}
    static ToolInfo bashExecute();

    /// The same tool running in `session` instead of the process-wide one, so
    /// two chats in one process keep separate folders and variables.
    static ToolInfo bashExecute(std::shared_ptr<ShellSession> session);

    /// A new session in `dir` ("" = the process's folder) using detectShell().
    static std::shared_ptr<ShellSession> newSession(const std::string& dir = "");

    /// The process-wide session bashExecute() runs in.
    static ShellSession& defaultSession();

    /// The shell commands run in: on Windows Git Bash / MSYS2 by quoted full
    /// path (never the WSL launcher), "" for cmd.exe; elsewhere bash, else sh.
    static std::string detectShell();

    /// Why `exitCode` from `command` is the program's answer (grep's 1 is "no match"),
    /// or "" when it is a failure. Judges only a single command or pipeline's last stage.
    static std::string answerExit(const std::string& command, int exitCode);

    /// env_inspect: Inspect the shell environment.
    /// Args: {} (no args)
    /// Policy: ALLOW (read-only inspection)
    /// Returns: {"shell": string, "os": string, "path": [string], "tools": {"name": bool}}
    static ToolInfo envInspect();

    /// How Python 3 starts on this machine.
    struct Python {
        std::string command;  ///< What to type in the shell: "python", "py -3" or "python3"; "" for none.
        std::string program;  ///< What gaiacpp itself runs: on Windows the quoted full path, so nothing in the working folder runs instead.
    };

    /// Python 3 as found on PATH now, skipping the Store's `python` alias, which runs nothing.
    /// Only a name that may not be Python 3 (`python3` on Windows, `python` elsewhere) is started to check.
    static Python findPython();

    /// get_system_info: the Python agent's tool of the same name, so "how much free disk space
    /// or memory do I have?" needs no shell command and no folder.
    /// Args: {} (no args)
    /// Policy: ALLOW (read-only, names no file)
    /// Returns: {"status": "success", "os", "cpu_model"?, "gpu_devices", "npu_devices", "cpu_count", "cpu_percent", "memory_total_gb",
    ///           "memory_available_gb", "memory_used_pct", "disk_total_gb", "disk_free_gb",
    ///           "disk_used_pct"}, with "note" naming any figure this machine would not give.
    /// Also "running_programs", "programs_using_most_memory" (names, never command lines), "battery"?
    /// and, with `serverHealth` (the model server's /health reply), "loaded_models".
    static ToolInfo systemInfo(std::function<json()> hardwareInfo = {}, std::function<json()> serverHealth = {});

    /// get_shell_state: Read the shell session's working directory without running a command.
    /// Args: {} (no args)
    /// Policy: ALLOW
    /// Returns: {"status": "success", "cwd": string, "start_cwd": string, "has_errors": false}
    static ToolInfo getShellState(std::shared_ptr<ShellSession> session = nullptr);

    /// reset_shell_session: Return the shell session to its starting directory and clear exported vars.
    /// Args: {} (no args)
    /// Policy: ALLOW
    /// Returns: {"status": "success", "message": string, "cwd": string, "has_errors": false}
    static ToolInfo resetShellSession(std::shared_ptr<ShellSession> session = nullptr);

private:
    // Implementation callbacks
    static json doBashExecute(ShellSession& session, const json& args);
    static json doEnvInspect(const json& args);
    static json doSystemInfo(const json& args, const std::function<json()>& hardwareInfo,
                             const std::function<json()>& serverHealth);

    /// Check if a command is available on PATH.
    /// Uses "which" on POSIX; on Windows a PATH scan that never looks in the working folder.
    static bool isToolAvailable(const std::string& toolName);

    /// Default command timeout in milliseconds: room for a short loop over a few builds or commits.
    static inline constexpr int DEFAULT_TIMEOUT_MS = 120000;
};

} // namespace gaia
