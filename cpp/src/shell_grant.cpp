// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What an "always allow" covers for a shell command. Apart from security.cpp, so a program that
// offers no shell grant doesn't link the shell parser.

#include <algorithm>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "gaia/process.h"
#include "gaia/security.h"
#include "gaia/shell_guard.h"
#include "gaia/tool_registry.h"
#include "long_option.h"
#include "text_util.h"

namespace gaia {

namespace {
std::string oneCommandFamily(const ShellPart& part, bool& chatOnly);
bool isRunner(std::string name);
bool mayStoreInput(const std::string& family, bool posixShell);

// The commands of a line, or false when they can't all be told apart.
bool shellParts(const std::string& command, bool posixShell, std::vector<ShellPart>& parts) {
    if (posixShell) {
        const ShellJudgement judged = judgeShellCommand(command, "", {}, nullptr);
        parts = judged.commands;
        return !judged.unlisted && !parts.empty();
    }
    std::vector<std::vector<std::string>> segments;
    if (!splitShellCommand(dropQuietRedirects(command, false), false, segments)) return false;
    for (const auto& words : segments) {
        parts.push_back({words, words.empty() ? "" : words[0]});
        for (size_t i = 1; i < words.size(); ++i) parts.back().text += " \"" + words[i] + "\"";
        // Which word was quoted is lost in the split, so a quote counts for every part.
        parts.back().quotes = command.find('"') != std::string::npos;
        parts.back().fed = parts.size() > 1 && command.find('|') != std::string::npos;
    }
    return true;
}
}  // namespace

std::string shellCommandScope(const std::string& command, bool posixShell, std::string* why) {
    const std::string cmd = detail::trim(command);
    // Approved only as written, as the user saw it.
    const std::string exact = "exact:" + cmd;
    std::vector<ShellPart> parts;
    if (!shellParts(cmd, posixShell, parts)) return exact;
    // A line grants every program in it, like Full-featured, and a delete in a line is never granted.
    // cd and a read filter (| head) are left out only where that part would run without asking on its own.
    static const std::set<std::string> filters = {"cd", "head", "tail", "grep", "wc", "cat", "echo"};
    static const std::set<std::string> deletes = {"rm",          "del",           "rmdir",     "git clean",
                                                  "git reset",   "git restore",   "git push",  "git branch",
                                                  "git stash",   "git checkout"};
    // They may be given a brace list of plain names.
    static const std::set<std::string> fileCommands = {"mkdir", "touch", "cp", "mv", "ls", "cat", "head", "tail", "wc", "rmdir"};
    // They change nothing and read nothing. None is built into cmd.exe, which would run a file by that name.
    static const std::set<std::string> idle = {"sleep", "true", "wait", ":"};
    std::vector<std::string> families, readers, asks;  // `asks` leaves out every part that only reads
    bool chatOnly = false;
    // `fed`: a part may run or save what it reads. `fedCode`: and that may come from code.
    // `plain`: every part has a name of its own.
    bool fed = false, fedCode = false, plain = true;
    for (const ShellPart& part : parts) {
        const std::string program = part.words.empty() ? "" : part.words[0];
        // The checks below read words as written, and a brace list ({a,b}) gives others.
        if (part.braces && (part.bracesHide || !fileCommands.count(program))) return exact;
        const bool quiet = !part.redirects && ((posixShell && idle.count(program)) || (filters.count(program) && isReadOnlyShellCommand(part.text, posixShell)));
        if (quiet && oneCommandFamily(part, chatOnly).empty()) plain = false;
        if (quiet && program == "cd") continue;
        bool code = false;
        const std::string family = quiet ? program : oneCommandFamily(part, code);
        // A delete's grant covers one plain command, never a line or a quoted word.
        if (deletes.count(family) && (parts.size() > 1 || cmd.find_first_of("\"'\\") != std::string::npos)) {
            if (why) *why = "delete";
            return exact;
        }
        if (family.empty()) return exact;
        const bool reads = quiet || isReadOnlyShellCommand(part.text, posixShell);
        if (part.fed && !reads && mayStoreInput(family, posixShell)) {
            fed = true;
            fedCode = fedCode || chatOnly || (code && isRunner(family));
        }
        chatOnly = chatOnly || code;
        auto& list = quiet ? readers : families;
        if (std::find(list.begin(), list.end(), family) == list.end()) list.push_back(family);
        if (!reads && std::find(asks.begin(), asks.end(), family) == asks.end()) {
            asks.push_back(family);
        }
    }
    // What a command reads on its input is part of what it does. Only unquoted words on one line
    // (`echo y | npm init`) keep the program's name.
    if (fedCode || (fed && (!plain || cmd.find_first_of("\"'\\$`(<\n") != std::string::npos))) return exact;
    if (chatOnly) families = asks;
    // A line that only reads (`cat a | head`) is granted as its first program.
    if (families.empty()) families.push_back(readers.empty() ? "cd" : readers.front());
    std::string joined;
    for (const auto& family : families) joined += (joined.empty() ? "" : ", ") + family;
    return (chatOnly ? "chat:" : "cmd:") + joined;
}

std::string shellGrantScope(const std::string& command, bool posixShell) {
    if (command.find('\r') != std::string::npos) return "";
    if (posixShell && judgeShellCommand(command, "", {}, nullptr).uncertain) return "";
    const std::string scope = shellCommandScope(command, posixShell);
    std::vector<ShellPart> parts;
    // Named parts are judged alone: text on a program's standard input is not a command.
    if (scope.rfind("exact:", 0) == 0 || !shellParts(command, posixShell, parts)) parts.assign(1, {{}, command});
    const bool once = std::any_of(parts.begin(), parts.end(), [&](const auto& p) { return approvedOneTimeOnly(p.text, posixShell); });
    return once ? "" : scope;
}

namespace {
// Tools whose subcommands differ in risk: the grant covers one subcommand.
const std::set<std::string>& withSubcommand() {
    static const std::set<std::string> names = {
        "git", "npm", "pnpm", "yarn", "pip", "pip3", "uv", "cargo", "go", "docker",
        "kubectl", "gh", "make", "dotnet", "brew", "apt", "apt-get", "winget"};
    return names;
}

// Whether the program a grant names (`uv run`, `python -m uv run`) runs what it is given. git and gh are
// given messages, which run nothing.
bool isRunner(std::string name) {
    static const std::set<std::string> builders = {"cmake", "ctest", "ninja"};
    static const std::string module = "python -m ";
    if (name.rfind(module, 0) == 0) name.erase(0, module.size());
    name.resize((std::min)(name.find(' '), name.size()));
    return name != "git" && name != "gh" && (withSubcommand().count(name) || builders.count(name));
}

// Whether the program a grant names may run what it reads on its input, or save it to a file. A language's
// own grant already covers any code, git and gh take messages there, and the readers have no way to write.
bool mayStoreInput(const std::string& family, bool posixShell) {
    static const std::set<std::string> takes = {"python", "node", "perl", "ruby", "php", "rscript",
                                                "git commit", "git tag", "git notes"};
    // Not under cmd.exe, which would run a file by one of these names in the current folder.
    static const std::set<std::string> readers = {"cat", "head", "tail", "wc", "grep", "rg", "sort", "ls", "pwd",
                                                  "echo", "cd", "which", "stat", "du", "df"};
    return !takes.count(family) && family.rfind("gh ", 0) != 0 && !(posixShell && readers.count(family));
}

// Whether `program` is a runner and one of its arguments is more than a plain word. A grant then covers
// the line only as written.
bool runsAGivenArgument(const std::string& program, const ShellPart& part) {
    if (!isRunner(program)) return false;
    return part.quotes || std::any_of(part.words.begin(), part.words.end(), [](const std::string& w) {
        return w.find_first_of(" \t\r\n$") != std::string::npos;
    });
}

// A subcommand or module as a grant may name it: not a flag, and nothing that reads as a second name.
bool isPlainName(const std::string& word) {
    return !word.empty() && word[0] != '-' && word.find_first_of(" \t\r\n,$*?[{") == std::string::npos;
}

// The language `words` runs code in, for a program that runs whatever code it is given, or "" when the
// words can't be told apart. `-m` names a module, which is a program of its own.
std::string codeFamily(const ShellPart& part, const std::string& language) {
    const std::vector<std::string>& words = part.words;
    for (size_t i = 1; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w[0] != '-' || w == "-") return w.find_first_of("$*?[{") == std::string::npos ? language : "";
        if (language != "python") {
            // Only what hands over code: `node --run` starts another program.
            return w[1] != '-' || w == "--eval" || w == "--print" ? language : "";
        }
        const size_t at = w.find_first_not_of("uBIEsSOqvbdPxV.0123456789", 1);
        if (at == std::string::npos) continue;
        if (w[at] == 'c') return language;
        if ((w[at] == 'W' || w[at] == 'X') && (at + 1 < w.size() || ++i < words.size())) continue;
        if (w[at] != 'm') return w == "--version" ? language : "";
        std::string module = w.substr(at + 1);
        if (module.empty() && ++i < words.size()) module = words[i];
        if (part.expands || !isPlainName(module) || runsAGivenArgument(module, part)) return "";
        if (!withSubcommand().count(module)) return "python -m " + module;
        return i + 1 < words.size() && isPlainName(words[i + 1]) ? "python -m " + module + " " + words[i + 1] : "";
    }
    return language;  // code on standard input
}

// The name one command's grant goes by, or "" for one approved only as written. Sets `chatOnly` for a
// program that can do anything the user can, or that uses this PC's own ports.
std::string oneCommandFamily(const ShellPart& part, bool& chatOnly) {
    if (part.words.empty() || part.words[0].empty()) return "";
    if (part.words[0] == "nohup" && part.words.size() > 1 && part.words[1][0] != '-') {
        ShellPart run = part;
        run.words.erase(run.words.begin());
        return oneCommandFamily(run, chatOnly);
    }
    std::string program = part.words[0], sub;
#ifdef _WIN32
    program = detail::lowerAscii(program);
    if (program.size() > 4 && program.compare(program.size() - 4, 4, ".exe") == 0) program.resize(program.size() - 4);
#endif
    // Programs that run whatever code they are given, by the name their grant goes by.
    static const std::map<std::string, std::string> code = {{"python", "python"}, {"py", "python"}, {"node", "node"},
                                                            {"perl", "perl"}, {"ruby", "ruby"}, {"php", "php"},
                                                            {"Rscript", "rscript"}, {"rscript", "rscript"}};
    // python3.12 is python; `python.` could be a file by that name.
    const auto runs = code.find(program.substr(0, program.find_last_not_of("0123456789.") + 1));
    if (runs != code.end() && program.back() != '.') {
        chatOnly = true;
        // One that only this PC can reach is a smaller yes than any server.
        if (!part.expands && !loopbackServerPort(part.words).empty()) return kLoopbackServer;
        return codeFamily(part, runs->second);
    }
    if (part.redirects || part.expands || runsAGivenArgument(program, part)) return "";
    const auto& given = part.words;
    if (program == "curl") {
        const std::string port = loopbackPort(given);
        if (!port.empty()) chatOnly = true;
        if (port.empty()) return "";
        // Reading a page is a smaller yes than a request with its own method, headers or data.
        return "curl localhost:" + port + (plainRequest(given)->sends ? kAnyRequest : "");
    }
    // Programs that do one thing, whatever their arguments.
    static const std::set<std::string> plain = {
        "ls", "dir", "cat", "type", "head", "tail", "wc", "grep", "rg", "pwd", "echo", "cd", "which",
        "stat", "du", "df", "tree", "diff", "sort", "uniq", "mkdir", "md", "touch", "cp", "copy",
        "mv", "move", "ren", "rm", "del", "rmdir", "chmod", "pytest", "ctest", "cmake", "ninja", "tsc",
        "gcc", "g++", "cc", "c++", "clang", "clang++"};
    // They build what they are given; these flags make them run or load something else.
    static const std::set<std::string> compilers = {"gcc", "g++", "cc", "c++", "clang", "clang++"};
    static const std::vector<std::string> compilerRuns = {
        "-wrapper", "-fplugin", "-specs", "--specs", "-B", "-Wl,", "-Wa,", "-Wp,", "-Xlinker", "-Xclang",
        "-Xassembler", "-Xpreprocessor", "-fuse-ld", "--config", "-load", "-fpass-plugin", "--ld-path"};
    if (withSubcommand().count(program)) {
        // A flag before the subcommand (git -C elsewhere ...) changes what runs.
        if (given.size() < 2 || !isPlainName(sub = given[1])) return "";
        // git --output writes a file, and its text may come from a format given here or saved in a setting.
        if (program == "git" &&
            std::any_of(given.begin(), given.end(), [](const std::string& w) { return detail::mayBeLongOption(w, "--output"); })) {
            return "";
        }
        // gh's verbs differ in risk too: "always" for `gh issue comment` is not one for `gh issue close`.
        if (program == "gh") {
            if (given.size() < 3 || !isPlainName(given[2])) return "";
            return "gh " + sub + " " + given[2];
        }
        return program + " " + sub;
    }
    if (plain.count(program)) {
        // A flag that runs another program or writes a file is approved only as written.
        for (size_t at = 1; at < given.size(); ++at) {
            const std::string& w = given[at];
            // A grant for a program covers work in the folder, not a path that climbs out of it or names home.
            // cmd.exe expands %VAR% and !VAR! and drops ^ before the program sees its words.
            if (w[0] == '~' || w.find_first_of("%^!") != std::string::npos) return "";
            // A wildcard in an absolute path (/*, /h*/me) can match any folder on the machine.
            const bool absolute = w[0] == '/' || w[0] == '\\' || (w.size() > 1 && w[1] == ':');
            if (absolute && w.find_first_of("*?[{") != std::string::npos) return "";
            for (size_t dots = w.find(".."); dots != std::string::npos; dots = w.find("..", dots + 1)) {
                // C:..\x climbs from the drive's current folder.
                const bool starts = dots == 0 || w[dots - 1] == '/' || w[dots - 1] == '\\' || w[dots - 1] == '=' ||
                                    w[dots - 1] == ':';
                const size_t next = dots + 2;
                if (starts && (next == w.size() || w[next] == '/' || w[next] == '\\')) return "";
            }
            // A response file holds more flags; -o../x climbs without a path of its own.
            if (compilers.count(program) && (w[0] == '@' || w.find("..") != std::string::npos)) return "";
            if (w.size() < 2) continue;
#ifdef _WIN32
            if (program == "sort" && w[0] == '/' && (w[1] == 'o' || w[1] == 'O')) return "";
#endif
            if (w[0] != '-') continue;
            const bool longOpt = w[1] == '-';
            bool risky = false;
            if (program == "rg") {
                risky = w.rfind("--pre", 0) == 0 || w.rfind("--hostname-bin", 0) == 0;
            } else if (program == "sort") {
                risky = (!longOpt && w.find('o') != std::string::npos) || detail::mayBeLongOption(w, "--output") ||
                        detail::mayBeLongOption(w, "--compress-program");
            } else if (program == "tree") {
                risky = (!longOpt && w.find('o') != std::string::npos) || detail::mayBeLongOption(w, "--output");
            } else if (program == "cmake") {
                risky = !longOpt && (w[1] == 'P' || w[1] == 'E' || w[1] == 'C');
            } else if (compilers.count(program)) {
                // -MT and -MQ choose the text of the dependency file, -MF its name.
                const bool dependencyFile = w.rfind("-MF", 0) == 0 || w.rfind("-MT", 0) == 0 || w.rfind("-MQ", 0) == 0;
                risky = (part.quotes && dependencyFile) ||
                        std::any_of(compilerRuns.begin(), compilerRuns.end(),
                                    [&](const std::string& flag) { return w.rfind(flag, 0) == 0; });
            }
            if (risky) return "";
        }
        return program;
    }
    // Wrappers (env, xargs, sudo), a path to a program, VAR=x cmd.
    return "";
}
}  // namespace

std::string alwaysOffer(const ToolInfo* tool, const json& args, const std::string& riskNote, std::string* why) {
    std::string unused, &reason = why ? *why : unused;
    if (!tool) return "";
    // A note's grant could not cover what a later call carries.
    if (!riskNote.empty()) reason = "warned";
    if (!riskNote.empty()) return "";
    const std::string key = grantKeyOf(*tool, args);
    if (!isShellTool(tool->name)) return key;
    const ShellJudgement judged = judgeShellCommand(args.value("command", ""), "", {}, nullptr);
    if (key.empty()) reason = judged.uncertain ? "unnamed" : "one_time";
    // A chain kept as written would read as covering less than it does.
    if (key.find(":exact:") != tool->name.size() || !judged.compound) return key;
    reason = "unnamed";
    shellCommandScope(args.value("command", ""), true, &reason);
    return "";
}

}  // namespace gaia
