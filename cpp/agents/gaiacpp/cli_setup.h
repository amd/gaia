// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// check_cli_setup and install_cli: get a skill's command line tool installed instead of
// giving up. The native counterpart of the Python agent's tools of the same names
// (src/gaia/agents/tools/cli_setup_tools.py, src/gaia/skills/binary_setup.py).
//
// The model picks which tool to set up, never what runs: the commands come from a fixed
// table here, and the `command` argument of install_cli only shows the user what will run.
// sign_in_cli: the CLI's own browser sign-in, with its one-time code shown to the user only.

#pragma once

#include <functional>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include <gaia/process.h>
#include <gaia/types.h>

namespace gaia {

/// How one command line tool is installed and checked. Data, not code.
struct CliPolicy {
    std::string binary;
    std::string summary;
    std::string installHint;
    std::string installDocsUrl;
    /// {platform prefix ("darwin", "win32"), argv} the install runs; a platform absent has none.
    std::vector<std::pair<std::string, std::vector<std::string>>> installCommands;
    std::vector<std::string> authStatusArgv;  // after the binary; empty = needs no sign-in
    std::vector<std::string> authLoginArgv;
    int authLoginTimeoutSeconds = 600;  // how long the user has to finish in the browser
    std::set<std::string> requiredScopes;
};

/// The policy for `binary` (case-insensitive), or nullptr: GAIA offers to set up only tools it has one for.
const CliPolicy* cliPolicy(const std::string& binary);

/// Programs an install left unfound, kept for the request that ran it: running the install again changes nothing.
struct CliInstallLedger {
    std::string request;
    std::set<std::string> unreachable;
};

/// A browser sign-in a CLI is running.
struct CliLogin {
    virtual ~CliLogin() = default;
    virtual std::string output() = 0;  ///< everything it has printed so far
    virtual bool running() = 0;
    virtual int exitCode() = 0;        ///< once it is no longer running
    virtual void cancel() = 0;         ///< end it and everything it started; safe to call twice
};

/// What is around the setup tools: where programs are found and how a command runs.
/// Tests replace these; the defaults are the real machine.
struct CliSetupHost {
    std::function<bool(const std::string& program)> which;
    std::function<ProcessResult(const std::string& commandLine, int timeoutMs)> run;
    std::function<void()> refreshPath;  // after an install: pick up PATH entries it added
    std::string platform;               // "darwin", "win32" or "linux"
    /// Start `commandLine` and return at once. The child must not be able to launch a browser
    /// through an environment hook (GH_BROWSER, BROWSER): the user opens the page themselves.
    std::function<std::unique_ptr<CliLogin>(const std::string& commandLine)> startLogin;
    std::function<void(const std::string& text)> tellUser;  // shown to the user, never sent to the model
    std::function<bool()> cancelled;                        // true once the user pressed Stop
    std::function<void(int ms)> pause;                      // between looks at a running sign-in
    int codeWaitMs = 45000;                                 // how long the CLI has to print its one-time code
    std::function<std::string()> request;  // names the user request being served; the ledger resets when it changes
    std::shared_ptr<CliInstallLedger> ledger = std::make_shared<CliInstallLedger>();
};
CliSetupHost realCliSetupHost();

/// The install command for `binary` on `platform`, or "" when GAIA has none there.
std::string cliInstallCommand(const std::string& binary, const std::string& platform);

/// check_cli_setup: read-only. One of missing, unauthenticated, env_token, insufficient_scopes, ready.
json checkCliSetup(const std::string& binary, const CliSetupHost& host);

/// install_cli: installs with the table's command. `command` must equal it, or the call is refused.
json installCli(const std::string& binary, const std::string& command, const CliSetupHost& host);

/// sign_in_cli: runs the CLI's browser sign-in, shows the user its one-time code and waits for the CLI
/// to finish. `command` must equal the table's sign-in command, or the call is refused. The code is
/// never in the result.
json signInCli(const std::string& binary, const std::string& command, const CliSetupHost& host);

ToolInfo checkCliSetupTool(CliSetupHost host = realCliSetupHost());
/// Policy CONFIRM with no "always allow": a person approves the exact command every time.
ToolInfo installCliTool(CliSetupHost host = realCliSetupHost());
/// Policy CONFIRM with no "always allow", on demand.
ToolInfo signInCliTool(CliSetupHost host = realCliSetupHost());

/// Tools that change what the agent is told in every later chat: a person reads each change.
inline bool changesLearnedSkills(const std::string& tool) {
    return tool == "review_skill_suggestion" || tool == "dismiss_skill_suggestion" ||
           tool == "undo_skill_changes";
}

/// Tools a person must approve even where approvals are otherwise answered by a switch.
inline bool needsPersonToApprove(const std::string& tool) {
    return tool == "install_cli" || tool == "sign_in_cli" || changesLearnedSkills(tool);
}

}  // namespace gaia
