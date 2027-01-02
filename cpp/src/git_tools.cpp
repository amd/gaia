// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/git_tools.h"

#include "gaia/process.h"
#include "gaia/secrets.h"
#include "gaia/security.h"
#include "path_utils.h"
#include "text_util.h"
#include "tool_limits.h"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <filesystem>
#include <regex>
#include <sstream>
#include <string>
#include <vector>

namespace {

/// Most a repository's settings may take up before reading them counts as a failure.
constexpr std::size_t kMaxConfigBytes = 1024u * 1024u;

/// A ref or path the model passes: no shell characters, and nothing git would read as an option.
bool isSafeGitArg(const std::string& arg) {
    return gaia::isSafeShellArg(arg) && arg[0] != '-';
}

/// How to start git: `git` + command + `close` is the command line. False, with `failure`, when there is no git.
bool gitCommandLine(std::string& git, std::string& close, std::string& failure) {
#ifdef _WIN32
    // By full path: cmd.exe would run a git.bat or git.exe in the repository before the real one.
    const std::string gitPath = gaia::findProgramOnPath("git");
    if (gitPath.empty()) {
        failure = "git isn't installed, or isn't on PATH. Install Git for Windows, then try again.";
        return false;
    }
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    git = "\"\"" + gitPath + "\"";
    close = "\"";
#else
    std::istringstream path(gaia::getEnvVar("PATH"));
    for (std::string dir; std::getline(path, dir, ':');) {
        std::error_code ec;
        const std::filesystem::path candidate = std::filesystem::u8path(dir) / "git";
        if (dir.empty() || !std::filesystem::is_regular_file(candidate, ec)) continue;
        // The first git the shell would run; Apple's placeholder would open its installer instead.
        if (gaia::appleToolStub(candidate.u8string())) {
            failure = "git isn't installed: this Mac has no developer tools. Run `xcode-select --install` in "
                      "Terminal, or install git with Homebrew, then try again.";
            return false;
        }
        break;
    }
    git = "git";
    close.clear();
#endif
    return true;
}

/// Whether this repository's own settings name a program for git to start, so a git tool asks first.
/// Settings that can't be read count as naming one.
bool repoSettingsNameAProgram() {
    std::string git, close, failure;
    if (!gitCommandLine(git, close, failure)) return false;  // the tool reports the missing git itself
    // Reading settings starts no program (fsmonitor is off). An included file's settings are listed under
    // the scope of the file that includes it, so a repository's includes are judged like its own settings.
    const auto listed = gaia::ProcessRunner::run(
        git + " -c core.fsmonitor=false config --list --show-scope --includes -z" + close, 30000, "", {},
        kMaxConfigBytes + 1);
    if (listed.timedOut || listed.exitCode != 0 || listed.stdout_output.size() > kMaxConfigBytes) return true;
    // -z: "scope\0key\nvalue\0", or "scope\0key\0" for a key with no value.
    std::vector<std::string> fields;
    std::string field;
    for (const char c : listed.stdout_output) {
        if (c == '\0') {
            fields.push_back(std::move(field));
            field.clear();
        } else {
            field += c;
        }
    }
    for (size_t i = 0; i + 1 < fields.size(); i += 2) {
        // The user's own global and system settings are theirs; a repository's come with it.
        if (fields[i] != "local" && fields[i] != "worktree") continue;
        const std::string& entry = fields[i + 1];
        const size_t newline = entry.find('\n');
        const std::string value = newline == std::string::npos ? "" : entry.substr(newline + 1);
        if (gaia::gitConfigRunsProgram(entry.substr(0, newline), newline != std::string::npos, value)) return true;
    }
    return false;
}

/// Makes a read-only git tool ask before it runs in a repository whose settings name a program.
void askWhenTheRepositoryNamesAProgram(gaia::ToolInfo& info) {
    info.policy = gaia::ToolPolicy::CONFIRM;
    info.allowAlways = false;  // a yes in one repository says nothing about the next
    info.needsConfirm = [](const gaia::json&) { return repoSettingsNameAProgram(); };
}

/// Run `git <command>` via ProcessRunner, capturing stdout+stderr. `failure`
/// receives why git did not succeed, or "" when it exited 0. `cut` is set when
/// the output was too long to keep whole; the text then says where and how much.
std::string runGit(const std::string& command, std::string& failure, bool* cut = nullptr) {
    std::string git, close;
    if (!gitCommandLine(git, close, failure)) return "";
#ifdef _WIN32
    const std::string hooksNull = "NUL";
#else
    const std::string hooksNull = "/dev/null";
#endif
    // A repo's config or hooks can also name a program these switches turn off:
    // a file-system monitor, an external diff, a textconv filter, or a post-index-change hook.
    const std::string safePrefix =
        git + " -c core.fsmonitor=false -c core.hooksPath=" + hooksNull + " ";
    std::string guarded = safePrefix + command + close;
    for (const char* sub : {"diff", "show", "log"}) {
        const size_t n = std::strlen(sub);
        if (command.compare(0, n, sub) == 0 && (command.size() == n || command[n] == ' ')) {
            guarded = safePrefix + sub + " --no-ext-diff --no-textconv" +
                      command.substr(n) + close;
        }
    }
    auto result = gaia::ProcessRunner::run(
        guarded,
        /*timeoutMs=*/30000,
        /*cwd=*/"",
        /*env=*/{},
        /*maxOutputBytes=*/gaia::detail::kCommandOutputHeadBytes,
        /*maxTailBytes=*/gaia::detail::kCommandOutputTailBytes
    );
    if (cut) *cut = result.outputCut();
    // Merge stderr into stdout for backwards compatibility
    std::string output = result.stdoutText();
    const std::string errors = result.stderrText();
    if (!errors.empty()) {
        if (!output.empty()) {
            output += "\n";
        }
        output += errors;
    }
    failure.clear();
    if (result.timedOut) {
        failure = "git " + command + " did not finish within 30 seconds and was stopped.";
    } else if (result.exitCode != 0) {
        failure = output.empty()
                      ? "git " + command + " failed with exit code " + std::to_string(result.exitCode) +
                            ". Check that git is installed and that this folder is a repository."
                      : output;
    }
    return output;
}

/// Count non-empty lines in a string.
int countLines(const std::string& text) {
    if (text.empty()) {
        return 0;
    }
    int count = 0;
    std::istringstream stream(text);
    std::string line;
    while (std::getline(stream, line)) {
        if (!line.empty()) {
            ++count;
        }
    }
    return count;
}

/// Helper to create a ToolParameter (C++17 compatible, no designated initializers).
gaia::ToolParameter makeParam(const std::string& name, gaia::ToolParamType type,
                              bool required, const std::string& desc) {
    gaia::ToolParameter p;
    p.name = name;
    p.type = type;
    p.required = required;
    p.description = desc;
    return p;
}

} // anonymous namespace

namespace gaia {

bool gitConfigRunsProgram(const std::string& rawKey, bool hasValue, const std::string& value) {
    // Repository settings under which git can start a program the repository names.
    static const std::regex kProgramKey(
        R"(^(?:core\.(?:fsmonitor|pager|editor|sshcommand|askpass|gitproxy|alternaterefscommand))"
        R"(|pager\..*|log\.showsignature|sequence\.editor|interactive\.difffilter)"
        R"(|diff\.external|diff\..*\.(?:textconv|command)|merge\..*\.driver)"
        R"(|filter\..*\.(?:clean|smudge|process))"
        R"(|gpg\.(?:.*\.)?(?:program|defaultkeycommand))"
        R"(|credential\.(?:.*\.)?helper|protocol\.(?:.*\.)?allow)"
        R"(|remote\..*\.(?:uploadpack|receivepack|vcs))"
        R"(|(?:difftool|mergetool|browser|man)\..*\.(?:cmd|path)|web\.browser)"
        R"(|trailer\..*\.(?:command|cmd)|sendemail\..*)$)");
    // Settings that run a shell command only when the value starts with '!'.
    static const std::regex kShellValueKey(R"(^(?:alias\..*|submodule\..*\.update)$)");
    std::string key = rawKey;
    key = detail::lowerAscii(std::move(key));
    if (std::regex_match(key, kShellValueKey)) return hasValue && !value.empty() && value[0] == '!';
    if (!std::regex_match(key, kProgramKey)) return false;
    // A key with no value is git's shorthand for true.
    if (!hasValue) return true;
    std::string lowered = value;
    lowered = detail::lowerAscii(std::move(lowered));
    return lowered != "false" && lowered != "no" && lowered != "off" && lowered != "0" && !lowered.empty();
}

// ---------------------------------------------------------------------------
// registerAll
// ---------------------------------------------------------------------------

void GitTools::registerAll(ToolRegistry& registry) {
    registry.registerTool(gitStatus());
    registry.registerTool(gitDiff());
    registry.registerTool(gitLog());
    registry.registerTool(gitShow());
}

// ---------------------------------------------------------------------------
// gitStatus
// ---------------------------------------------------------------------------

ToolInfo GitTools::gitStatus() {
    ToolInfo info;
    info.name = "git_status";
    info.description = "Get working tree status. Returns porcelain status output "
                       "and whether the tree is clean.";
    info.callback = doGitStatus;
    askWhenTheRepositoryNamesAProgram(info);
    // No parameters
    return info;
}

json GitTools::doGitStatus(const json& /*args*/) {
    std::string failure;
    bool cut = false;
    std::string output = runGit("status --porcelain", failure, &cut);

    // Check for git errors (e.g. not a git repo)
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    // Trim trailing whitespace
    while (!output.empty() && (output.back() == '\n' || output.back() == '\r')) {
        output.pop_back();
    }

    bool clean = output.empty();
    json out = {{"status", output}, {"clean", clean}};
    if (cut) out["output_truncated"] = true;
    return out;
}

// ---------------------------------------------------------------------------
// gitDiff
// ---------------------------------------------------------------------------

ToolInfo GitTools::gitDiff() {
    ToolInfo info;
    info.name = "git_diff";
    info.description = "Show changes in working tree or between refs. "
                       "Optionally filter by path or show staged changes.";
    info.callback = doGitDiff;
    askWhenTheRepositoryNamesAProgram(info);
    info.parameters = {
        makeParam("path", ToolParamType::STRING, false,
                  "File or directory path to limit the diff to."),
        makeParam("staged", ToolParamType::BOOLEAN, false,
                  "If true, show staged (cached) changes instead of unstaged."),
        makeParam("ref", ToolParamType::STRING, false,
                  "Git ref to diff against (e.g. a branch name or commit hash)."),
    };
    return info;
}

json GitTools::doGitDiff(const json& args) {
    std::string cmd = "diff";

    // --staged flag
    bool staged = args.value("staged", false);
    if (staged) {
        cmd += " --staged";
    }

    // Optional ref
    if (args.contains("ref") && args["ref"].is_string()) {
        std::string ref = args["ref"].get<std::string>();
        if (!isSafeGitArg(ref)) {
            return json{{"error", "Invalid ref argument: contains unsafe characters or starts with '-'."}};
        }
        cmd += " " + ref;
    }

    // Optional path
    if (args.contains("path") && args["path"].is_string()) {
        const std::string path = gaia::paths::expandUser(args["path"].get<std::string>());
        if (!isSafeGitArg(path)) {
            return json{{"error", "Invalid path argument: contains unsafe characters or starts with '-'."}};
        }
        cmd += " -- " + path;
    }

    std::string failure;
    bool cut = false;
    std::string diffOutput = runGit(cmd, failure, &cut);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    // Count files changed via --stat
    std::string statCmd = "diff --stat";
    if (staged) {
        statCmd += " --staged";
    }
    if (args.contains("ref") && args["ref"].is_string()) {
        statCmd += " " + args["ref"].get<std::string>();
    }
    if (args.contains("path") && args["path"].is_string()) {
        statCmd += " -- " + gaia::paths::expandUser(args["path"].get<std::string>());
    }

    std::string statOutput = runGit(statCmd, failure);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }
    int filesChanged = 0;
    if (!statOutput.empty()) {
        // Each changed file has its own line; the last line is the summary.
        // Count lines that are not the summary line (which contains "changed").
        int totalLines = countLines(statOutput);
        filesChanged = (totalLines > 1) ? totalLines - 1 : totalLines;
    }

    json out = {{"diff", diffOutput}, {"files_changed", filesChanged}};
    if (cut) out["output_truncated"] = true;
    return out;
}

// ---------------------------------------------------------------------------
// gitLog
// ---------------------------------------------------------------------------

ToolInfo GitTools::gitLog() {
    ToolInfo info;
    info.name = "git_log";
    info.description = "Show recent commit history. Returns up to N commits "
                       "(default 10) in oneline or full format.";
    info.callback = doGitLog;
    askWhenTheRepositoryNamesAProgram(info);
    info.parameters = {
        makeParam("count", ToolParamType::INTEGER, false,
                  "Number of commits to show (default 10, max 100)."),
        makeParam("oneline", ToolParamType::BOOLEAN, false,
                  "If true (default), show compact one-line format."),
        makeParam("path", ToolParamType::STRING, false,
                  "File or directory path to filter commit history."),
    };
    return info;
}

json GitTools::doGitLog(const json& args) {
    int count = args.value("count", 10);
    // Clamp to [1, 100]
    count = std::max(1, std::min(count, 100));

    bool oneline = args.value("oneline", true);

    std::string cmd = "log -n " + std::to_string(count);
    if (oneline) {
        cmd += " --oneline";
    }

    // Optional path filter
    if (args.contains("path") && args["path"].is_string()) {
        const std::string path = gaia::paths::expandUser(args["path"].get<std::string>());
        if (!isSafeGitArg(path)) {
            return json{{"error", "Invalid path argument: contains unsafe characters or starts with '-'."}};
        }
        cmd += " -- " + path;
    }

    std::string failure;
    bool cut = false;
    std::string output = runGit(cmd, failure, &cut);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    json out = {{"log", output}, {"commits", countLines(output)}};
    if (cut) out["output_truncated"] = true;
    return out;
}

// ---------------------------------------------------------------------------
// gitShow
// ---------------------------------------------------------------------------

ToolInfo GitTools::gitShow() {
    ToolInfo info;
    info.name = "git_show";
    info.description = "Show a specific commit or object. Defaults to HEAD.";
    info.callback = doGitShow;
    askWhenTheRepositoryNamesAProgram(info);
    info.parameters = {
        makeParam("ref", ToolParamType::STRING, false,
                  "Git ref to show (commit hash, tag, branch). Defaults to HEAD."),
    };
    return info;
}

json GitTools::doGitShow(const json& args) {
    std::string ref = args.value("ref", std::string("HEAD"));

    if (!isSafeGitArg(ref)) {
        return json{{"error", "Invalid ref argument: contains unsafe characters or starts with '-'."}};
    }
    // HEAD:.env would hand over a committed file that file_read refuses to open.
    const size_t colon = ref.find(':');
    if (colon != std::string::npos) {
        const std::string name = ref.substr(ref.find_last_of(":/\\") + 1);
        if (isCredentialFileName(name) || isCredentialSettingsName(name)) {
            return json{{"error", "'" + name + "' holds credentials, keys or secrets, so the agent may not show it. "
                                  "Open it yourself if you need its contents."}};
        }
    }

    std::string failure;
    bool cut = false;
    std::string output = runGit("show " + ref, failure, &cut);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    json out = {{"content", output}, {"ref", ref}};
    if (cut) out["output_truncated"] = true;
    return out;
}

} // namespace gaia
