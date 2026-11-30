// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/git_tools.h"

#include "gaia/process.h"
#include "gaia/secrets.h"
#include "gaia/security.h"

#include <algorithm>
#include <cstring>
#include <sstream>
#include <string>

namespace {

/// Maximum output size returned to the LLM (32 KiB).
constexpr std::size_t kMaxOutputBytes = 32u * 1024u;

/// Run `git <command>` via ProcessRunner, capturing stdout+stderr. `failure`
/// receives why git did not succeed, or "" when it exited 0.
std::string runGit(const std::string& command, std::string& failure, std::size_t maxOutputBytes = kMaxOutputBytes) {
#ifdef _WIN32
    // By full path: cmd.exe would run a git.bat or git.exe in the repository before the real one.
    const std::string gitPath = gaia::findProgramOnPath("git");
    if (gitPath.empty()) {
        failure = "git isn't installed, or isn't on PATH. Install Git for Windows, then try again.";
        return "";
    }
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string git = "\"\"" + gitPath + "\"";
    const std::string close = "\"";
#else
    const std::string git = "git";
    const std::string close;
#endif
    // These tools run without asking, and a repo's own config can name a program for git to start:
    // a file-system monitor, an external diff, a textconv filter.
    // Nor may a folder that only looks like a git directory (HEAD, config, objects) supply that config.
    // A signature check starts the program the config names for it. A rename is looked for however
    // many files a commit touches: a renamed key file is known by its old name. A diff leaves the
    // index as it found it: writing it would run the index-change hook.
    static const std::string kGuards =
        " -c core.fsmonitor=false -c safe.bareRepository=explicit -c log.showSignature=false"
        " -c diff.renameLimit=0 -c diff.autoRefreshIndex=false ";
    std::string guarded = git + kGuards + command + close;
    for (const char* sub : {"diff", "show", "log"}) {
        const size_t n = std::strlen(sub);
        if (command.compare(0, n, sub) == 0 && (command.size() == n || command[n] == ' ')) {
            // One fixed layout whatever the config says: a key file's part of a patch is found by its
            // header, and no setting may start a program (a submodule's own diff, a signature check).
            static const std::string kLayout = " --no-ext-diff --no-textconv --no-color --no-relative"
                                               " --submodule=short --src-prefix=a/ --dst-prefix=b/ -M";
            guarded = git + kGuards + sub + kLayout + (std::strcmp(sub, "diff") == 0 ? "" : " --pretty=medium") +
                      command.substr(n) + close;
        }
    }
    auto result = gaia::ProcessRunner::run(
        guarded,
        /*timeoutMs=*/30000,
        /*cwd=*/"",
        // Reading never fetches (a clone made without its file contents would start the transport
        // its config names) and never rewrites the index, which would run the index-change hook.
        /*env=*/{{"GIT_NO_LAZY_FETCH", "1"}, {"GIT_OPTIONAL_LOCKS", "0"}},
        /*maxOutputBytes=*/maxOutputBytes
    );
    // Merge stderr into stdout for backwards compatibility
    if (!result.stderr_output.empty()) {
        if (!result.stdout_output.empty()) {
            result.stdout_output += "\n";
        }
        result.stdout_output += result.stderr_output;
    }
    failure.clear();
    if (result.timedOut) {
        failure = "git " + command + " did not finish within 30 seconds and was stopped.";
    } else if (result.exitCode != 0) {
        failure = result.stdout_output.empty()
                      ? "git " + command + " failed with exit code " + std::to_string(result.exitCode) +
                            ". Check that git is installed and that this folder is a repository."
                      : result.stdout_output;
    }
    return result.stdout_output;
}

/// Truncate output to kMaxOutputBytes, appending a notice if truncated.
std::string truncateOutput(const std::string& output) {
    if (output.size() <= kMaxOutputBytes) {
        return output;
    }
    return output.substr(0, kMaxOutputBytes) + "\n... [output truncated at 32KB]";
}

/// A patch with the part for each key or .env file replaced by one line: the change to such a
/// file is its contents, which file_read refuses to show.
std::string hideCredentialFileHunks(const std::string& patch) {
    std::string out;
    bool hidden = false;
    std::istringstream lines(patch);
    for (std::string line; std::getline(lines, line);) {
        if (line.rfind("diff --git ", 0) == 0 || line.rfind("diff --cc ", 0) == 0 ||
            line.rfind("diff --combined ", 0) == 0) {
            // "diff --git a/dir/old b/dir/new": either name may be the key file, when it was renamed.
            // A name may hold spaces, so every place the second name could start is tried; git puts
            // a name it has to escape in quotes, which are no part of it.
            std::string rest = line.substr(line.find(' ', 5) + 1);
            rest.erase(std::remove_if(rest.begin(), rest.end(), [](char c) { return c == '"' || c == '\r'; }),
                       rest.end());
            std::string name;
            const auto judge = [&name](const std::string& path) {
                const std::string last = path.substr(path.find_last_of('/') + 1);
                if (gaia::isCredentialFileName(last)) name = last;
            };
            judge(rest);  // "diff --cc name", and the second name of the pair when the first has no space
            for (size_t at = rest.find(" b/"); at != std::string::npos; at = rest.find(" b/", at + 1)) {
                judge(rest.substr(0, at));
                judge(rest.substr(at + 3));
            }
            hidden = !name.empty();
            out += line + "\n";
            if (hidden) out += "[not shown: '" + name + "' holds credentials, keys or secrets]\n";
            continue;
        }
        if (!hidden) out += line + "\n";
    }
    if (!patch.empty() && patch.back() != '\n' && !out.empty()) out.pop_back();
    return out;
}

/// A ref that is safe to hand to git as one word. No ref holds a backslash, and a shell would
/// take one out of the word, leaving git a different name from the one checked here.
bool isSafeRef(const std::string& ref) {
    return gaia::isSafeShellArg(ref) && ref[0] != '-' && ref.find('\\') == std::string::npos;
}

/// A path that is safe to hand to git as one word: as above, where a backslash is no separator.
bool isSafePath(const std::string& path) {
#ifdef _WIN32
    return gaia::isSafeShellArg(path);
#else
    return gaia::isSafeShellArg(path) && path.find('\\') == std::string::npos;
#endif
}

/// Whether `ref` leads to a commit: rev-list names that commit, and prints nothing for a file's
/// stored contents or a folder's listing.
bool namesCommit(const std::string& ref) {
    std::string failure;
    const std::string commit = runGit("rev-list -n 1 " + ref + " --", failure);
    return failure.empty() && commit.find_first_not_of(" \r\n") != std::string::npos;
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
    info.policy = ToolPolicy::ALLOW;
    // No parameters
    return info;
}

json GitTools::doGitStatus(const json& /*args*/) {
    std::string failure;
    std::string output = runGit("status --porcelain", failure);

    // Check for git errors (e.g. not a git repo)
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    // Trim trailing whitespace
    while (!output.empty() && (output.back() == '\n' || output.back() == '\r')) {
        output.pop_back();
    }

    bool clean = output.empty();
    return json{{"status", truncateOutput(output)}, {"clean", clean}};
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
    info.policy = ToolPolicy::ALLOW;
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
        // A leading dash would be read as an option, and one of them turns the external diff back on.
        if (!isSafeRef(ref)) {
            return json{{"error", "Invalid ref argument: contains unsafe characters."}};
        }
        // rev:path names one file's contents, which a diff of two such names prints whole.
        if (ref.find(':') != std::string::npos) {
            return json{{"error", "ref must be a commit, branch or tag (or a range of them), not rev:path. "
                                  "Pass the file as path instead."}};
        }
        // So does the id of a file's stored contents: each end of a range must lead to a commit.
        for (size_t from = 0; from <= ref.size();) {
            const size_t dots = ref.find("..", from);
            const std::string end = ref.substr(from, dots == std::string::npos ? dots : dots - from);
            if (!end.empty() && !namesCommit(end)) {
                return json{{"error", "'" + end + "' does not name a commit. ref must be a commit, branch or tag, "
                                      "or a range of them."}};
            }
            if (dots == std::string::npos) break;
            from = ref.find_first_not_of('.', dots);
            if (from == std::string::npos) break;
        }
        cmd += " " + ref;
    }

    // Optional path
    if (args.contains("path") && args["path"].is_string()) {
        std::string path = args["path"].get<std::string>();
        if (!isSafePath(path)) {
            return json{{"error", "Invalid path argument: contains unsafe characters."}};
        }
        // The diff of a key or .env file is its contents, which file_read refuses to show.
        const std::string name = path.substr(path.find_last_of("/\\") + 1);
        if (isCredentialFileName(name)) {
            return json{{"error", "'" + name + "' holds credentials, keys or secrets, so the agent may not show it. "
                                  "Open it yourself if you need its contents."}};
        }
        cmd += " -- " + path;
    }

    std::string failure;
    std::string diffOutput = runGit(cmd, failure);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }
    // Limited to a path, git no longer reports the old name of a file renamed into it, and the old
    // name is what tells a key file's part of the patch apart. So a diff limited to a path is not
    // given over changes that rename one: the whole diff still is, with that part left out.
    if (args.contains("path") && args["path"].is_string()) {
        constexpr std::size_t kNamesLimit = 8u * 1024u * 1024u;
        std::string names = "diff --name-status -z";
        if (staged) names += " --staged";
        if (args.contains("ref") && args["ref"].is_string()) names += " " + args["ref"].get<std::string>();
        const std::string listed = runGit(names, failure, kNamesLimit);
        if (!failure.empty()) {
            return json{{"error", failure}};
        }
        // "R100\0old\0new\0M\0name\0": a rename or copy carries two names, anything else one.
        bool renamesKeyFile = listed.size() >= kNamesLimit;  // too long to read whole: can't tell
        for (std::size_t at = 0; at < listed.size() && !renamesKeyFile;) {
            const std::size_t statusEnd = listed.find('\0', at);
            if (statusEnd == std::string::npos) break;
            const bool moved = listed[at] == 'R' || listed[at] == 'C';
            const std::size_t oldEnd = listed.find('\0', statusEnd + 1);
            if (oldEnd == std::string::npos) break;
            const std::string old = listed.substr(statusEnd + 1, oldEnd - statusEnd - 1);
            if (moved && isCredentialFileName(old.substr(old.find_last_of('/') + 1))) renamesKeyFile = true;
            at = oldEnd + 1;
            if (moved) {
                const std::size_t newEnd = listed.find('\0', at);
                if (newEnd == std::string::npos) break;
                at = newEnd + 1;
            }
        }
        if (renamesKeyFile) {
            return json{{"error", "These changes rename a file that holds credentials, keys or secrets, and a diff "
                                  "limited to a path can't tell its part apart. Call git_diff without path: that "
                                  "part is left out there."}};
        }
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
        statCmd += " -- " + args["path"].get<std::string>();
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

    return json{{"diff", truncateOutput(hideCredentialFileHunks(diffOutput))}, {"files_changed", filesChanged}};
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
    info.policy = ToolPolicy::ALLOW;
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
        std::string path = args["path"].get<std::string>();
        if (!isSafePath(path)) {
            return json{{"error", "Invalid path argument: contains unsafe characters."}};
        }
        cmd += " -- " + path;
    }

    std::string failure;
    std::string output = runGit(cmd, failure);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    int commits = countLines(output);
    return json{{"log", truncateOutput(output)}, {"commits", commits}};
}

// ---------------------------------------------------------------------------
// gitShow
// ---------------------------------------------------------------------------

ToolInfo GitTools::gitShow() {
    ToolInfo info;
    info.name = "git_show";
    info.description = "Show a specific commit or object. Defaults to HEAD.";
    info.callback = doGitShow;
    info.policy = ToolPolicy::ALLOW;
    info.parameters = {
        makeParam("ref", ToolParamType::STRING, false,
                  "Git ref to show (commit hash, tag, branch). Defaults to HEAD."),
    };
    return info;
}

json GitTools::doGitShow(const json& args) {
    std::string ref = args.value("ref", std::string("HEAD"));

    if (!isSafeRef(ref)) {
        return json{{"error", "Invalid ref argument: contains unsafe characters."}};
    }
    // A file's contents stored under a bare id or a tag have no name to judge them by.
    if (ref.find(':') == std::string::npos) {
        if (!namesCommit(ref)) {
            return json{{"error", "'" + ref + "' does not name a commit. Show a commit, branch or tag, or one "
                                  "file of a commit as <commit>:<path>."}};
        }
    }
    // HEAD:.env would hand over a committed file that file_read refuses to open.
    const size_t colon = ref.find(':');
    if (colon != std::string::npos) {
        const std::string name = ref.substr(ref.find_last_of(":/\\") + 1);
        if (isCredentialFileName(name)) {
            return json{{"error", "'" + name + "' holds credentials, keys or secrets, so the agent may not show it. "
                                  "Open it yourself if you need its contents."}};
        }
    }

    std::string failure;
    std::string output = runGit("show " + ref, failure);
    if (!failure.empty()) {
        return json{{"error", failure}};
    }

    return json{{"content", truncateOutput(hideCredentialFileHunks(output))}, {"ref", ref}};
}

} // namespace gaia
