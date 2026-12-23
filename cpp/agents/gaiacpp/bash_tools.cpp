// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "bash_tools.h"
#include "text_util.h"
#include "tool_limits.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <vector>

#include <gaia/process.h>
#include <gaia/security.h>

#ifdef _WIN32
#include <windows.h>
#include <winreg.h>
// After windows.h, whose types they use.
#include <psapi.h>
#include <tlhelp32.h>
#else
#include <sys/utsname.h>
#include <unistd.h>
#endif
#ifdef __APPLE__
#include <libproc.h>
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
    info.description =
        "Execute a shell command and return its output. "
        "The command runs in the detected shell (bash preferred, sh fallback). "
        "Commands start in the task folder, so relative paths need no 'cd' to it "
        "first. A 'cd' or an exported variable stays in effect for later "
        "commands; the current directory is returned as cwd, and a note says "
        "when it is not the task folder. On Windows without a POSIX shell, "
        "commands run as a cmd.exe script, so write a for-loop variable as %%i "
        "rather than %i. Very long output keeps its start and its end, with a "
        "line between them saying how much was left out. A command gets " +
        std::to_string(DEFAULT_TIMEOUT_MS / 1000) +
        " seconds unless timeout_ms asks for more, as a long build or test run needs. "
        "Set description: what it's for, in plain words.";
    info.parameters = {
        {"command", ToolParamType::STRING, /*required=*/true,
         "The shell command to execute"},
        {"timeout_ms", ToolParamType::INTEGER, /*required=*/false,
         "Timeout in milliseconds (default: " + std::to_string(DEFAULT_TIMEOUT_MS) + ")"},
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
        return shellCommandScope(args.value("command", ""), !detectShell().empty());
    };
    info.needsConfirm = [session](const json& args) {
        const ShellSession& shell = session ? *session : defaultSession();
        return !isReadOnlyShellCommand(args.value("command", ""), !detectShell().empty(), shell.cwd());
    };
    return info;
}

namespace {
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

json BashTools::doBashExecute(ShellSession& session, const json& args) {
    std::string command = args.value("command", "");
    if (command.empty()) {
        return {{"error", "command parameter is required"}};
    }

    int timeoutMs = args.value("timeout_ms", DEFAULT_TIMEOUT_MS);
    if (timeoutMs <= 0) {
        timeoutMs = DEFAULT_TIMEOUT_MS;
    }

    const ProcessResult result =
        session.run(command, timeoutMs, detail::kCommandOutputHeadBytes, detail::kCommandOutputTailBytes);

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
        note = "The command was stopped at its time limit of " + durationText(timeoutMs) +
               ". If it needs longer, run it again with a larger timeout_ms.";
    }
    if (!sameFolder(session.cwd(), session.startCwd())) {
        note += std::string(note.empty() ? "" : " ") + "The shell is now in " + session.cwd() +
                ", not the task folder " + session.startCwd() +
                ", so later commands and relative paths start there. 'cd' back or call "
                "reset_shell_session to return.";
    }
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
        "Read the shell session's state: its current working directory and starting directory. "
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

struct ProgramUse {
    int processes = 0;
    double memory = 0;
};

// What is running, by program name. Never a command line: one can hold a password.
// A process this account may not look into counts with no memory.
std::map<std::string, ProgramUse> runningPrograms() {
    std::map<std::string, ProgramUse> out;
#ifdef _WIN32
    const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) return out;
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof entry;
    for (BOOL more = Process32FirstW(snapshot, &entry); more; more = Process32NextW(snapshot, &entry)) {
        if (entry.th32ProcessID == 0) continue;  // the idle process
        ProgramUse& use = out[std::filesystem::path(entry.szExeFile).u8string()];
        ++use.processes;
        if (const HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, entry.th32ProcessID)) {
            PROCESS_MEMORY_COUNTERS counters{};
            if (K32GetProcessMemoryInfo(process, &counters, sizeof counters)) {
                use.memory += static_cast<double>(counters.WorkingSetSize);
            }
            CloseHandle(process);
        }
    }
    CloseHandle(snapshot);
#elif defined(__APPLE__)
    std::vector<pid_t> pids(static_cast<size_t>(std::max(0, proc_listallpids(nullptr, 0))) + 64);
    const int count = proc_listallpids(pids.data(), static_cast<int>(pids.size() * sizeof(pid_t)));
    for (int i = 0; i < count && i < static_cast<int>(pids.size()); ++i) {
        char name[2 * MAXCOMLEN + 1]{};
        if (pids[i] <= 0 || proc_name(pids[i], name, sizeof name) <= 0) continue;
        ProgramUse& use = out[name];
        ++use.processes;
        proc_taskinfo task{};
        if (proc_pidinfo(pids[i], PROC_PIDTASKINFO, 0, &task, sizeof task) == static_cast<int>(sizeof task)) {
            use.memory += static_cast<double>(task.pti_resident_size);
        }
    }
#else
    std::error_code ec;
    for (std::filesystem::directory_iterator it("/proc", ec), end; !ec && it != end; it.increment(ec)) {
        const std::string pid = it->path().filename().string();
        if (pid.find_first_not_of("0123456789") != std::string::npos) continue;
        std::string name;
        std::ifstream comm(it->path() / "comm");
        if (!std::getline(comm, name) || name.empty()) continue;  // it ended meanwhile
        double pages = 0, resident = 0;
        std::ifstream statm(it->path() / "statm");
        statm >> pages >> resident;
        if (pages <= 0) continue;  // a kernel thread
        ProgramUse& use = out[name];
        ++use.processes;
        use.memory += resident * static_cast<double>(sysconf(_SC_PAGESIZE));
    }
#endif
    return out;
}

json largestPrograms(const std::map<std::string, ProgramUse>& programs) {
    constexpr size_t kShown = 12;
    std::vector<std::pair<std::string, ProgramUse>> sorted(programs.begin(), programs.end());
    std::stable_sort(sorted.begin(), sorted.end(),
                     [](const auto& a, const auto& b) { return a.second.memory > b.second.memory; });
    if (sorted.size() > kShown) sorted.resize(kShown);
    json out = json::array();
    for (const auto& [name, use] : sorted) {
        json row = {{"name", name}, {"memory_gb", std::round(use.memory / 1e7) / 100.0}};
        if (use.processes > 1) row["processes"] = use.processes;
        out.push_back(std::move(row));
    }
    return out;
}

// Null where there is no battery, or on macOS, where asking takes another framework.
json batteryStatus() {
#ifdef _WIN32
    SYSTEM_POWER_STATUS power{};
    if (!GetSystemPowerStatus(&power) || power.BatteryFlag == 255 || (power.BatteryFlag & 128) ||
        power.BatteryLifePercent > 100) {
        return nullptr;
    }
    return {{"percent", power.BatteryLifePercent}, {"plugged_in", power.ACLineStatus == 1}};
#elif defined(__linux__)
    std::error_code ec;
    for (std::filesystem::directory_iterator it("/sys/class/power_supply", ec), end; !ec && it != end; it.increment(ec)) {
        std::string type, status, scope;
        int percent = -1;
        std::ifstream(it->path() / "type") >> type;
        std::ifstream(it->path() / "scope") >> scope;
        std::ifstream(it->path() / "capacity") >> percent;
        std::ifstream state(it->path() / "status");
        std::getline(state, status);
        // A wireless mouse or controller lists its own battery, with the scope "Device".
        if (type == "Battery" && scope != "Device" && percent >= 0) return {{"percent", percent}, {"plugged_in", status != "Discharging"}};
    }
    return nullptr;
#else
    return nullptr;
#endif
}

// The models in the model server's memory, from its /health reply.
json loadedModels(const json& health) {
    json out = json::array();
    if (!health.is_object() || !health.contains("all_models_loaded") || !health["all_models_loaded"].is_array()) return out;
    for (const auto& entry : health["all_models_loaded"]) {
        if (!entry.is_object()) continue;
        const auto text = [&](const char* key) {
            const auto found = entry.find(key);
            return found != entry.end() && found->is_string() ? found->get<std::string>() : std::string();
        };
        json model = {{"name", text("model_name")}};
        for (const char* key : {"type", "device"}) {
            if (!text(key).empty()) model[key] = text(key);
        }
        const auto options = entry.find("recipe_options");
        if (options != entry.end() && options->is_object() && options->contains("ctx_size") &&
            (*options)["ctx_size"].is_number_integer()) {
            model["context_tokens"] = (*options)["ctx_size"];
        }
        out.push_back(std::move(model));
    }
    return out;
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

ToolInfo BashTools::systemInfo(std::function<json()> hardwareInfo, std::function<json()> serverHealth) {
    ToolInfo info;
    info.name = "get_system_info";
    info.description =
        "Get information about the current system (OS, CPU model, GPU/NPU, memory, disk, battery), the running "
        "programs that use the most memory, and the AI models loaded in the local model server (Lemonade). Answers "
        "\"how much free disk space / memory do I have?\", \"what is using my memory?\" and \"which models are "
        "loaded?\" directly; no shell command is needed.";
    info.parameters = {};
    info.callback = [hardwareInfo = std::move(hardwareInfo), serverHealth = std::move(serverHealth)](const json& args) {
        return doSystemInfo(args, hardwareInfo, serverHealth);
    };
    info.policy = ToolPolicy::ALLOW;
    return info;
}

json BashTools::doSystemInfo(const json& /*args*/, const std::function<json()>& hardwareInfo,
                             const std::function<json()>& serverHealth) {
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

    const std::map<std::string, ProgramUse> programs = runningPrograms();
    if (!programs.empty()) {
        result["running_programs"] = programs.size();
        result["programs_using_most_memory"] = largestPrograms(programs);
    } else {
        missing.push_back("running programs");
    }
    if (json battery = batteryStatus(); !battery.is_null()) result["battery"] = std::move(battery);
#ifdef __APPLE__
    else missing.push_back("battery");
#endif
    if (serverHealth) {
        try {
            result["loaded_models"] = loadedModels(serverHealth());
        } catch (const std::exception&) {
            missing.push_back("loaded models (model server unavailable)");
        }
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
