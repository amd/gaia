// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "python_tool.h"

#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <random>
#include <sstream>
#include <stdexcept>
#include <vector>

#include "../../src/shell_quote.h"

namespace gaia {

namespace fs = std::filesystem;

namespace {

constexpr int kDefaultTimeoutS = 120;
constexpr int kMaxTimeoutS = 1800;
// The internet and web switches read a script's text up to this size; a longer snippet
// could hide what it does past the part that was read.
constexpr std::size_t kMaxSnippetBytes = 200 * 1024;

json notRun(const std::string& why) {
    return json{{"status", "error"}, {"error", why}, {"has_errors", true}, {"executed", false}};
}

std::string trimmed(const std::string& s) {
    const auto first = s.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return "";
    return s.substr(first, s.find_last_not_of(" \t\r\n") - first + 1);
}

std::string stringArg(const json& args, const char* name) {
    return args.contains(name) && args[name].is_string() ? args[name].get<std::string>() : std::string();
}

// A path as one shell word. Forward slashes, so a POSIX shell on Windows reads it too.
std::string quotedPath(const fs::path& path) { return detail::shellQuote(path.generic_u8string()); }

// `args` as separate words: split on spaces, with '...' and "..." keeping a word together.
// Throws std::invalid_argument for a quote left open.
std::vector<std::string> splitArgs(const std::string& text) {
    std::vector<std::string> words;
    std::string word;
    bool inWord = false;
    char quote = 0;
    for (const char c : text) {
        if (quote) {
            if (c == quote) quote = 0;
            else word += c;
        } else if (c == '\'' || c == '"') {
            quote = c;
            inWord = true;
        } else if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            if (inWord) words.push_back(word);
            word.clear();
            inWord = false;
        } else {
            word += c;
            inWord = true;
        }
    }
    if (quote) throw std::invalid_argument("`args` has a quote that is never closed.");
    if (inWord) words.push_back(word);
    return words;
}

// Whether `word` reaches the script as written. The quoting on Windows is a pair of double
// quotes, which cmd.exe and a POSIX shell both read through for some characters.
bool passesUnchanged(const std::string& word) {
#ifdef _WIN32
    return word.find_first_of("\"%&|<>^!$`") == std::string::npos;
#else
    (void)word;
    return true;  // single quotes: nothing inside them is special
#endif
}

// The interpreter the shell would start: its PATH, so an activated virtual environment wins.
std::string findPython(const PythonToolHooks& hooks) {
#ifdef _WIN32
    const std::vector<std::string> candidates = {"python", "py -3", "python3"};
#else
    const std::vector<std::string> candidates = {"python3", "python"};
#endif
    for (const auto& candidate : candidates) {
        const json probe = hooks.runShell(json{{"command", candidate + " --version"}, {"timeout_ms", 15000}});
        if (probe.is_object() && probe.value("exit_code", -1) == 0 && !probe.value("timed_out", false)) {
            return candidate;
        }
    }
    return "";
}

std::string lastLine(const std::string& text) {
    std::istringstream in(text);
    std::string line, last;
    while (std::getline(in, line)) {
        const std::string t = trimmed(line);
        if (!t.empty()) last = t;
    }
    return last.substr(0, 300);
}

std::string randomName() {
    std::random_device rd;
    static const char hex[] = "0123456789abcdef";
    std::string out;
    for (int i = 0; i < 12; ++i) out += hex[rd() % 16];
    return out;
}

// Deletes the snippet's file when the run is over, however it ends.
struct TempScript {
    fs::path path;
    ~TempScript() {
        std::error_code ec;
        if (!path.empty()) fs::remove(path, ec);
    }
};

} // namespace

int resolvePythonTimeout(const json& requested) {
    const std::string omit = " Omit it for the " + std::to_string(kDefaultTimeoutS) + "s default.";
    if (requested.is_null()) return kDefaultTimeoutS;
    double seconds = 0;
    if (requested.is_number_integer() || requested.is_number_unsigned()) {
        seconds = requested.get<double>();
    } else if (requested.is_number_float() && std::floor(requested.get<double>()) == requested.get<double>()) {
        seconds = requested.get<double>();
    } else {
        throw std::invalid_argument("timeout must be a whole number of seconds, got " + requested.dump() + "." + omit);
    }
    if (seconds <= 0) {
        throw std::invalid_argument("timeout must be a positive number of seconds, got " + requested.dump() + "." +
                                    omit);
    }
    if (seconds > kMaxTimeoutS) {
        throw std::invalid_argument("timeout can be at most " + std::to_string(kMaxTimeoutS) + " seconds, got " +
                                    requested.dump() + ". Split the job into smaller runs.");
    }
    return static_cast<int>(seconds);
}

ToolInfo runPythonTool(PythonToolHooks hooks) {
    ToolInfo info;
    info.name = "run_python";
    info.description =
        "Run a Python snippet (`code`) or a saved script (`path`) and return what it printed. Every call "
        "starts a new interpreter: nothing carries over. For a long script, write it to a file, run it by "
        "`path`, and fix it with file_edit instead of sending it again. It runs in the shell's current "
        "folder with the Python on its PATH. Report numbers from its output.";
    info.parameters = {
        {"code", ToolParamType::STRING, false, "Python source to run; print() whatever you need back. Not with `path`."},
        {"path", ToolParamType::STRING, false, "A saved .py file to run instead of `code`."},
        {"args", ToolParamType::STRING, false, "Space-separated command-line arguments for the script at `path`."},
        {"timeout", ToolParamType::INTEGER, false, "Max seconds to run (default 120, max 1800)."},
    };
    info.policy = ToolPolicy::CONFIRM;
    info.callback = [hooks](const json& args) -> json {
        const std::string code = stringArg(args, "code");
        const std::string path = trimmed(stringArg(args, "path"));
        const std::string scriptArgs = trimmed(stringArg(args, "args"));
        if (trimmed(code).empty() == path.empty()) {
            return notRun(std::string("Give run_python exactly one of `code` (Python source) or `path` (a saved "
                                      ".py file to run)") + (path.empty() ? "." : ", not both."));
        }
        if (path.empty() && !scriptArgs.empty()) {
            return notRun("`args` are passed to a saved script: give its `path` instead of `code`, or drop `args`.");
        }
        int timeout = 0;
        try {
            timeout = resolvePythonTimeout(args.contains("timeout") ? args["timeout"] : json(nullptr));
        } catch (const std::invalid_argument& e) {
            return notRun(e.what());
        }

        TempScript snippet;
        fs::path script;
        std::error_code ec;
        if (!path.empty()) {
            script = fs::u8path(path);
            if (script.is_relative()) script = fs::u8path(hooks.cwd ? hooks.cwd() : std::string()) / script;
            script = script.lexically_normal();
            if (hooks.checkPath) {
                const std::string denied = hooks.checkPath(script.u8string());
                if (!denied.empty()) return notRun(denied);
            }
            if (!fs::is_regular_file(script, ec)) return notRun("No Python file at " + script.u8string() + ".");
        } else {
            if (code.size() > kMaxSnippetBytes) {
                return notRun("This snippet is " + std::to_string(code.size() / 1024) + " KB; run_python takes up to " +
                              std::to_string(kMaxSnippetBytes / 1024) + " KB of `code`. Save it to a file with "
                              "file_write and run it by `path`.");
            }
            // A folder only this user can write: what was approved is what runs.
            const std::string home = hooks.snippetDir ? hooks.snippetDir() : std::string();
            if (home.empty()) {
                return notRun("There is nowhere private to write the snippet: neither GAIA_HOME nor the home "
                              "folder is set. Save the code to a file and run it by `path`.");
            }
            const fs::path dir = fs::u8path(home);
            fs::create_directories(dir, ec);
            if (ec) return notRun("Couldn't create " + dir.u8string() + " to run the snippet from: " + ec.message() + ".");
            fs::permissions(dir, fs::perms::owner_all, fs::perm_options::replace, ec);
            if (ec) return notRun("Couldn't make " + dir.u8string() + " private to run the snippet from: " + ec.message() + ".");
            script = snippet.path = dir / ("snippet-" + randomName() + ".py");
            std::ofstream out(script, std::ios::binary | std::ios::trunc);
            out << code;
            out.close();
            if (!out) return notRun("Couldn't write the snippet to " + script.u8string() + " to run it.");
        }

        const std::string python = findPython(hooks);
        if (python.empty()) {
            return notRun("Python isn't installed, or isn't on the PATH this shell uses, so nothing ran. Tell the "
                          "user to install Python 3 (python.org) or activate their environment, then try again.");
        }
        std::string command = python + " " + quotedPath(script);
        std::vector<std::string> words;
        try {
            words = splitArgs(scriptArgs);
        } catch (const std::invalid_argument& e) {
            return notRun(e.what());
        }
        for (const auto& word : words) {
            if (!passesUnchanged(word)) {
                return notRun("The argument " + word + " holds a character Windows would read as part of the command "
                              "line (one of \" % & | < > ^ ! $ `), so the script would not get it as written. Put that "
                              "value in the script, or in a file the script reads.");
            }
            command += " " + detail::shellQuote(word);
        }

        if (hooks.refusal) {
            std::string why = hooks.refusal(command);
            if (!why.empty() && !snippet.path.empty()) {
                // The model sent code, not a file: don't answer with a path it never saw.
                const std::string file = script.generic_u8string();
                for (std::size_t at; (at = why.find(file)) != std::string::npos;) why.replace(at, file.size(), "the snippet");
            }
            if (!why.empty()) return notRun(why);
        }

        const auto started = std::chrono::steady_clock::now();
        const json ran = hooks.runShell(json{{"command", command}, {"timeout_ms", timeout * 1000}});
        const double seconds =
            std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        if (!ran.is_object() || ran.contains("error")) {
            return notRun(ran.is_object() ? ran.value("error", "the shell could not start Python")
                                          : std::string("the shell could not start Python"));
        }
        const int exitCode = ran.value("exit_code", -1);
        const bool timedOut = ran.value("timed_out", false);
        const bool ok = exitCode == 0 && !timedOut;
        json out = {{"status", ok ? "success" : "error"},
                    {"stdout", ran.value("stdout", "")},
                    {"stderr", ran.value("stderr", "")},
                    {"return_code", exitCode},
                    {"has_errors", !ok},
                    {"executed", true},
                    {"duration_seconds", std::round(seconds * 100) / 100}};
        if (ran.value("cancelled", false)) out["cancelled"] = true;
        if (timedOut) {
            out["error"] = "Python ran past its " + std::to_string(timeout) + "s limit and was stopped. Raise "
                           "`timeout` (max " + std::to_string(kMaxTimeoutS) + ") or make the job smaller.";
        } else if (!ok) {
            const std::string last = lastLine(ran.value("stderr", ""));
            out["error"] = "Python exited with code " + std::to_string(exitCode) + (last.empty() ? "" : ": " + last);
        }
        return out;
    };
    return info;
}

} // namespace gaia
