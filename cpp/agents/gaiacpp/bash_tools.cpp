// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "bash_tools.h"
#include "dev_servers.h"
#include "task_checks.h"
#include "text_util.h"
#include "tool_limits.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <vector>

#include <gaia/file_changes.h>
#include <gaia/gh_policy.h>
#include <gaia/process.h>
#include <gaia/security.h>
#include <gaia/shell_guard.h>

#ifdef _WIN32
#include <windows.h>
#include <winreg.h>
#else
#include <sys/utsname.h>
#endif
#ifdef __APPLE__
#include <mach/mach.h>
#include <mach/vm_page_size.h>
#include <sys/sysctl.h>
#endif

namespace gaia {

// ---------------------------------------------------------------------------
// Registration
// ---------------------------------------------------------------------------

void BashTools::registerAll(ToolRegistry& registry) {
    registry.registerTool(bashExecute());
    registry.registerTool(envInspect());
    registry.registerTool(systemInfo());
    registry.registerTool(getShellState());
    registry.registerTool(resetShellSession());
}

// ---------------------------------------------------------------------------
// bash_execute
// ---------------------------------------------------------------------------

ShellSession& BashTools::defaultSession() {
    // One session per process, so cwd and exported variables survive between calls.
    static ShellSession session("", detectShell());
    return session;
}

ToolInfo BashTools::bashExecute() { return bashExecute(nullptr); }

std::shared_ptr<ShellSession> BashTools::newSession(const std::string& dir) {
    return std::make_shared<ShellSession>(dir, detectShell());
}

ToolInfo BashTools::bashExecute(std::shared_ptr<ShellSession> session) {
    ToolInfo info;
    info.name = "bash_execute";
    info.shortDescription =
        "Run a shell command in the task folder. cd and exports persist. Check cwd. With cmd.exe "
        "write %%i in loops. Long output is clipped. Raise timeout_ms for slow commands. "
        "Describe the purpose in plain words.";
    info.description =
        "Execute a shell command and return its output. "
        "The command runs in the detected shell (bash preferred, sh fallback). "
        "Commands start in the task folder, so relative paths need no 'cd' to it "
        "first. A 'cd' or an exported variable stays in effect for later "
        "commands; the current directory is returned as cwd, and a note says "
        "when it is not the task folder. On Windows without a POSIX shell, "
        "commands run as a cmd.exe script, so write a for-loop variable as %%i "
        "rather than %i. A command gets " +
        std::to_string(detail::kShellTimeoutMs / 1000) +
        " seconds unless timeout_ms asks for more, for example for a long build. "
        "If file_search is available, use it with largest: true for folder sizes or file counts. "
        "Set description: what it's for, in plain words.";
    info.parameters = {
        {"command", ToolParamType::STRING, /*required=*/true,
         "The shell command to execute"},
        {"timeout_ms", ToolParamType::INTEGER, /*required=*/false,
         "Timeout in milliseconds (default: " + std::to_string(detail::kShellTimeoutMs) + ")"},
        {"description", ToolParamType::STRING, /*required=*/false,
         "What this is for, in 3-8 plain words in the user's language "
         "(\"Listing files in src\"). Shown as the step's title; never changes what runs."},
    };
    info.displayOnlyArgs = {"description"};
    info.callback = [session](const json& args) {
        return doBashExecute(session ? *session : defaultSession(), args);
    };
    info.policy = ToolPolicy::CONFIRM;
    info.grantScope = [](const json& args) {
        // No scope means no "always": none is offered, stored, or matched to an earlier one.
        return shellGrantScope(args.value("command", ""), !detectShell().empty());
    };
    info.needsConfirm = [session](const json& args) {
        const ShellSession& shell = session ? *session : defaultSession();
        return !isReadOnlyShellCommand(args.value("command", ""), !detectShell().empty(), shell.cwd());
    };
    return info;
}

namespace {
// The advice at a time limit: a longer wait only for output that counts up towards an end.
constexpr char kRetryLonger[] = " Its output showed progress towards an end. If it needs longer, run it again with a larger timeout_ms.";
constexpr char kNoProgress[] =
    " Its output doesn't show it getting nearer to an end, so don't just repeat it with a longer wait. If it follows, "
    "watches, repeats or waits for input, use a form that ends by itself. If it is a build, install or other work you "
    "know will finish, do less at once or allow more time with timeout_ms.";
constexpr char kFolderSizes[] = " For folder sizes, if file_search is available, use it with largest: true. "
                                "It reports what it counted in about 20 seconds.";

std::string durationText(int ms) {
    if (ms % 60000 == 0) return std::to_string(ms / 60000) + (ms == 60000 ? " minute" : " minutes");
    if (ms % 1000 == 0) return std::to_string(ms / 1000) + " s";
    return std::to_string(ms) + " ms";
}

// One folder however the shell spells it: on Windows Git Bash reports C:\x as /c/x, and case doesn't count.
std::string comparableFolder(std::string p) {
#ifdef _WIN32
    if (p.size() >= 2 && p[0] == '/' && std::isalpha(static_cast<unsigned char>(p[1])) && (p.size() == 2 || p[2] == '/')) {
        p = std::string(1, p[1]) + ":" + (p.size() == 2 ? "/" : p.substr(2));
    }
    std::replace(p.begin(), p.end(), '\\', '/');
    for (char& c : p) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
#endif
    while (p.size() > 1 && p.back() == '/' && !(p.size() == 3 && p[1] == ':')) p.pop_back();
    return p;
}

bool sameFolder(const std::string& a, const std::string& b) { return comparableFolder(a) == comparableFolder(b); }
}  // namespace

std::string BashTools::comparableFolder(std::string folder) { return gaia::comparableFolder(std::move(folder)); }

namespace {

namespace fs = std::filesystem;

// A larger file a command replaces or deletes is not copied, as on the Python agent.
constexpr std::uintmax_t kMaxShellCopyBytes = 64 * 1024 * 1024;
constexpr std::uintmax_t kMaxScriptBytes = 1024 * 1024;

// Saves what a command is about to change, for the turn's undo. What it can't account for is
// noted, so the host says undo may be incomplete.
class ShellChanges {
public:
    // Throws FileChangeError when a copy can't be saved: the command must not run.
    ShellChanges(ShellSession& session, const std::string& command) : session_(session), command_(command) {
        const bool posix = !BashTools::detectShell().empty();
        if (!FileChangeScope::current() || isReadOnlyShellCommand(command, posix, session.cwd()) ||
            classifyGhCommand(command, posix).access == GhAccess::Read) {
            return;
        }
        recording_ = true;
        ranIn_.insert(session.cwd());
        if (!posix) {
            complete_ = false;
            watchOutputs();
            return;
        }
        std::vector<ShellScriptInvocation> scripts;
        // Already approved, so what it changes on a share is looked up too.
        const auto noneOff = [](const std::string&) { return false; };
        const auto judged = judgeShellCommandWithScripts(command, session.cwd(), session.environment(), nullptr, &scripts, noneOff);
        complete_ = judged.writes.complete;
        plan(judged.writes, false);
        // Inline code (python -c, a heredoc) counts; a plain `cd "C:/project"` must not copy the project.
        const bool inlineCode = command.find(" -c") != std::string::npos || command.find("<<") != std::string::npos;
        std::string source = inlineCode ? command : "";
        for (const auto& [language, script, cwd] : scripts) {
            ranIn_.insert(cwd);
            if (language == "black") {
                const auto path = hostPath(script);
                if (!path.empty()) {
                    std::error_code ec;
                    const bool directory = fs::is_directory(fs::u8path(path), ec);
                    FileChangeScope::current()->checkShellTarget(path, directory, candidates_, true);
                    formatters_.insert(hostPath(cwd));
                }
                continue;
            }
            const fs::path file = fs::u8path(hostPath(script));
            std::error_code ec;
            if (!fs::is_regular_file(file, ec) || fs::file_size(file, ec) > kMaxScriptBytes || ec) continue;
            std::ifstream in(file, std::ios::binary);
            const std::string body(std::istreambuf_iterator<char>(in), {});
            source += "\n" + body;
            // Keep the command marked incomplete. Refresh only writes
            // attributable to this script, never all files open in the turn.
            if (language == "python" || (language == "file" && file.extension() == ".py"))
                pythonWrites(body, cwd);
            if (language == "sh" || (language == "file" && file.extension() == ".sh")) {
                const auto inner = judgeShellCommand(body, cwd, session.environment(), nullptr, noneOff);
                plan(inner.writes, true);
            }
        }
        // No snapshots until every explicit target has passed its conflict
        // check. An aborted compound command must not claim later user edits.
        auto targets = priorWrites_;
        targets.insert(candidates_.begin(), candidates_.end());
        reviews_ = FileChangeScope::current()->prepareShell(targets);
        FileChangeScope::current()->captureShellFiles(files_, "bash_execute", priorWrites_, true);
        for (const auto& folder : folders_) watch(folder);
        if (complete_) return;
        for (const auto& folder : foldersNamedIn(source)) watch(folder);
        watchOutputs();
    }

    // Records what the command made. Returns what to tell the model when that failed.
    std::string after(const ProcessResult& result) {
        if (!recording_) return "";
        try {
            // Black can skip files in a directory (exclusions, ignored
            // files, unchanged files). Only adopt results that it reported.
            if (!formatters_.empty()) {
                std::istringstream lines(result.stderrText());
                for (std::string line; std::getline(lines, line);) {
                    if (line.rfind("reformatted ", 0) != 0) continue;
                    if (line.back() == '\r') line.pop_back();
                    auto path = fs::u8path(line.substr(12));
                    if (path.is_relative()) {
                        // A compound command can run Black in two folders
                        // containing the same name. Do not guess which one.
                        if (formatters_.size() != 1 || formatters_.begin()->empty()) continue;
                        path = fs::u8path(*formatters_.begin()) / path;
                    }
                    const auto key = TurnRecorder::fileKey(path.u8string());
                    if (candidates_.count(key)) priorWrites_.insert(key);
                }
            }
            FileChangeScope::current()->reconcileShellChanges(priorWrites_, reviews_);
            for (const auto& watched : watches_) noteFolderChanges(watched);
            for (const auto& [path, missing] : absent_) {
                std::error_code ec;
                if (isFileLink(path)) {
                    complete_ = false;
                } else if (fs::is_regular_file(fs::u8path(path), ec)) {
                    FileChangeScope::current()->noteCreated({{path, missing}}, "bash_execute");
                } else if (fs::is_directory(fs::u8path(path), ec) && !noteNewFolder(path, missing, "bash_execute")) {
                    complete_ = false;
                }
            }
            if (!complete_) {
                noteUntrackedWork("shell", command_);
                ranIn_.insert(session_.cwd());
                FileChangeScope::current()->noteUntrackedOutputs("shell", command_, before_, outputs());
            }
            return "";
        } catch (const std::exception& e) {
            return std::string("Undo may not cover what this command changed: ") + e.what();
        }
    }

private:
    // As this process opens it, or "" for a device or a place only the shell can find.
    std::string hostPath(const std::string& written) {
        if (written.rfind("/dev/", 0) == 0) return "";
#ifdef _WIN32
        std::string path = written;
        if (path.rfind("/cygdrive/", 0) == 0) path.erase(0, 9);
        if (path.size() >= 2 && path[0] == '/' && std::isalpha(static_cast<unsigned char>(path[1])) &&
            (path.size() == 2 || path[2] == '/')) {
            return std::string(1, path[1]) + ":" + (path.size() == 2 ? "/" : path.substr(2));
        }
        // /tmp and /usr are folders of Git Bash's own.
        if (path[0] == '/' && path.rfind("//", 0) != 0) {
            complete_ = false;
            return "";
        }
        return path;
#else
        return written;
#endif
    }

    // Inspect only top-level literal write statements. Unknown Python stays
    // untracked. A write example in a comment or string is not a destination.
    void pythonWrites(const std::string& source, const std::string& cwd) {
        if (source.find("\"\"\"") != std::string::npos || source.find("'''") != std::string::npos) return;
        static const std::regex write(
            R"py(^(?:(?:from pathlib import Path|import pathlib);[ \t]*)?)py"
            R"py((?:(?:pathlib\.)?Path\((['"])([^'"\\]+)\1\)\.write_(?:text|bytes)\()py"
            R"py(|(?:with[ \t]+)?open\((['"])([^'"\\]+)\3,[ \t]*['"][aw]))py");
        std::istringstream lines(source);
        for (std::string line; std::getline(lines, line);) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.empty() || line.front() == '#') continue;
            if (line.size() > 2048) return;
            std::smatch match;
            if (!std::regex_search(line, match, write)) {
                // Do not interpret nested, conditional or unreachable code.
                if (line == "from pathlib import Path" || line == "import pathlib") continue;
                return;
            }
            const auto literal = match[2].matched ? match[2].str() : match[4].str();
            const auto file = fs::u8path(hostPath(cwd)) / fs::u8path(literal);
            if (file.is_absolute()) before(file.u8string(), true);
            return;
        }
    }

    // A script is opaque, but its named destinations need the same conflict
    // checks as the command line. Do not snapshot unrelated script inputs.
    void plan(const ShellWrites& writes, bool priorOnly) {
        std::map<std::string, int> landings;
        for (const auto& [dest, names] : writes.into) {
            std::error_code ec;
            const std::string folder = hostPath(dest);
            if (folder.empty() || !fs::is_directory(fs::u8path(folder), ec)) continue;
            // An empty name puts a folder's contents straight in: then all of `dest` counts.
            if (std::find(names.begin(), names.end(), "") != names.end()) continue;
            ++landings[dest];
            for (const auto& name : names) before(folder + "/" + name, priorOnly);
        }
        for (const auto& path : writes.paths) {
            const auto landing = landings.find(path);
            if (landing != landings.end() && landing->second-- > 0) continue;
            before(hostPath(path), priorOnly);
        }
        for (const auto& path : writes.made) {
            const std::string host = hostPath(path);
            std::error_code ec;
            if (!host.empty() && !fs::is_directory(fs::u8path(host), ec)) before(host, priorOnly);
        }
    }

    void before(const std::string& path, bool priorOnly) {
        if (path.empty()) return;
        std::error_code ec;
        const fs::path target = fs::u8path(path);
        if (isFileLink(path)) complete_ = false;  // the link itself isn't brought back
        const bool directory = fs::is_directory(target, ec);
        // Keep earlier writes intact until the command actually runs. A
        // second target can still block the whole command during preflight.
        const bool saved = FileChangeScope::current()->checkShellTarget(path, directory, priorWrites_);
        if (priorOnly) return;
        if (directory) {
            folders_.push_back(path);
        } else if (saved) {
            return;
        } else if (fs::is_regular_file(target, ec)) {
            if (fs::file_size(target, ec) > kMaxShellCopyBytes || ec) complete_ = false;
            else files_.push_back(path);
        } else if (!fs::exists(target, ec)) {
            absent_.emplace_back(path, missingParents(path));
        }
    }

    // With a leading literal cd, cmd.exe only reports the destination when the
    // command has finished. Take its baseline now, but only list where it ran.
    std::string firstDestination() {
        const auto first = detail::trim(command_);
        if (first.size() < 4 || detail::lowerAscii(first.substr(0, 2)) != "cd" ||
            (first[2] != ' ' && first[2] != '\t')) return "";
        auto path = detail::trim(first.substr(3));
        if (path.rfind("-- ", 0) == 0 || detail::lowerAscii(path.substr(0, 3)) == "/d ")
            path = detail::trim(path.substr(3));
        if (!path.empty() && (path.front() == '"' || path.front() == '\'')) {
            const auto end = path.find(path.front(), 1);
            if (end == std::string::npos) return "";
            path = path.substr(1, end - 1);
        } else {
            path = detail::trim(path.substr(0, path.find_first_of(";&|\r\n")));
        }
        if (path.empty()) return "";
        const auto dest = fs::u8path(hostPath(path));
        if (dest.empty() || dest.is_absolute()) return dest.u8string();
        const auto base = hostPath(session_.cwd());
        return base.empty() ? "" : (fs::u8path(base) / dest).u8string();
    }

    TurnRecorder::OutputStamps outputs(const std::string& extra = "") {
        std::vector<std::string> folders;
        for (const auto& cwd : ranIn_) {
            if (auto folder = hostPath(cwd); !folder.empty()) folders.push_back(std::move(folder));
        }
        if (!extra.empty() && std::find(folders.begin(), folders.end(), extra) == folders.end())
            folders.push_back(extra);
        return TurnRecorder::recentOutputs(folders, start_);
    }

    void watchOutputs() {
        noteUntrackedWork("shell", command_);
        // Both cmd.exe and Bash can leave the only chart here. Only GAIA's private
        // folder gets a snapshot. Other working folders contribute metadata alone.
        const std::string own = FileChangeScope::current()->ownFolder();
        std::error_code ec;
        if (!own.empty() && fs::is_directory(fs::u8path(own), ec)) watch(own);
        before_ = outputs(firstDestination());
    }

    void watch(const std::string& folder) {
        bool partial = false;
        auto watched = isFileLink(folder) ? std::nullopt : watchFolder(folder, "bash_execute", left_, &partial);
        if (!watched || partial) complete_ = false;
        if (watched) watches_.push_back(std::move(*watched));
    }

    ShellSession& session_;
    const std::string command_;
    // File systems stamp a write from a clock that can lag this one by a few milliseconds.
    const fs::file_time_type start_ = fs::file_time_type::clock::now() - std::chrono::milliseconds(20);
    std::set<std::string> ranIn_;  // folders a file saved by its bare name lands in
    bool recording_ = false;
    bool complete_ = true;
    FolderWatchLimits left_;
    std::vector<std::string> files_, folders_;
    std::set<std::string> priorWrites_, candidates_, formatters_;
    TurnRecorder::ShellReviews reviews_;
    TurnRecorder::OutputStamps before_;
    std::vector<FolderWatch> watches_;
    std::vector<std::pair<std::string, std::vector<std::string>>> absent_;
};

}  // namespace

void BashTools::noteUnfinishedSuite(json& result) {
    std::string note = result.value("note", "");
    for (const std::string advice : {kFolderSizes, kRetryLonger, kNoProgress}) {
        if (const auto at = note.find(advice); at != std::string::npos) note.erase(at, advice.size());
    }
    if (!note.empty()) note += " ";
    if (result.value("pytest_failures_observed", false)) note += "Check the failures shown before the timeout. ";
    result["note"] = note + "Do not retry the broad test run. Use the focused tests that already passed, "
                            "run any missing tests for the change, and say the full suite did not finish "
                            "if the requested answer format permits.";
}

json BashTools::doBashExecute(ShellSession& session, const json& args) {
    std::string command = args.value("command", "");
    if (command.empty()) {
        return {{"error", "command parameter is required"}};
    }

    int timeoutMs = args.value("timeout_ms", detail::kShellTimeoutMs);
    if (timeoutMs <= 0) {
        timeoutMs = detail::kShellTimeoutMs;
    }

    const std::string startedIn = session.cwd();
    std::optional<ShellChanges> changes;
    try {
        changes.emplace(session, command);
    } catch (const FileChangeError& e) {
        return {{"error", std::string("The command was not run. ") + e.what()}, {"not_executed", true}};
    }
    const ProcessResult result =
        session.run(command, timeoutMs, detail::kCommandOutputHeadBytes, detail::kCommandOutputTailBytes);
    const std::string notRecorded = changes->after(result);

    json out = {
        {"stdout", result.stdoutText()},
        {"stderr", result.stderrText()},
        {"exit_code", result.exitCode},
        {"timed_out", result.timedOut},
        {"cwd", session.cwd()},
    };
    if (result.outputCut()) out["output_truncated"] = true;
    if (result.cancelled) out["cancelled"] = true;
    if (!result.timedOut && !result.cancelled) {
        const std::string answer = answerExit(command, result.exitCode);
        if (!answer.empty()) out["expected_exit"] = answer;
    }
    std::string note;
    if (result.timedOut) {
        note = "The command was stopped at its time limit of " + durationText(timeoutMs) + ".";
        const bool posix = !detectShell().empty();
        if (!result.cancelled) {
            // A command may time out before reaching its server step. A test may have already stopped its server.
            auto server = serverInCommand(command, startedIn, posix, /*orMayEnd=*/true);
            if (server.background) server = {};  // the line did not wait for it
            ServerMatch follow;
            if (!server.ends.empty()) std::swap(follow, server);
            const auto item = result.outputCut() ? std::nullopt : task_checks::pendingPytestItem(command, result.stdoutText());
            if (item) {
                note += " The last test shown by pytest without a result was `" + *item +
                        "`. This alone does not prove the cause.";
            } else if (server || ((!follow || follow.mayEnd) && !result.outputCut() &&
                                  (announcesServer(result.stdoutText()) || announcesServer(result.stderrText())))) {
                out["possible_server"] = true;
                note += server ? " The command includes " + server.what + "." : " Its output mentions a local server.";
                note += " If it was waiting for a server to exit, a longer timeout_ms won't help. " +
                        backgroundServerHint(server, posix) +
                        " For work that should finish, check which step was running and its progress before allowing more time.";
            } else if (follow) {
                note += " The command includes " + follow.what + ", which " + (follow.mayEnd ? "usually keeps" : "keeps") +
                        " following or repeating until it is stopped. If it was waiting there, a longer timeout_ms "
                        "won't help. " + follow.ends;
            } else {
                note += showsProgress(result.stdoutText()) || showsProgress(result.stderrText()) ? kRetryLonger : kNoProgress;
                if (result.stdoutText().empty()) note += kFolderSizes;
            }
        }
    }
    if (result.exitCode == 0 && !result.cancelled && !result.timedOut &&
        command.find("unittest") != std::string::npos &&
        (result.stderrText().find("Ran 0 tests in ") != std::string::npos ||
         result.stdoutText().find("Ran 0 tests in ") != std::string::npos)) {
        note = "No tests ran. Check the documented runner. unittest discovery skips standalone test functions. "
               "For those, run python -m pytest -q from the project root before changing the tests.";
    }
    // Test discovery may fail before any assertion runs. Preserve the failure and suggest
    // checking how the tests were launched before the model rewrites working imports.
    if (result.exitCode != 0 && !result.cancelled && !result.timedOut && !out.contains("expected_exit")) {
        const auto testImportError = [](const std::string& text) {
            return text.find("ModuleNotFoundError: No module named") != std::string::npos &&
                   (text.find("ERROR collecting ") != std::string::npos ||
                    text.find("Failed to import test module") != std::string::npos ||
                    (text.find("File \"") != std::string::npos && text.find("test_") != std::string::npos));
        };
        if (testImportError(out["stdout"].get_ref<const std::string&>()) ||
            testImportError(out["stderr"].get_ref<const std::string&>())) {
            note = "Test imports failed. Check the project's documented runner, working folder and environment "
                   "before editing imports. For pytest projects, python -m pytest from the project root puts the "
                   "current directory on the import path. Check missing dependencies if that still fails.";
        }
    }
    if (!sameFolder(session.cwd(), session.startCwd())) {
        note += std::string(note.empty() ? "" : " ") + "The shell is now in " + session.cwd() +
                ", not the task folder " + session.startCwd() +
                ", so later commands and relative paths start there. 'cd' back or call "
                "reset_shell_session to return.";
    }
    if (!notRecorded.empty()) note += (note.empty() ? "" : " ") + notRecorded;
    if (!note.empty()) out["note"] = note;
    return out;
}

namespace {
// The words of the last pipeline stage, or {} when the line holds a list, a subshell or a substitution.
std::vector<std::string> lastStageWords(const std::string& command) {
    std::vector<std::string> words;
    std::string word;
    bool inWord = false;
    char quote = 0;
    for (size_t i = 0; i < command.size(); ++i) {
        const char c = command[i];
        if (quote) {
            if (c == quote) {
                quote = 0;
            } else if (c == '\\' && quote == '"' && i + 1 < command.size()) {
                word += command[++i];
            } else {
                word += c;
            }
            continue;
        }
        if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (c == '\\' && i + 1 < command.size()) {
            word += command[++i];
            inWord = true;
        } else if (c == '&' && i > 0 && (command[i - 1] == '>' || command[i - 1] == '<')) {
            word += c;  // 2>&1 duplicates a stream; it does not end the command
        } else if (std::strchr(";&\n\r`(){}", c) || (c == '$' && i + 1 < command.size() && command[i + 1] == '(')) {
            return {};
        } else if (c == '|') {
            if (i + 1 < command.size() && command[i + 1] == '|') return {};
            words.clear();
            word.clear();
            inWord = false;
        } else if (c == ' ' || c == '\t') {
            if (inWord) words.push_back(word);
            word.clear();
            inWord = false;
        } else {
            word += c;
            inWord = true;
        }
    }
    if (quote) return {};
    if (inWord) words.push_back(word);
    return words;
}
}  // namespace

std::string BashTools::answerExit(const std::string& command, int exitCode) {
    if (exitCode != 1) return "";
    const std::vector<std::string> words = lastStageWords(command);
    if (words.empty()) return "";
    const std::string name = detail::programName(words[0]);
    // Each program's own documented exit 1 (grep(1), diff(1), findstr /?, fc /?); 2 and up still fail.
    for (const char* searcher : {"grep", "egrep", "fgrep", "rg", "findstr"}) {
        if (name == searcher) return name + " exits 1 when nothing matches";
    }
    for (const char* comparer : {"diff", "cmp", "fc"}) {
        if (name == comparer) return name + " exits 1 when the inputs differ";
    }
    std::vector<std::string> operands;
    for (size_t i = 1; i < words.size(); ++i) {
        if (!words[i].empty() && words[i][0] != '-' && words[i][0] != '/') operands.push_back(words[i]);
    }
    const auto joined = [&operands] {
        std::string out;
        for (const auto& o : operands) out += (out.empty() ? "" : ", ") + o;
        return out;
    };
    if ((name == "which" || name == "where") && !operands.empty()) {
        return "not found: " + joined() + " (" + name + " exits 1 for that)";
    }
    if (name == "command" && words.size() >= 3 && (words[1] == "-v" || words[1] == "-V")) {
        return "not found: " + words[2] + " (command -v exits 1 for that)";
    }
    static const std::vector<std::string> fileTests = {"-e", "-f", "-d", "-s", "-r", "-w", "-x", "-L", "-h"};
    const bool unary = (name == "test" && words.size() == 3) || (name == "[" && words.size() == 4 && words[3] == "]");
    if (unary && std::find(fileTests.begin(), fileTests.end(), words[1]) != fileTests.end()) {
        return "test " + words[1] + " " + words[2] + " is false (exit 1 is its answer)";
    }
    if (name == "git" && words.size() >= 2) {
        if (words[1] == "grep") return "git grep exits 1 when nothing matches";
        if (words[1] == "diff") {
            for (size_t i = 2; i < words.size(); ++i) {
                if (words[i] == "--exit-code" || words[i] == "--quiet" || words[i] == "--no-index") {
                    return "git diff --exit-code exits 1 when there are differences";
                }
            }
        }
    }
    return "";
}

// ---------------------------------------------------------------------------
// env_inspect
// ---------------------------------------------------------------------------

ToolInfo BashTools::envInspect() {
    ToolInfo info;
    info.name = "env_inspect";
    info.description =
        "Inspect the shell environment: detect shell version, OS info, "
        "PATH entries, common developer tools (shellcheck, bats, jq, yq, curl, git, docker), "
        "and which Python libraries for documents and data are installed (pandas, openpyxl, "
        "python-docx as docx, python-pptx as pptx, pypdf, pdfplumber, numpy, matplotlib).";
    info.parameters = {};  // no args
    info.callback = doEnvInspect;
    info.policy = ToolPolicy::ALLOW;
    return info;
}

ToolInfo BashTools::getShellState(std::shared_ptr<ShellSession> session) {
    ToolInfo info;
    info.name = "get_shell_state";
    info.description =
        "Read the shell session's state: its current working folder and the folder it started in. "
        "Runs no command and reports no environment variables. Shell commands share one session, "
        "so a 'cd' from an earlier command stays in effect.";
    info.parameters = {};
    info.callback = [session](const json& /*args*/) -> json {
        ShellSession& s = session ? *session : defaultSession();
        return {
            {"status", "success"},
            {"cwd", s.cwd()},
            {"start_cwd", s.startCwd()},
            {"has_errors", false},
        };
    };
    info.policy = ToolPolicy::ALLOW;
    return info;
}

ToolInfo BashTools::resetShellSession(std::shared_ptr<ShellSession> session) {
    ToolInfo info;
    info.name = "reset_shell_session";
    info.description =
        "Return the shell session to the directory it started in and clear exported session variables. "
        "Use it only when the session is in the wrong directory or the user asks to reset the shell. "
        "It cleans up no files or folders; when a request like \"clean it up\" doesn't say what, "
        "ask the user first.";
    info.parameters = {};
    info.callback = [session](const json& /*args*/) -> json {
        ShellSession& s = session ? *session : defaultSession();
        s.reset();
        return {
            {"status", "success"},
            {"message", "Shell session reset."},
            {"cwd", s.cwd()},
            {"has_errors", false},
        };
    };
    info.policy = ToolPolicy::ALLOW;
    return info;
}

namespace {

#ifndef _WIN32
// Whether a folder on PATH holds `program`, without starting anything.
bool onPath(const std::string& program) {
    std::istringstream path(getEnvVar("PATH"));
    for (std::string dir; std::getline(path, dir, ':');) {
        if (dir.empty()) continue;
        std::error_code ec;
        const std::filesystem::path candidate = std::filesystem::u8path(dir) / program;
        // Apple's placeholder would open its installer, so it doesn't count as having the program.
        if (std::filesystem::is_regular_file(candidate, ec) && !ec && !appleToolStub(candidate.u8string())) {
            return true;
        }
    }
    return false;
}
#endif

// Whether `program` starts and says it is Python 3.
bool isPython3(const std::string& program) {
#ifdef _WIN32
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string probe = "\"" + program + " --version\"";
#else
    const std::string probe = program + " --version";
#endif
    try {
        const ProcessResult r = ProcessRunner::run(probe, 5000);
        return r.exitCode == 0 && (r.stdout_output + r.stderr_output).find("Python 3") != std::string::npos;
    } catch (const std::exception&) {
        return false;  // not startable counts as not there
    }
}

}  // namespace

BashTools::Python BashTools::findPython() {
    // Found on PATH without running it where the name says enough: starting a program is
    // the slow part of an agent's own start, and many agents starting together queue on it.
#ifdef _WIN32
    // By full path: cmd.exe would run a python.bat in the working folder first.
    for (const auto& program : findProgramsOnPath("python")) {
        if (program.find("WindowsApps") == std::string::npos) return {"python", "\"" + program + "\""};
    }
    const std::string launcher = findProgramOnPath("py");
    if (!launcher.empty()) return {"py -3", "\"" + launcher + "\" -3"};
    // `python3` is usually a Store stub that runs nothing, so it counts only once it answers.
    const std::string python3 = findProgramOnPath("python3");
    if (!python3.empty() && isPython3("\"" + python3 + "\"")) return {"python3", "\"" + python3 + "\""};
#else
    if (onPath("python3")) return {"python3", "python3"};
    if (isPython3("python")) return {"python", "python"};
#endif
    return {};
}

namespace {

// Python and which of the libraries for documents and data it has, found by
// find_spec, which imports nothing.
// Asked each call: the model may have just installed one.
json pythonLibraries() {
    const std::vector<std::string> libraries = {"pandas", "openpyxl", "docx", "pptx",
                                                "pypdf", "pdfplumber", "numpy", "matplotlib"};
    std::string list;
    for (const auto& name : libraries) list += (list.empty() ? "'" : ",'") + name + "'";
    // Drops the working folder from the module path, keeping user site-packages that -I would hide.
    const std::string code = "import sys;sys.path[:1]==['']and sys.path.pop(0);import importlib.util as u;"
                             "print(' '.join(n for n in [" + list + "] if u.find_spec(n)))";
    const BashTools::Python python = BashTools::findPython();
    if (python.command.empty()) return json{{"found", false}};
    const std::string& shown = python.command;
#ifdef _WIN32
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string probe = "\"" + python.program + " -c \"" + code + "\"\"";
#else
    const std::string probe = python.program + " -c \"" + code + "\"";
#endif
    try {
        const ProcessResult r = ProcessRunner::run(probe, 15000);
        if (r.exitCode != 0) {
            return json{{"found", true}, {"command", shown}, {"error", r.stderr_output.substr(0, 300)}};
        }
        std::istringstream words(r.stdout_output);
        std::vector<std::string> have;
        for (std::string w; words >> w;) have.push_back(w);
        json installed = json::array();
        json missing = json::array();
        for (const auto& name : libraries) {
            (std::find(have.begin(), have.end(), name) != have.end() ? installed : missing).push_back(name);
        }
        return json{{"found", true}, {"command", shown}, {"installed", installed}, {"missing", missing}};
    } catch (const std::exception& e) {
        return json{{"found", true}, {"command", shown}, {"error", e.what()}};
    }
}

}  // namespace

json BashTools::doEnvInspect(const json& /*args*/) {
    json result;

    // --- Shell version ---
    std::string shellVersion;
#ifdef _WIN32
    // The shell bash_execute uses, by full path: cmd.exe would run a bash.bat in the working folder first.
    const std::string shell = detectShell();
    // cmd /c drops the first and last quote of a line that starts with one, so the line gets an extra pair.
    const std::string versionCommand = shell.empty() ? std::string() : "\"" + shell + " --version\"";
#else
    const std::string versionCommand = "bash --version";
#endif
    if (versionCommand.empty()) {
        shellVersion = "bash not found on PATH: bash_execute runs commands in cmd.exe. Install Git for Windows "
                       "(or put its bin folder on PATH) to use bash.";
    } else {
        try {
            shellVersion = ProcessRunner::runOrThrow(versionCommand, 5000);
            // Take only the first line
            auto nl = shellVersion.find('\n');
            if (nl != std::string::npos) {
                shellVersion = shellVersion.substr(0, nl);
            }
        } catch (const std::exception& e) {
            shellVersion = std::string("bash not available: ") + e.what();
        }
    }
    result["shell"] = shellVersion;

    // --- OS info ---
    std::string osInfo;
    try {
#ifdef _WIN32
        // Windows' own systeminfo by full path, filtered here rather than by a findstr cmd.exe would look up.
        const std::string systeminfo =
            ProcessRunner::runOrThrow("\"\"" + systemProgramPath("systeminfo.exe") + "\"\"", 10000);
        std::istringstream lines(systeminfo);
        for (std::string line; std::getline(lines, line);) {
            if (line.rfind("OS Name", 0) == 0 || line.rfind("OS Version", 0) == 0) {
                if (!line.empty() && line.back() == '\r') line.pop_back();
                osInfo += (osInfo.empty() ? "" : "\n") + line;
            }
        }
#else
        osInfo = ProcessRunner::runOrThrow("uname -a", 5000);
#endif
        // Trim trailing whitespace
        while (!osInfo.empty() && (osInfo.back() == '\n' || osInfo.back() == '\r')) {
            osInfo.pop_back();
        }
    } catch (const std::exception& e) {
        osInfo = std::string("unknown: ") + e.what();
    }
    result["os"] = osInfo;

    // --- PATH entries ---
    json pathEntries = json::array();
    std::string pathVar;
#ifdef _WIN32
    pathVar = getEnvVar("PATH", "");
    char delimiter = ';';
#else
    pathVar = getEnvVar("PATH", "");
    char delimiter = ':';
#endif
    if (!pathVar.empty()) {
        std::istringstream stream(pathVar);
        std::string entry;
        while (std::getline(stream, entry, delimiter)) {
            if (!entry.empty()) {
                pathEntries.push_back(entry);
            }
        }
    }
    result["path"] = pathEntries;

    // --- Installed tools ---
    json tools = json::object();
    const std::vector<std::string> toolNames = {
        "shellcheck", "bats", "jq", "yq", "curl", "git", "docker"
    };
    for (const auto& name : toolNames) {
        tools[name] = isToolAvailable(name);
    }
    result["tools"] = tools;
    result["python"] = pythonLibraries();

    return result;
}

// ---------------------------------------------------------------------------
// get_system_info
// ---------------------------------------------------------------------------

namespace {

double tenths(double value) { return std::round(value * 10.0) / 10.0; }
double gigabytes(double bytes) { return tenths(bytes / 1e9); }

struct CpuTicks {
    unsigned long long busy = 0;
    unsigned long long total = 0;
};

std::optional<CpuTicks> cpuTicks() {
#ifdef _WIN32
    FILETIME idle, kernel, user;
    if (!GetSystemTimes(&idle, &kernel, &user)) return std::nullopt;
    const auto ticks = [](const FILETIME& t) {
        return (static_cast<unsigned long long>(t.dwHighDateTime) << 32) | t.dwLowDateTime;
    };
    const unsigned long long total = ticks(kernel) + ticks(user);  // kernel time includes idle time
    return CpuTicks{total - ticks(idle), total};
#elif defined(__APPLE__)
    host_cpu_load_info_data_t load;
    mach_msg_type_number_t count = HOST_CPU_LOAD_INFO_COUNT;
    if (host_statistics(mach_host_self(), HOST_CPU_LOAD_INFO, reinterpret_cast<host_info_t>(&load), &count) !=
        KERN_SUCCESS) {
        return std::nullopt;
    }
    const unsigned long long busy = static_cast<unsigned long long>(load.cpu_ticks[CPU_STATE_USER]) +
                                    load.cpu_ticks[CPU_STATE_SYSTEM] + load.cpu_ticks[CPU_STATE_NICE];
    return CpuTicks{busy, busy + load.cpu_ticks[CPU_STATE_IDLE]};
#else
    std::ifstream stat("/proc/stat");
    std::string label;
    unsigned long long user = 0, nice = 0, system = 0, idle = 0, iowait = 0, irq = 0, softirq = 0, steal = 0;
    if (!(stat >> label >> user >> nice >> system >> idle >> iowait >> irq >> softirq >> steal) || label != "cpu") {
        return std::nullopt;
    }
    const unsigned long long busy = user + nice + system + irq + softirq + steal;
    return CpuTicks{busy, busy + idle + iowait};
#endif
}

struct MemoryFigures {
    double total = 0;
    double available = 0;
};

std::optional<MemoryFigures> memoryFigures() {
#ifdef _WIN32
    MEMORYSTATUSEX status{};
    status.dwLength = sizeof status;
    if (!GlobalMemoryStatusEx(&status)) return std::nullopt;
    return MemoryFigures{static_cast<double>(status.ullTotalPhys), static_cast<double>(status.ullAvailPhys)};
#elif defined(__APPLE__)
    uint64_t total = 0;
    size_t size = sizeof total;
    if (sysctlbyname("hw.memsize", &total, &size, nullptr, 0) != 0) return std::nullopt;
    vm_statistics64_data_t vm;
    mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
    if (host_statistics64(mach_host_self(), HOST_VM_INFO64, reinterpret_cast<host_info64_t>(&vm), &count) !=
        KERN_SUCCESS) {
        return std::nullopt;
    }
    // As psutil counts it: free pages (less the speculative ones) plus inactive pages.
    const double freePages = std::max(0.0, static_cast<double>(vm.free_count) -
                                               static_cast<double>(vm.speculative_count));
    const double availableBytes = std::min(static_cast<double>(total),
                                           (freePages + static_cast<double>(vm.inactive_count)) *
                                               static_cast<double>(vm_kernel_page_size));
    return MemoryFigures{static_cast<double>(total), availableBytes};
#else
    std::ifstream info("/proc/meminfo");
    double totalKb = -1, availableKb = -1;
    for (std::string line; std::getline(info, line);) {
        std::istringstream fields(line);
        std::string key;
        double value = 0;
        if (!(fields >> key >> value)) continue;
        if (key == "MemTotal:") totalKb = value;
        if (key == "MemAvailable:") availableKb = value;
    }
    if (totalKb < 0 || availableKb < 0) return std::nullopt;
    return MemoryFigures{totalKb * 1024.0, availableKb * 1024.0};
#endif
}

std::string osName() {
#ifdef _WIN32
    SYSTEM_INFO system{};
    GetNativeSystemInfo(&system);
    const char* machine = system.wProcessorArchitecture == PROCESSOR_ARCHITECTURE_ARM64 ? "ARM64"
                          : system.wProcessorArchitecture == PROCESSOR_ARCHITECTURE_AMD64 ? "AMD64"
                                                                                           : "x86";
    return std::string("Windows (") + machine + ")";
#else
    struct utsname name {};
    if (uname(&name) != 0) return "unknown";
    return std::string(name.sysname) + " " + name.release + " (" + name.machine + ")";
#endif
}

std::string cpuModel() {
#ifdef _WIN32
    char name[512]{};
    DWORD size = sizeof name;
    if (RegGetValueA(HKEY_LOCAL_MACHINE, "HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0", "ProcessorNameString",
                     RRF_RT_REG_SZ, nullptr, name, &size) == ERROR_SUCCESS) {
        return name;
    }
#elif defined(__APPLE__)
    char name[512]{};
    size_t size = sizeof name;
    if (sysctlbyname("machdep.cpu.brand_string", name, &size, nullptr, 0) == 0) return name;
#else
    std::ifstream info("/proc/cpuinfo");
    for (std::string line; std::getline(info, line);) {
        const size_t colon = line.find(':');
        if (colon == std::string::npos || line.substr(0, line.find_last_not_of(" \t", colon - 1) + 1) != "model name") {
            continue;
        }
        const size_t first = line.find_first_not_of(" \t", colon + 1);
        if (first != std::string::npos) return line.substr(first);
    }
#endif
    return {};
}

void addNamedDevices(json& result, const json& devices) {
    if (!devices.is_object()) return;
    for (const char* key : {"amd_igpu", "amd_dgpu", "amd_gpu", "nvidia_gpu", "metal", "amd_npu"}) {
        if (!devices.contains(key)) continue;
        const auto add = [&](const json& device) {
            if (!device.is_object() || !device.value("available", false)) return;
            const auto name = device.value("name", std::string{});
            if (name.empty()) return;
            const std::string type = std::string(key) == "amd_npu" ? "npu" : "gpu";
            json& names = result[type + "_devices"];
            if (std::find(names.begin(), names.end(), name) == names.end()) names.push_back(name);
        };
        const json& entries = devices[key];
        if (entries.is_array()) {
            for (const auto& entry : entries) add(entry);
        } else {
            add(entries);
        }
    }
}

}  // namespace

ToolInfo BashTools::systemInfo(std::function<json()> hardwareInfo) {
    ToolInfo info;
    info.name = "get_system_info";
    info.description =
        "Get information about the current system (OS, CPU model, GPU/NPU, memory, disk). Answers \"how much free disk "
        "space / memory do I have?\" directly; no shell command is needed.";
    info.parameters = {};
    info.callback = [hardwareInfo = std::move(hardwareInfo)](const json& args) { return doSystemInfo(args, hardwareInfo); };
    info.policy = ToolPolicy::ALLOW;
    return info;
}

json BashTools::doSystemInfo(const json& /*args*/, const std::function<json()>& hardwareInfo) {
    json result = {{"status", "success"}, {"os", osName()}};
    std::vector<std::string> missing;

    result["cpu_count"] = std::thread::hardware_concurrency();
    const std::string processor = cpuModel();
    if (!processor.empty()) result["cpu_model"] = processor;
    else missing.push_back("CPU model");
    // A missing model server must not be interpreted as evidence that this PC has no GPU or NPU.
    result["gpu_devices"] = json::array();
    result["npu_devices"] = json::array();
    if (hardwareInfo) {
        try {
            const json hardware = hardwareInfo();
            if (hardware.contains("devices") && hardware["devices"].is_object()) {
                addNamedDevices(result, hardware["devices"]);
            } else {
                missing.push_back("GPU/NPU devices (model server provided no device list)");
            }
        } catch (const std::exception&) {
            missing.push_back("GPU/NPU devices (model server unavailable)");
        }
    } else {
        missing.push_back("GPU/NPU devices (model server not configured)");
    }
    const std::optional<CpuTicks> before = cpuTicks();
    std::optional<CpuTicks> after;
    for (int attempt = 0; attempt < 10; ++attempt) {
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        after = cpuTicks();
        if (!before || !after || after->total > before->total) break;
    }
    if (before && after && after->total > before->total) {
        result["cpu_percent"] =
            tenths(100.0 * static_cast<double>(after->busy - before->busy) / static_cast<double>(after->total - before->total));
    } else {
        missing.push_back("CPU load");
    }

    if (const std::optional<MemoryFigures> memory = memoryFigures(); memory && memory->total > 0) {
        result["memory_total_gb"] = gigabytes(memory->total);
        result["memory_available_gb"] = gigabytes(memory->available);
        result["memory_used_pct"] = tenths((memory->total - memory->available) / memory->total * 100.0);
    } else {
        missing.push_back("memory");
    }

    std::error_code ec;
#ifdef _WIN32
    const std::filesystem::path root = std::filesystem::current_path(ec).root_path();
#else
    const std::filesystem::path root = "/";
#endif
    const std::filesystem::space_info disk = std::filesystem::space(root, ec);
    if (!ec && disk.capacity > 0) {
        result["disk_total_gb"] = gigabytes(static_cast<double>(disk.capacity));
        // Free is shared across an APFS container; macOS's "/" alone has used only the system's few GB.
        result["disk_free_gb"] = gigabytes(static_cast<double>(disk.available));
        result["disk_used_pct"] =
            tenths(static_cast<double>(disk.capacity - disk.available) / static_cast<double>(disk.capacity) * 100.0);
    } else {
        missing.push_back("disk space (" + (ec ? ec.message() : std::string("no size reported")) + ")");
    }

    if (!missing.empty()) {
        std::string note = "This machine did not report: ";
        for (size_t i = 0; i < missing.size(); ++i) note += (i ? ", " : "") + missing[i];
        result["note"] = note + ".";
    }
    return result;
}

// ---------------------------------------------------------------------------
// Shell detection
// ---------------------------------------------------------------------------

#ifdef _WIN32
namespace {
// A PATH scan, not `where`: cmd.exe would run a where.bat in the working folder first.
std::vector<std::string> whereAll(const std::string& name) { return findProgramsOnPath(name); }

std::string findPosixShell() {
    // System32\bash.exe and the WindowsApps alias launch WSL, whose Linux side
    // can't see C:\ paths as written.
    for (const char* name : {"bash", "sh"}) {
        for (const auto& path : whereAll(name)) {
            const std::string l = detail::lowerAscii(path);
            if (l.find("\\windows\\system32\\") != std::string::npos ||
                l.find("\\windowsapps\\") != std::string::npos) {
                continue;
            }
            return path;
        }
    }
    // Git for Windows usually puts only <git>\cmd on PATH; its bash is beside it.
    for (const auto& git : whereAll("git")) {
        const std::filesystem::path root = std::filesystem::path(git).parent_path().parent_path();
        for (const char* rel : {"bin\\bash.exe", "usr\\bin\\bash.exe"}) {
            std::error_code ec;
            if (std::filesystem::is_regular_file(root / rel, ec)) return (root / rel).string();
        }
    }
    return "";
}
}  // namespace
#endif

std::string BashTools::detectShell() {
#ifdef _WIN32
    // Quoted full path of Git Bash / MSYS2, or "" for cmd.exe.
    static const std::string shell = [] {
        const std::string path = findPosixShell();
        return path.empty() ? std::string() : "\"" + path + "\"";
    }();
    return shell;
#else
    // On POSIX, prefer bash, fall back to sh. Looked up once: the lookup runs a program.
    static const std::string shell = isToolAvailable("bash") ? "bash" : "sh";
    return shell;
#endif
}

// ---------------------------------------------------------------------------
// Tool availability check
// ---------------------------------------------------------------------------

bool BashTools::isToolAvailable(const std::string& toolName) {
    if (toolName.empty()) {
        return false;
    }

#ifdef _WIN32
    return !findProgramOnPath(toolName).empty();
#else
    std::string cmd = "which " + toolName + " >/dev/null 2>&1";

    try {
        ProcessResult result = ProcessRunner::run(cmd, 3000);
        return result.exitCode == 0;
    } catch (const std::exception&) {
        // A probe: `which` that cannot run says no more than one that finds nothing.
        return false;
    }
#endif
}

} // namespace gaia
