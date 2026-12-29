// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// check_cli_setup and install_cli: get a skill's command line tool installed instead of
// giving up. The native counterpart of the Python agent's tools of the same names
// (src/gaia/agents/tools/cli_setup_tools.py, src/gaia/skills/binary_setup.py).
//
// The model picks which tool to set up, never what runs: the commands come from a fixed
// table here, and the `command` argument of install_cli only shows the user what will run.
// sign_in_cli only sends the device code to the host display, never to the model.

#pragma once

#include <gaia/scratchpad_tools.h>
#include <gaia/media_tools.h>
#include <gaia/tool_access.h>

#include "skill_packages.h"

#include <functional>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include <gaia/approval_text.h>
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
    std::set<std::string> requiredScopes;
};

/// The policy for `binary` (case-insensitive), or nullptr: GAIA offers to set up only tools it has one for.
const CliPolicy* cliPolicy(const std::string& binary);

/// Programs an install left unfound, kept for the request that ran it: running the install again changes nothing.
struct CliInstallLedger {
    std::string request;
    std::set<std::string> unreachable;
};

/// What is around the setup tools: where programs are found and how a command runs.
/// Tests replace these; the defaults are the real machine.
struct CliSetupHost {
    std::function<bool(const std::string& program)> which;
    std::function<ProcessResult(const std::string& commandLine, int timeoutMs)> run;
    std::function<void(const std::string&)> showDeviceCode;
    std::function<bool()> cancelled;
    std::function<void()> refreshPath;  // after an install: pick up PATH entries it added
    std::string platform;               // "darwin", "win32" or "linux"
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

ToolInfo checkCliSetupTool(CliSetupHost host = realCliSetupHost());
/// Policy CONFIRM with no "always allow": a person approves the exact command every time.
ToolInfo installCliTool(CliSetupHost host = realCliSetupHost());
ToolInfo signInCliTool(CliSetupHost host);

/// Tools that change what the agent is told in every later chat: a person reads each change.
inline bool changesLearnedSkills(const std::string& tool) {
    return tool == "review_skill_suggestion" || tool == "dismiss_skill_suggestion" ||
           tool == "undo_skill_changes";
}

inline bool isDesktopTool(const std::string& tool) {
    return tool == "read_clipboard" || tool == "write_clipboard" || tool == "list_windows" ||
           tool == "notify_desktop";
}

/// Tools a person must approve even where approvals are otherwise answered by a switch.
inline bool needsPersonToApprove(const std::string& tool, const json& args = nullptr) {
    if (tool == "add_watch_directory" || tool == "download_file" || (tool == "file_write" && args.contains("from_document"))) return true;
    if (tool == "transcribe_media" && args.contains("file_path") && args["file_path"].is_string() &&
        MediaTools::onlineRecording(args["file_path"].get<std::string>())) return true;
    if (tool == kMcpQuestionPrompt) return true;
    if (readsOnly(tool, args)) return false;
    // A starter skill's own check says which of its calls only a person may answer.
    if (tool == "run_skill_tool" && args.is_object() && args.contains("_shown"))
        return args["_shown"].value("_needs_person", false);
    return tool == "bookmark" || isScratchpadTool(tool) || modifiesSkillLibrary(tool) || tool == "run_skill_tool" ||
           tool == "install_cli" || tool == "sign_in_cli" || tool == "browser_upload" || changesLearnedSkills(tool) ||
           tool == "share_engineering_context" || tool == "append_engineering_context" ||
           tool == "approve_engineering_code" || tool == "start_gaia_fix" ||
           tool == "revoke_engineering_context" || tool == "open_engineering_app";
}

}  // namespace gaia
