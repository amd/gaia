// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// Which shell commands an approval covers once only; tests/fixtures/one_time_commands.json lists them.

#include <algorithm>
#include <cctype>
#include <cstddef>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "gaia/security.h"
#include "shell_words.h"
#include "text_util.h"

namespace gaia {
namespace {

using Names = std::set<std::string>;
using Words = std::vector<std::string>;

bool isFlag(const std::string& word) { return word.size() > 1 && word[0] == '-'; }

// The words of `args` that are neither options nor the value of one in `withValue`.
Words operandsOf(const Words& args, const Names& withValue) {
    Words out;
    for (size_t i = 0; i < args.size(); ++i) {
        if (!isFlag(args[i])) out.push_back(args[i]);
        else if (withValue.count(args[i])) ++i;
    }
    return out;
}

// Whether a cluster of short options (-at) sets `flag`; one in `withValue` takes the rest of the word.
bool setsShort(const std::string& word, char flag, const std::string& withValue) {
    if (!isFlag(word) || word[1] == '-') return false;
    for (size_t i = 1; i < word.size() && word[i] != '='; ++i) {
        if (word[i] == flag) return true;
        if (withValue.find(word[i]) != std::string::npos) return false;
    }
    return false;
}

// Whether `gh api` sends anything but a GET: a body makes it a POST unless a method is named.
bool apiWrites(const Words& args) {
    static const Names body = {"--field", "--raw-field", "--input"};
    static const Names withValue = {"--header", "--jq", "--template", "--preview", "--cache", "--hostname"};
    bool hasBody = false;
    std::string method;
    for (size_t i = 0; i < args.size(); ++i) {
        const std::string& word = args[i];
        if (!isFlag(word)) continue;
        const size_t eq = word.find('=');
        const auto value = [&](size_t from) {
            if (from < word.size()) return word.substr(from + (word[from] == '=' ? 1 : 0));
            return ++i < args.size() ? args[i] : std::string();
        };
        if (word[1] == '-') {
            const std::string name = word.substr(0, eq);
            if (name == "--method") method = value(name.size());
            else if (body.count(name) || withValue.count(name)) value(name.size());
            hasBody = hasBody || body.count(name) > 0;
            continue;
        }
        size_t at = 1;
        while (at < word.size() && word[at] == 'i') ++at;  // --include takes no value
        if (at >= word.size()) continue;
        const char flag = word[at];
        const std::string given = value(at + 1);
        if (flag == 'X') method = given;
        else if (flag == 'f' || flag == 'F') hasBody = true;
    }
    return method.empty() ? hasBody : detail::lowerAscii(method) != "get";
}

bool ghOnce(const Words& args) {
    // Each action prints or changes a sign-in, or ends something on GitHub.
    static const std::set<std::pair<std::string, std::string>> actions = {
        {"auth", "token"},     {"auth", "login"},     {"auth", "logout"},  {"auth", "refresh"},
        {"auth", "setup-git"}, {"auth", "switch"},    {"secret", "set"},   {"secret", "delete"},
        {"secret", "remove"},  {"ssh-key", "add"},    {"ssh-key", "delete"}, {"pr", "merge"},
        {"pr", "close"},       {"issue", "close"},    {"repo", "delete"}};
    static const Names programSettings = {"editor", "pager", "browser"};
    const Words words = operandsOf(args, {"-R", "--repo", "--hostname"});
    if (words.empty()) return false;
    if (words[0] == "alias" || words[0] == "extension" || words[0] == "extensions" || words[0] == "ext") return true;
    if (words[0] == "api") return apiWrites(args);
    if (words[0] == "config") {
        return words.size() > 2 && words[1] == "set" && programSettings.count(words[2]) > 0;
    }
    // In `gh issue --body x close 1` a word right after an option may be its value, so the next one counts too.
    for (size_t i = static_cast<size_t>(std::find(args.begin(), args.end(), words[0]) - args.begin()) + 1; i < args.size(); ++i) {
        if (isFlag(args[i])) continue;
        if (actions.count({words[0], args[i]})) return true;
        if (words[0] == "auth" && args[i] == "status") {
            return std::any_of(args.begin(), args.end(), [](const std::string& w) {
                return w.rfind("--show-token", 0) == 0 || setsShort(w, 't', "h");
            });
        }
        if (!isFlag(args[i - 1]) || args[i - 1].find('=') != std::string::npos) break;
    }
    return false;
}

// Whether git runs the value of this setting, or reads more settings from the file it names.
bool settingRunsProgram(const std::string& key) {
    static const Names whole = {"core.hookspath", "core.sshcommand", "core.pager", "core.editor", "core.askpass",
                                "core.fsmonitor", "core.gitproxy", "core.alternaterefscommand", "sequence.editor",
                                "diff.external", "interactive.difffilter", "init.templatedir", "include.path",
                                "gpg.ssh.defaultkeycommand", "uploadpack.packobjectshook", "sendemail.smtpserver"};
    static const Names sections = {"alias", "pager"};
    static const std::set<std::pair<std::string, std::string>> named = {
        {"credential", "helper"},  {"diff", "command"},      {"diff", "textconv"},     {"difftool", "cmd"},
        {"difftool", "path"},      {"mergetool", "cmd"},     {"mergetool", "path"},    {"merge", "driver"},
        {"filter", "clean"},       {"filter", "smudge"},     {"filter", "process"},    {"gpg", "program"},
        {"browser", "cmd"},        {"browser", "path"},      {"man", "cmd"},           {"man", "path"},
        {"guitool", "cmd"},        {"trailer", "command"},   {"trailer", "cmd"},       {"remote", "uploadpack"},
        {"remote", "receivepack"}, {"submodule", "update"},  {"tar", "command"},       {"hook", "command"},
        {"includeif", "path"},     {"sendemail", "tocmd"},   {"sendemail", "cccmd"},   {"sendemail", "headercmd"},
        {"sendemail", "sendmailcmd"}};
    const std::string name = detail::lowerAscii(key);
    const size_t first = name.find('.');
    if (first == std::string::npos) return false;
    const std::string section = name.substr(0, first);
    return whole.count(name) || sections.count(section) || named.count({section, name.substr(name.rfind('.') + 1)});
}

bool gitConfigOnce(const Words& args) {
    const Words words = operandsOf(args, {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value", "--url"});
    if (words.empty()) return false;
    // A renamed section can turn any setting into an alias.
    if (words[0] == "rename-section" || std::count(args.begin(), args.end(), "--rename-section")) return true;
    const bool reads = std::any_of(args.begin(), args.end(), [](const std::string& w) {
        return w.rfind("--get", 0) == 0 || w.rfind("--unset", 0) == 0;
    });
    const size_t key = words[0] == "set" ? 1 : 0;
    return !reads && words.size() > key + 1 && settingRunsProgram(words[key]);
}

bool gitOnce(const Words& args) {
    static const Names withValue = {"-C", "--git-dir", "--work-tree", "--namespace"};
    size_t i = 0;
    for (; i < args.size() && isFlag(args[i]); ++i) {
        // Each can hand git a program to run.
        if (args[i].rfind("-c", 0) == 0 || args[i].rfind("--config-env", 0) == 0 || args[i].rfind("--exec-path", 0) == 0) {
            return true;
        }
        if (withValue.count(args[i])) ++i;
    }
    if (i >= args.size()) return false;
    const std::string sub = detail::lowerAscii(args[i]);
    const Words rest(args.begin() + static_cast<std::ptrdiff_t>(i) + 1, args.end());
    if (sub == "push" || sub == "filter-branch" || sub.rfind("credential", 0) == 0) return true;
    if (sub == "config") return gitConfigOnce(rest);
    const Words words = operandsOf(rest, {});
    if (sub == "submodule") return !words.empty() && words[0] == "foreach";
    if (sub == "bisect") return !words.empty() && words[0] == "run";
    // Options that name a program, or turn on one the repository names.
    static const Names everywhere = {"--upload-pack", "--receive-pack", "--exec", "--ext-diff", "--textconv"};
    return std::any_of(rest.begin(), rest.end(), [&](const std::string& w) {
        if (w == "--text") return false;
        const std::string name = w.substr(0, w.find('='));
        const auto spells = [&](const std::string& flag) { return name.size() > 3 && flag.rfind(name, 0) == 0; };
        if (std::any_of(everywhere.begin(), everywhere.end(), spells)) return true;
        if (sub == "grep") return spells("--open-files-in-pager") || setsShort(w, 'O', "efABCm");
        if (sub == "rebase") return setsShort(w, 'x', "sXC");
        if (sub == "difftool") return spells("--extcmd") || setsShort(w, 'x', "t");
        if (sub == "cat-file") return name == "--filters";
        if (sub == "clone") return spells("--config") || setsShort(w, 'c', "jbou") || setsShort(w, 'u', "jboc");
        return false;
    });
}

// python -c, -Ic
bool pythonOnce(const Words& args) {
    for (size_t i = 0; i < args.size() && isFlag(args[i]); ++i) {
        if (setsShort(args[i], 'c', "mWX")) return true;
        if (setsShort(args[i], 'm', "WX")) return false;
        if (args[i] == "-W" || args[i] == "-X") ++i;
    }
    return false;
}

// Inline PowerShell, which nothing here can read; a script file is named on the card.
bool powershellOnce(const Words& args) {
    for (size_t i = 0; i < args.size(); ++i) {
        const std::string flag = detail::lowerAscii(args[i]);
        if (!isFlag(flag)) {
            if (i == 0 || !isFlag(args[i - 1])) return true;  // text to run, not an option's value
            continue;
        }
        if (std::string("-file").rfind(flag, 0) == 0 || flag == "-version" || flag == "--version" || flag == "-help") return false;
        if (std::string("-command").rfind(flag, 0) == 0) return true;
    }
    return !args.empty();
}

// The command with its escapes gone; an escaped quote, blank or operator is data, so a plain letter.
std::string withoutEscapes(const std::string& command, bool posixShell) {
    const char escape = posixShell ? '\\' : '^';
    std::string out;
    for (size_t i = 0; i < command.size(); ++i) {
        if (command[i] != escape || i + 1 >= command.size()) {
            out += command[i];
            continue;
        }
        const char next = command[++i];
        if (next == '\n' || next == '\r') continue;
        const bool plain = std::isalnum(static_cast<unsigned char>(next)) || std::string("/._-:=").find(next) != std::string::npos;
        out += plain ? next : '_';
    }
    return out;
}

std::string programOf(const std::string& word) {
    return detail::programName(word.rfind("$", 0) == 0 ? word.substr(1) : word);
}

bool isPython(const std::string& name) { return name.rfind("python", 0) == 0 || name == "py" || name == "pypy3"; }

bool isJudged(const std::string& word) {
    const std::string name = programOf(word);
    return name == "gh" || name == "git" || name == "powershell" || name == "pwsh" || isPython(name);
}

bool onceAt(const Words& seg, size_t at) {
    const std::string name = programOf(seg[at]);
    const Words args(seg.begin() + static_cast<std::ptrdiff_t>(at) + 1, seg.end());
    if (name == "gh") return ghOnce(args);
    if (name == "git") return gitOnce(args);
    if (name == "powershell" || name == "pwsh") return powershellOnce(args);
    return isPython(name) && pythonOnce(args);
}

bool isAssignment(const std::string& w) {
    const size_t eq = w.find('=');
    return eq != std::string::npos && eq > 0 && w.find_first_of("/\\") > eq &&
           (std::isalpha(static_cast<unsigned char>(w[0])) || w[0] == '_');
}

// Where the program a segment runs stands, past variable settings, launchers and their options.
size_t programAt(const Words& seg) {
    static const Names launchers = {"sudo", "doas", "env", "timeout", "setsid", "nohup", "time", "nice", "exec",
                                    "command", "xargs", "builtin", "busybox", "stdbuf", "eval", "call", "!", "if",
                                    "then", "else", "elif", "while", "until", "do"};
    size_t i = 0;
    while (i < seg.size()) {
        if (isAssignment(seg[i])) {
            ++i;
            continue;
        }
        const std::string launcher = detail::programName(seg[i]);
        if (!launchers.count(launcher)) break;
        ++i;
        bool duration = launcher == "timeout";
        bool afterFlag = false;
        while (i < seg.size()) {
            if (isFlag(seg[i])) {
                afterFlag = true;
            } else if ((afterFlag || duration) && !isJudged(seg[i]) && !launchers.count(detail::programName(seg[i])) &&
                       i + 1 < seg.size()) {
                // An option's value, else timeout's duration.
                if (afterFlag) afterFlag = false;
                else duration = false;
            } else {
                break;
            }
            ++i;
        }
    }
    return i;
}

// `$(cmd)`, a backquote or `<(cmd)`: a command whose output becomes part of the line.
bool substitutes(const std::string& text) {
    char quote = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        const char next = i + 1 < text.size() ? text[i + 1] : '\0';
        if (quote == '\'') {
            if (c == quote) quote = 0;
        } else if (c == '\\') {
            ++i;
        } else if (c == '`' || (c == '$' && next == '(' && text.compare(i, 3, "$((") != 0)) {
            return true;
        } else if (quote) {
            if (c == quote) quote = 0;
        } else if (c == '"' || c == '\'') {
            quote = c;
        } else if ((c == '<' || c == '>') && next == '(') {
            return true;
        }
    }
    return false;
}

bool holdsOneTimeCall(const std::string& text, int depth) {
    static const Names shells = {"sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "eval", "env", "wsl"};
    if (depth > 4) return true;  // nested past reading
    for (const Words& seg : detail::shellWords(text).segments) {
        if (seg.empty()) continue;
        const size_t at = programAt(seg);
        if (at < seg.size() && onceAt(seg, at)) return true;
        const auto last = seg.begin() + static_cast<std::ptrdiff_t>((std::min)(at + 1, seg.size()));
        if (std::none_of(seg.begin(), last, [&](const std::string& w) { return shells.count(detail::programName(w)) != 0; })) {
            continue;
        }
        for (size_t i = 0; i < seg.size(); ++i) {
            const std::string& word = seg[i];
            if (word.find_first_of(" \t") != std::string::npos && (substitutes(word) || holdsOneTimeCall(word, depth + 1))) {
                return true;
            }
            // cmd /c gh auth token
            if (i > at && (seg[i - 1][0] == '-' || seg[i - 1][0] == '/') && onceAt(seg, i)) return true;
        }
    }
    return false;
}

}  // namespace

bool approvedOneTimeOnly(const std::string& command, bool posixShell) {
    if ((posixShell && substitutes(command)) || holdsOneTimeCall(command, 0)) return true;
    const std::string read = withoutEscapes(command, posixShell);
    return read != command && holdsOneTimeCall(read, 0);
}

}  // namespace gaia
