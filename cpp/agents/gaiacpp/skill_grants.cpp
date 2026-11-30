// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "skill_grants.h"

#include "gaia/types.h"

#include <cctype>
#include <optional>
#include <regex>

namespace gaia {

namespace {

// Words of the line, or nullopt when it holds anything a shell would act on: a second command,
// a pipe, a redirect, a substitution, a variable, a glob, a comment or an escape.
std::optional<std::vector<std::string>> plainWords(const std::string& command) {
    std::vector<std::string> words;
    std::string word;
    bool inWord = false;
    char quote = 0;
    for (const char c : command) {
        const unsigned char u = static_cast<unsigned char>(c);
        if (u < 0x20 || u == 0x7F || u >= 0x80) return std::nullopt;  // one line of plain ASCII
        if (quote) {
            if (c == quote) {
                quote = 0;
                continue;
            }
            // Inside quotes: the words of a -k or -m expression, and nothing a shell expands.
            if (!(std::isalnum(u) || c == ' ' || c == '_' || c == '.' || c == '-' || c == ':' || c == '/' ||
                  c == ',' || c == '=' || c == '[' || c == ']' || c == '(' || c == ')')) {
                return std::nullopt;
            }
            word.push_back(c);
            continue;
        }
        if (c == '"' || c == '\'') {
            quote = c;
            inWord = true;
            continue;
        }
        if (c == ' ') {
            if (inWord) words.push_back(word);
            word.clear();
            inWord = false;
            continue;
        }
        if (!(std::isalnum(u) || c == '_' || c == '.' || c == '-' || c == ':' || c == '/' || c == ',' || c == '=' ||
              c == '[' || c == ']')) {
            return std::nullopt;
        }
        word.push_back(c);
        inWord = true;
    }
    if (quote) return std::nullopt;
    if (inWord) words.push_back(word);
    return words;
}

// A test path or node id that stays under the folder pytest runs in.
bool staysInside(const std::string& operand) {
    if (operand.empty() || operand[0] == '-' || operand[0] == '/') return false;
    const std::string path = operand.substr(0, operand.find("::"));
    if (path.empty() || path.find('[') != std::string::npos || path.find(']') != std::string::npos) return false;
    if (path.size() >= 2 && std::isalpha(static_cast<unsigned char>(path[0])) && path[1] == ':') return false;  // C:
    std::size_t at = 0;
    while (at <= path.size()) {
        const std::size_t next = path.find('/', at);
        const std::string part = path.substr(at, next == std::string::npos ? std::string::npos : next - at);
        if (part == "..") return false;
        if (next == std::string::npos) break;
        at = next + 1;
    }
    return true;
}

}  // namespace

std::set<std::string> grantedPrograms(const std::vector<std::string>& permissions) {
    static const std::string prefix = "shell:execute:";
    std::set<std::string> out;
    for (const auto& p : permissions) {
        if (p.rfind(prefix, 0) == 0 && p.size() > prefix.size()) out.insert(p.substr(prefix.size()));
    }
    return out;
}

bool pytestRunIsCovered(const std::string& command) {
    const auto parsed = plainWords(command);
    if (!parsed || parsed->empty()) return false;
    const std::vector<std::string>& words = *parsed;
    std::size_t i = 0;
    if (words[0] == "pytest") {
        i = 1;
    } else if ((words[0] == "python" || words[0] == "python3") && words.size() >= 3 && words[1] == "-m" &&
               words[2] == "pytest") {
        i = 3;
    } else {
        return false;
    }
    static const std::set<std::string> plain = {"-q", "--quiet", "-v", "--verbose", "-x", "--exitfirst",
                                                "--collect-only", "--co", "--no-header", "-qq", "-vv"};
    static const std::set<std::string> valued = {"-k", "-m", "--maxfail"};
    static const std::set<std::string> tracebacks = {"auto", "long", "short", "line", "native", "no"};
    for (; i < words.size(); ++i) {
        const std::string& w = words[i];
        if (w.empty()) return false;
        if (w[0] != '-') {
            if (!staysInside(w)) return false;
            continue;
        }
        const std::size_t eq = w.find('=');
        const std::string name = w.substr(0, eq);
        const bool attached = eq != std::string::npos;
        // The value of a flag that takes one: after "=", or the next word.
        const auto value = [&]() -> std::optional<std::string> {
            if (attached) return w.substr(eq + 1);
            if (i + 1 >= words.size()) return std::nullopt;
            return words[++i];
        };
        if (plain.count(w)) continue;
        if (valued.count(name)) {
            const auto v = value();
            if (!v || v->empty()) return false;
            if (name == "--maxfail") {
                for (const char c : *v) {
                    if (!std::isdigit(static_cast<unsigned char>(c))) return false;
                }
            }
            continue;
        }
        if (name == "--tb") {
            const auto v = value();
            if (!v || !tracebacks.count(*v)) return false;
            continue;
        }
        if (name == "-p") {
            // Naming a plugin runs its code at collection; only turning one off is covered.
            const auto v = value();
            if (!v || v->rfind("no:", 0) != 0 || v->size() == 3) return false;
            continue;
        }
        return false;  // --pdb, -c, -o, --rootdir, --junitxml and anything unknown: ask
    }
    return true;
}

std::string withoutOutputTrim(const std::string& command) {
    static const std::regex pipeEnd(R"( *\| *(tail|head) +(-n +)?-?[0-9]{1,6} *$)");
    static const std::regex redirectEnd(R"( +2>&1 *$)");
    std::string core = std::regex_replace(command, pipeEnd, "");
    core = std::regex_replace(core, redirectEnd, "");
    return core;
}

std::optional<std::vector<std::string>> grantableWords(const std::string& command) {
    // A bracket is a glob to the shell: `[-]-output=x` becomes a flag when a file of that name exists.
    if (command.find('[') != std::string::npos || command.find(']') != std::string::npos) return std::nullopt;
    auto words = plainWords(command);
    if (!words || words->empty()) return std::nullopt;
    // `NAME=value program`: the shell sets a variable for the program, which the rules never see.
    if (words->front().find('=') != std::string::npos) return std::nullopt;
    for (const auto& word : *words) {
        if (word.empty()) return std::nullopt;
        // A flag's attached value is a path like any other word: --output=/tmp/x, -C/etc.
        std::vector<std::string> pieces = {word};
        const std::size_t eq = word.find('=');
        if (eq != std::string::npos) pieces.push_back(word.substr(eq + 1));
        if (word.size() > 2 && word[0] == '-' && word[1] != '-') pieces.push_back(word.substr(2));
        for (const auto& piece : pieces) {
            if (piece.empty()) continue;
            if (piece[0] == '/') return std::nullopt;
            if (piece.size() >= 2 && std::isalpha(static_cast<unsigned char>(piece[0])) && piece[1] == ':' &&
                (piece.size() == 2 || piece[2] == '/')) {
                return std::nullopt;  // C: or C:/
            }
            std::size_t at = 0;
            while (at <= piece.size()) {
                const std::size_t next = piece.find('/', at);
                if (piece.substr(at, next == std::string::npos ? std::string::npos : next - at) == "..") return std::nullopt;
                if (next == std::string::npos) break;
                at = next + 1;
            }
        }
    }
    return words;
}

std::optional<std::pair<std::string, std::string>> leadingCd(const std::string& command) {
    std::size_t at = command.find_first_not_of(' ');
    if (at == std::string::npos || command.compare(at, 3, "cd ") != 0) return std::nullopt;
    at = command.find_first_not_of(' ', at + 3);
    if (at == std::string::npos) return std::nullopt;
    std::size_t end = at;
    while (end < command.size()) {
        const unsigned char c = static_cast<unsigned char>(command[end]);
        if (!(std::isalnum(c) || c == '_' || c == '.' || c == '-' || c == '/')) break;
        ++end;
    }
    const std::string folder = command.substr(at, end - at);
    // The shell drops `..` by the text of the path, a resolver after following links: with a link
    // in the path the two land in different folders, so a path that climbs is not split off.
    for (std::size_t part = 0; part <= folder.size();) {
        const std::size_t next = folder.find('/', part);
        if (folder.substr(part, next == std::string::npos ? std::string::npos : next - part) == "..") return std::nullopt;
        if (next == std::string::npos) break;
        part = next + 1;
    }
    std::size_t after = command.find_first_not_of(' ', end);
    if (folder.empty() || folder[0] == '-' || after == std::string::npos || command.compare(after, 2, "&&") != 0) {
        return std::nullopt;
    }
    after = command.find_first_not_of(' ', after + 2);
    if (after == std::string::npos) return std::nullopt;
    return std::make_pair(folder, command.substr(after));
}

bool grantCheckAllows(const std::string& output) {
    // One line of JSON; anything else (an older GAIA's usage text, an error) is not a yes.
    const std::size_t open = output.find('{');
    if (open == std::string::npos) return false;
    const json verdict = json::parse(output.substr(open), nullptr, false);
    if (!verdict.is_object()) return false;
    const auto outcome = verdict.find("outcome");
    return outcome != verdict.end() && outcome->is_string() && outcome->get<std::string>() == "allow";
}

} // namespace gaia
